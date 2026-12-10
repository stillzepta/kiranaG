"""Turn-based Twilio Voice adapter; catalog and checkout remain agent-owned."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import os
import re
import secrets
import time
from dataclasses import dataclass, field
from urllib.parse import parse_qs
from xml.etree.ElementTree import Element, SubElement, tostring

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response


@dataclass
class Call:
    customer: str
    touched: float = field(default_factory=time.monotonic)
    turn: str = field(default_factory=lambda: secrets.token_urlsafe(18))
    quote_id: str | None = None
    customer_id: str | None = None
    silence: int = 0
    responses: dict = field(default_factory=dict)
    tasks: dict = field(default_factory=dict)


VOICE_SPEECH_HINTS = (
    "Maggi, YiPPee, Top Ramen, Amul Taaza, Mother Dairy, Amul Gold, doodh, "
    "bread, butter, Good Day, Mom's Magic, Parle-G, Marie Gold, biscuit, "
    "Aashirvaad atta, Tata Tea, chai, cheeni, sugar, Coca-Cola, "
    "pichli baar wala biscuit, haan, confirm, cancel"
)

CONFIRM_UTTERANCES = {
    "haan",
    "han",
    "ha",
    "haan ji",
    "han ji",
    "ha ji",
    "yes",
    "yes please",
    "confirm",
    "confirm it",
    "confirm order",
    "हाँ",
    "हां",
    "जी हाँ",
}


def voice_router(agent, lock: asyncio.Lock, ensure_ready=None, on_turn=None) -> APIRouter:
    router = APIRouter(prefix="/voice")
    calls: dict[str, Call] = {}

    def xml(root):
        return Response(tostring(root, encoding="unicode"), media_type="application/xml")

    def say(parent, text):
        text = text.replace("₹", " rupees ").replace("×", " times ").replace("*", "")
        text = re.sub(r"[🧾🧠•🙏✅📒💳]", "", text)
        SubElement(parent, "Say", voice=os.getenv("VOICE_TTS_VOICE", "Polly.Aditi"),
                   language=os.getenv("VOICE_TTS_LANGUAGE", "en-IN")).text = text

    def prompt(call, text, finish=False):
        root = Element("Response")
        if finish:
            say(root, text)
            SubElement(root, "Hangup")
        else:
            gather = SubElement(root, "Gather", input="speech dtmf", numDigits="1",
                action=f"/voice/gather?turn={call.turn}", method="POST", timeout="5",
                speechTimeout="auto", language=os.getenv("VOICE_STT_LANGUAGE", "en-IN"),
                hints=VOICE_SPEECH_HINTS, actionOnEmptyResult="true")
            say(gather, text)
        return xml(root)

    async def authenticate(request):
        token = os.getenv("TWILIO_AUTH_TOKEN")
        base = os.getenv("VOICE_PUBLIC_BASE_URL", "").rstrip("/")
        if not token or not base.startswith("https://"):
            raise HTTPException(503, "Voice webhook is not configured")
        if request.headers.get("content-type", "").split(";")[0] != "application/x-www-form-urlencoded":
            raise HTTPException(415, "Expected a Twilio form")
        params = parse_qs((await request.body()).decode(), keep_blank_values=True)
        url = base + request.url.path
        if request.url.query:
            url += "?" + request.url.query
        signed = url + "".join(key + value for key in sorted(params) for value in sorted(set(params[key])))
        expected = base64.b64encode(hmac.new(token.encode(), signed.encode(), hashlib.sha1).digest()).decode()
        if not hmac.compare_digest(expected, request.headers.get("X-Twilio-Signature", "")):
            raise HTTPException(403, "Invalid Twilio signature")
        values = {key: value[0] for key, value in params.items()}
        if not values.get("CallSid") or not re.fullmatch(r"\+[1-9]\d{7,14}", values.get("From", "")):
            raise HTTPException(400, "A call ID and caller number are required")
        return values

    def customer_for(phone):
        demo_callers = {
            c.strip() for c in os.getenv("VOICE_DEMO_CALLER", "").split(",") if c.strip()
        }
        if phone in demo_callers:
            return os.getenv("VOICE_DEMO_CUSTOMER", "9876543210")
        # Seeded Indian customers use national ten-digit numbers.
        return phone[3:] if phone.startswith("+91") and len(phone) == 13 else phone

    @router.post("/incoming")
    async def incoming(request: Request):
        data = await authenticate(request)
        now = time.monotonic()
        for sid, call in list(calls.items()):
            if now - call.touched > 3600 and all(t.done() for t in call.tasks.values()):
                del calls[sid]
        sid = data["CallSid"]
        if sid not in calls:
            if len(calls) >= 1000:
                raise HTTPException(503, "Voice capacity reached")
            calls[sid] = Call(customer_for(data["From"]))
        call = calls[sid]
        if call.customer != customer_for(data["From"]):
            raise HTTPException(403, "Caller mismatch")
        if "incoming" not in call.responses:
            call.responses["incoming"] = prompt(call, "Namaste! Local Kirana Store mein swagat hai. Item aur quantity bataiye.")
        return call.responses["incoming"]

    async def _notify_turn(customer, transcript, result):
        if not on_turn:
            return
        try:
            await on_turn(customer, transcript, result)
        except Exception:
            # Never fail a committed checkout or voice turn if optional sync fails.
            pass

    async def process(call, data):
        speech = data.get("SpeechResult", "").strip()
        digit = data.get("Digits", "")
        normalized = speech.lower().strip(" .,!।?")
        confirmation = digit == "1" or normalized in CONFIRM_UTTERANCES
        async with lock:
            if ensure_ready:
                await ensure_ready()
            if confirmation:
                cart = agent._load_cart(call.customer_id) if call.customer_id else None
                if not call.quote_id or not cart or cart.quote_id != call.quote_id:
                    call.quote_id = None
                    return {"reply": "Pehle current cart suniye. Say cart, or tell us your order."}
                result = await agent.handle_message(call.customer, "confirm", call.quote_id)
                await _notify_turn(call.customer, speech or f"DTMF {digit}", result)
                return result
            # The text agent accepts leading affirmatives; never let a mixed
            # speech utterance such as 'haan, add milk' trigger its checkout branch.
            speech = re.sub(r"^(haan|han|ha|yes|ok|okay|confirm(?: order)?|theek|thik|chalega)\b[\s,.!]*", "", speech, flags=re.I)
            call.quote_id = None
            if not speech or digit:
                return {"reply": "Item aur quantity bataiye. Quote sunne ke baad hi 1 dabaiye."}
            result = await agent.handle_message(call.customer, speech)
            await _notify_turn(call.customer, speech, result)
            return result

    @router.post("/gather")
    async def gather(request: Request):
        data = await authenticate(request)
        call = calls.get(data["CallSid"])
        if not call or call.customer != customer_for(data["From"]) or time.monotonic() - call.touched > 3600:
            raise HTTPException(409, "Call expired; please call again")
        turn = request.query_params.get("turn", "")
        if turn in call.responses:
            return call.responses[turn]
        if turn != call.turn:
            raise HTTPException(409, "Expired voice turn")
        call.touched = time.monotonic()
        if len(call.responses) >= 60:
            return prompt(call, "Call limit reached. Please call again to continue your cart.", finish=True)
        if turn not in call.tasks:
            if not data.get("SpeechResult", "").strip() and not data.get("Digits"):
                call.silence += 1
                call.turn = secrets.token_urlsafe(18)
                response = prompt(call, "Awaaz nahi aayi. Item aur quantity bataiye." if call.silence < 3 else
                                  "Awaaz nahi aa rahi. Please call again. Order confirm nahi hua.", finish=call.silence >= 3)
                call.responses[turn] = response
                return response
            call.silence = 0
            call.tasks[turn] = asyncio.create_task(process(call, data))
        try:
            result = await asyncio.wait_for(asyncio.shield(call.tasks[turn]), timeout=8)
        except asyncio.TimeoutError:
            root = Element("Response")
            say(root, "Please wait while we check your order.")
            SubElement(root, "Pause", length="2")
            SubElement(root, "Redirect", method="POST").text = f"/voice/gather?turn={turn}"
            return xml(root)
        except Exception:
            call.quote_id = None
            result = {"reply": "Order status verify nahi ho saka. Please contact the shopkeeper before retrying checkout."}
            response = prompt(call, result["reply"], finish=True)
            call.responses[turn] = response
            return response
        # Concurrent duplicate callbacks must return the same next turn.
        if turn in call.responses:
            return call.responses[turn]
        call.turn = secrets.token_urlsafe(18)
        call.customer_id = result.get("customer", {}).get("id", call.customer_id)
        call.quote_id = result.get("quote", {}).get("quote_id") if result.get("awaiting_confirmation") else None
        text = result["reply"]
        if call.quote_id:
            text += " Is poore basket ko confirm karne ke liye haan kahiye ya 1 dabaiye. Aur items add karne ke liye item boliye, ya cancel kahiye."
        response = prompt(call, text, finish=bool(result.get("bill")))
        call.responses[turn] = response
        return response

    return router
