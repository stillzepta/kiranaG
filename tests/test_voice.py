"""Voice protocol/confirmation tests without touching the store database."""
import asyncio
import base64
import hashlib
import hmac
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlencode
from xml.etree import ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fastapi import FastAPI
from fastapi.testclient import TestClient
from voice import voice_router


class Agent:
    def __init__(self):
        self.calls = []
        self.current = None
        self.checkouts = 0

    def _load_cart(self, customer):
        return self.current

    async def handle_message(self, customer, message, quote_id=None):
        self.calls.append((customer, message, quote_id))
        if message == 'confirm':
            self.checkouts += 1
            self.current = None
            return {'reply': 'Paid & saved <receipt>', 'bill': {'id': 'bill1'}}
        self.current = SimpleNamespace(quote_id='q' + str(len(self.calls)))
        return {'reply': 'Milk & biscuits. Total 50 rupees.', 'customer': {'id': 'customer1'},
                'quote': {'quote_id': self.current.quote_id}, 'awaiting_confirmation': True}


class VoiceTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {'TWILIO_AUTH_TOKEN': 'test-secret',
            'VOICE_PUBLIC_BASE_URL': 'https://store.example'}, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.agent = Agent()
        app = FastAPI()
        app.include_router(voice_router(self.agent, asyncio.Lock()))
        self.client = TestClient(app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def post(self, path, **extra):
        data = {'CallSid': 'CA123', 'From': '+919876543210', **extra}
        signed = 'https://store.example' + path + ''.join(k + data[k] for k in sorted(data))
        signature = base64.b64encode(hmac.new(b'test-secret', signed.encode(), hashlib.sha1).digest()).decode()
        return self.client.post(path, content=urlencode(data), headers={
            'Content-Type': 'application/x-www-form-urlencoded', 'X-Twilio-Signature': signature})

    def action(self, response):
        self.assertEqual(response.status_code, 200, response.text)
        return ET.fromstring(response.text).find('Gather').attrib['action']

    def test_quote_confirm_duplicate_and_xml(self):
        first = self.post('/voice/incoming')
        self.assertEqual(first.text, self.post('/voice/incoming').text)
        action = self.action(first)
        quote = self.post(action, SpeechResult='2 Maggi ek doodh')
        self.assertEqual(self.agent.checkouts, 0)
        self.assertEqual(self.agent.calls[0][0], '9876543210')
        self.assertEqual(quote.text, self.post(action, SpeechResult='2 Maggi ek doodh').text)
        confirm = self.action(quote)
        done = self.post(confirm, Digits='1')
        self.assertIsNotNone(ET.fromstring(done.text).find('Hangup'))
        self.assertIn('&amp;', done.text)
        self.assertEqual(done.text, self.post(confirm, Digits='1').text)
        self.assertEqual(self.agent.checkouts, 1)
        self.assertEqual(self.agent.calls[-1][2], 'q1')

    def test_confirmation_requires_heard_current_quote(self):
        action = self.action(self.post('/voice/incoming'))
        action = self.action(self.post(action, SpeechResult='haan'))
        self.assertEqual(self.agent.calls, [])
        action = self.action(self.post(action, SpeechResult='milk'))
        self.agent.current = SimpleNamespace(quote_id='changed-in-text-chat')
        self.post(action, SpeechResult='हाँ')
        self.assertEqual(self.agent.checkouts, 0)

    def test_mixed_confirmation_updates_requires_new_confirmation(self):
        action = self.action(self.post('/voice/incoming'))
        action = self.action(self.post(action, SpeechResult='milk'))
        response = self.post(action, SpeechResult='haan, 2 Maggi')
        self.assertEqual(self.agent.calls[-1][1], '2 Maggi')
        self.assertEqual(self.agent.checkouts, 0)
        self.post(self.action(response), SpeechResult='confirm')
        self.assertEqual(self.agent.checkouts, 1)

    def test_silence_and_invalid_signature(self):
        self.assertEqual(self.client.post('/voice/incoming', content='CallSid=x', headers={
            'Content-Type': 'application/x-www-form-urlencoded'}).status_code, 403)
        action = self.action(self.post('/voice/incoming'))
        for _ in range(2):
            action = self.action(self.post(action))
        self.assertIsNotNone(ET.fromstring(self.post(action).text).find('Hangup'))
        self.assertEqual(self.agent.calls, [])

    def test_timeout_keeps_one_processing_task(self):
        original = self.agent.handle_message
        async def slow(*args):
            await asyncio.sleep(.05)
            return await original(*args)
        self.agent.handle_message = slow
        real_wait = asyncio.wait_for
        async def short_wait(task, timeout):
            return await real_wait(task, .001)
        action = self.action(self.post('/voice/incoming'))
        with patch('voice.asyncio.wait_for', short_wait):
            response = self.post(action, SpeechResult='milk')
        self.assertEqual(ET.fromstring(response.text).find('Redirect').text, action)
        response = self.post(action)
        self.action(response)
        self.assertEqual(len(self.agent.calls), 1)

    def test_multi_demo_caller_hooks_and_tts_cleanup(self):
        ready_calls = 0
        turns = []

        async def ensure_ready():
            nonlocal ready_calls
            ready_calls += 1

        async def on_turn(customer, transcript, result):
            turns.append((customer, transcript, bool(result.get('bill'))))

        original_handle = self.agent.handle_message

        async def marked_handle(customer, message, quote_id=None):
            res = await original_handle(customer, message, quote_id)
            if message == 'confirm':
                res['reply'] = '*Total: ₹76*'
            return res

        self.agent.handle_message = marked_handle
        with patch.dict(
            os.environ,
            {
                'TWILIO_AUTH_TOKEN': 'test-secret',
                'VOICE_PUBLIC_BASE_URL': 'https://store.example',
                'VOICE_DEMO_CALLER': '+919999999991, +919999999992',
                'VOICE_DEMO_CUSTOMER': '9876543210',
            },
            clear=True,
        ):
            app = FastAPI()
            app.include_router(voice_router(self.agent, asyncio.Lock(), ensure_ready=ensure_ready, on_turn=on_turn))
            with TestClient(app) as client:
                def post_friend(path, **extra):
                    data = {'CallSid': 'CA_FRIEND', 'From': '+919999999992', **extra}
                    signed = 'https://store.example' + path + ''.join(k + data[k] for k in sorted(data))
                    sig = base64.b64encode(hmac.new(b'test-secret', signed.encode(), hashlib.sha1).digest()).decode()
                    return client.post(
                        path,
                        content=urlencode(data),
                        headers={'Content-Type': 'application/x-www-form-urlencoded', 'X-Twilio-Signature': sig},
                    )

                first = post_friend('/voice/incoming')
                gather = ET.fromstring(first.text).find('Gather')
                self.assertIn('Maggi', gather.attrib.get('hints', ''))
                quote = post_friend(gather.attrib['action'], SpeechResult='2 Maggi')
                confirm = ET.fromstring(quote.text).find('Gather').attrib['action']
                done = post_friend(confirm, SpeechResult='haan ji')
                say_text = ET.fromstring(done.text).find('Say').text
                self.assertNotIn('*', say_text)
                self.assertIn('rupees', say_text)
                self.assertEqual(ready_calls, 2)
                self.assertEqual(turns, [('9876543210', '2 Maggi', False), ('9876543210', 'haan ji', True)])


if __name__ == '__main__':
    unittest.main()
