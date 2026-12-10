"""WhatsApp Cloud API adapter for the shared Kirana agent."""

import hashlib
import hmac
import json
import os
from contextlib import closing

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import PlainTextResponse

from agent.hinglish_nlu import parse_message

from agent.kirana_agent import KiranaAgent
from db.store_db import get_connection


def whatsapp_router(agent: KiranaAgent) -> APIRouter:
    router = APIRouter(prefix="/webhooks/whatsapp")

    @router.get("", response_class=PlainTextResponse)
    async def verify(request: Request) -> str:
        expected = os.getenv("WHATSAPP_VERIFY_TOKEN")
        query = request.query_params
        supplied = query.get("hub.verify_token", "").encode()
        challenge = query.get("hub.challenge")
        if (
            not expected or query.get("hub.mode") != "subscribe" or challenge is None
            or not hmac.compare_digest(expected.encode(), supplied)
        ):
            raise HTTPException(403, "Webhook verification failed")
        return challenge

    @router.post("")
    async def receive(request: Request) -> dict:
        secret = os.getenv("WHATSAPP_APP_SECRET")
        token = os.getenv("WHATSAPP_ACCESS_TOKEN")
        phone_id = os.getenv("WHATSAPP_PHONE_NUMBER_ID")
        version = os.getenv("WHATSAPP_GRAPH_VERSION")
        if not all((secret, token, phone_id, version)):
            raise HTTPException(503, "WhatsApp configuration is incomplete")

        body = await request.body()
        digest = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        signature = request.headers.get("X-Hub-Signature-256", "").encode()
        if not hmac.compare_digest(f"sha256={digest}".encode(), signature):
            raise HTTPException(403, "Invalid webhook signature")

        try:
            payload = json.loads(body)
        except (ValueError, UnicodeError) as exc:
            raise HTTPException(400, "Invalid webhook payload") from exc

        async with httpx.AsyncClient(timeout=10) as client:
            for entry in payload.get("entry", []):
                for change in entry.get("changes", []):
                    value = change.get("value", {})
                    if change.get("field") != "messages" or value.get("metadata", {}).get("phone_number_id") != phone_id:
                        continue
                    for message in value.get("messages", []):
                        if message.get("type") != "text":
                            continue
                        sender = message.get("from", "")
                        text = message.get("text", {}).get("body", "").strip()
                        message_id = message.get("id")
                        if not message_id or not sender.isascii() or not sender.isdigit() or not text:
                            continue
                        await respond(agent, client, version, phone_id, token, message_id, sender, text)
        return {"ok": True}

    return router


async def respond(agent, client, version, phone_id, token, message_id, sender, text):
    with closing(get_connection()) as conn:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS whatsapp_messages (
                id TEXT PRIMARY KEY, reply TEXT, delivered INTEGER NOT NULL DEFAULT 0
            )"""
        )
        claimed = conn.execute(
            "INSERT OR IGNORE INTO whatsapp_messages (id) VALUES (?)", (message_id,)
        ).rowcount
        if claimed:
            reply = await customer_reply(agent, sender, text)
            conn.execute("UPDATE whatsapp_messages SET reply = ? WHERE id = ?", (reply, message_id))
        else:
            stored = conn.execute(
                "SELECT reply, delivered FROM whatsapp_messages WHERE id = ?", (message_id,)
            ).fetchone()
            if stored["delivered"] or stored["reply"] is None:
                return
            reply = stored["reply"]

        try:
            response = await client.post(
                f"https://graph.facebook.com/{version}/{phone_id}/messages",
                headers={"Authorization": f"Bearer {token}"},
                json={
                    "messaging_product": "whatsapp",
                    "to": sender,
                    "type": "text",
                    "text": {"body": reply},
                },
            )
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise HTTPException(502, "WhatsApp reply could not be delivered") from exc
        conn.execute("UPDATE whatsapp_messages SET delivered = 1 WHERE id = ?", (message_id,))


async def customer_reply(agent: KiranaAgent, sender: str, text: str) -> str:
    if parse_message(text).intent in {"low_stock_check", "supplier_reorder"}:
        return "Store tools are available in the shopkeeper dashboard."

    if sender == os.getenv("WHATSAPP_DEMO_SENDER"):
        customer = "cust_rahul"
    else:
        profile = await agent.hub.call_tool("get_customer_profile", {"identifier": sender})
        if not profile.get("found"):
            return "Namaste! Please ask the shopkeeper to register your WhatsApp number."
        customer = profile["customer"]["id"]

    result = await agent.handle_message(customer, text)
    bill = result.get("bill")
    return (bill or {}).get("receipt_text") or result["reply"]
