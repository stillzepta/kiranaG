"""FastAPI backend for Kirana Store Agent — Customer Chatbot & Store Owner Dashboard."""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import parse_qs
from xml.sax.saxutils import escape as xml_escape

import httpx
from fastapi import FastAPI, Query, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, Response
from pydantic import BaseModel

from agent.kirana_agent import KiranaAgent
from agent.mcp_hub import MCPHub
from db.store_db import init_db

ROOT_DIR = Path(__file__).resolve().parent
CUSTOMER_HTML = ROOT_DIR / "web" / "customer.html"
OWNER_HTML = ROOT_DIR / "web" / "owner.html"

# Load .env if present
_env_file = ROOT_DIR / ".env"
if _env_file.exists():
    for _line in _env_file.read_text(encoding="utf-8").splitlines():
        _line = _line.strip()
        if _line and not _line.startswith("#") and "=" in _line:
            _k, _v = _line.split("=", 1)
            os.environ.setdefault(_k.strip(), _v.strip())

hub = MCPHub()
agent = KiranaAgent(hub)
recent_mcp_traces: list[dict] = []


async def _ensure_ready() -> None:
    init_db()
    if not hub.connected:
        await hub.connect()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await _ensure_ready()
    try:
        yield
    finally:
        await hub.close()


app = FastAPI(title="Kirana Store MCP Agent", lifespan=lifespan)


class ChatRequest(BaseModel):
    customer: str = "9876543210"
    message: str


class DraftUpdateRequest(BaseModel):
    message_text: str


class RestockRequest(BaseModel):
    product_id: str
    delta: int = 10


@app.get("/health")
async def health() -> dict:
    await _ensure_ready()
    return {
        "status": "ok",
        "mcp_connected": hub.connected,
        "mcp_servers": list(hub.sessions.keys()),
        "mcp_tools_count": len(hub.tools_metadata),
    }


@app.get("/", response_class=HTMLResponse)
@app.get("/customer", response_class=HTMLResponse)
async def customer_dashboard() -> str:
    return CUSTOMER_HTML.read_text(encoding="utf-8")


@app.get("/owner", response_class=HTMLResponse)
async def owner_dashboard() -> str:
    return OWNER_HTML.read_text(encoding="utf-8")


@app.post("/api/chat")
async def chat(req: ChatRequest) -> dict:
    await _ensure_ready()
    res = await agent.handle_message(req.customer, req.message)
    trace = res.get("mcp_trace", [])
    if trace:
        recent_mcp_traces[:0] = list(reversed(trace))
        del recent_mcp_traces[40:]
    return res


@app.get("/api/state")
async def get_state(customer: str = "9876543210") -> dict:
    await _ensure_ready()
    inv = await hub.call_tool("list_inventory", {})
    low = await hub.call_tool("get_low_stock_products", {})
    bills = await hub.call_tool("list_recent_bills", {"limit": 20})
    drafts = await hub.call_tool("list_reorder_drafts", {})
    prof = await hub.call_tool("get_customer_profile", {"identifier": customer})

    history = {"purchases": []}
    if prof.get("found"):
        history = await hub.call_tool(
            "get_purchase_history",
            {"customer_id": prof["customer"]["id"], "limit": 10},
        )

    return {
        "mcp_servers": ["inventory", "billing", "customer_memory", "supplier"],
        "mcp_tools": hub.tools_metadata,
        "recent_mcp_traces": recent_mcp_traces,
        "inventory": inv.get("products", []),
        "low_stock": low.get("low_stock_products", []),
        "bills": bills.get("bills", []),
        "drafts": drafts.get("drafts", []),
        "customer": prof.get("customer"),
        "customer_history": history.get("purchases", []),
    }


@app.post("/api/inventory/restock")
async def restock_item(req: RestockRequest) -> dict:
    trace: list[dict] = []
    res = await hub.call_tool(
        "update_inventory",
        {"product_id": req.product_id, "delta": req.delta},
        trace=trace,
    )
    if trace:
        recent_mcp_traces[:0] = trace
        del recent_mcp_traces[40:]
    return res


@app.post("/api/drafts/generate")
async def generate_low_stock_drafts() -> dict:
    trace: list[dict] = []
    low = await hub.call_tool("get_low_stock_products", {}, trace=trace)
    pids = [p["id"] for p in low.get("low_stock_products", [])]
    if not pids:
        return {"drafts_created": 0, "drafts": []}
    res = await hub.call_tool("draft_reorder_message", {"product_ids": pids}, trace=trace)
    if trace:
        recent_mcp_traces[:0] = list(reversed(trace))
        del recent_mcp_traces[40:]
    return res


@app.post("/api/drafts/{draft_id}/edit")
async def edit_draft(draft_id: str, req: DraftUpdateRequest) -> dict:
    trace: list[dict] = []
    res = await hub.call_tool(
        "update_reorder_draft",
        {"draft_id": draft_id, "message_text": req.message_text},
        trace=trace,
    )
    if trace:
        recent_mcp_traces[:0] = trace
        del recent_mcp_traces[40:]
    return res


@app.post("/api/reset")
async def reset_demo() -> dict:
    init_db(reset=True)
    agent.reset_state()
    recent_mcp_traces.clear()
    return {"reset": True}


@app.get("/webhook/whatsapp")
async def whatsapp_verify(
    hub_mode: str | None = Query(None, alias="hub.mode"),
    hub_verify_token: str | None = Query(None, alias="hub.verify_token"),
    hub_challenge: str | None = Query(None, alias="hub.challenge"),
):
    verify_token = os.environ.get("WHATSAPP_VERIFY_TOKEN", "kirana-verify-token")
    if hub_mode == "subscribe" and hub_verify_token == verify_token and hub_challenge:
        return PlainTextResponse(hub_challenge)
    return PlainTextResponse("Verification failed", status_code=403)


@app.post("/webhook/whatsapp")
async def whatsapp_webhook(request: Request) -> dict:
    payload = await request.json()
    replies = []
    token = os.environ.get("WHATSAPP_ACCESS_TOKEN")
    phone_id = os.environ.get("WHATSAPP_PHONE_NUMBER_ID")

    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            for msg in value.get("messages", []):
                if msg.get("type") != "text":
                    continue
                sender = msg.get("from", "")
                text = msg.get("text", {}).get("body", "").strip()
                if not text:
                    continue
                res = await agent.handle_message(sender, text)
                reply_text = res["reply"]
                replies.append({"to": sender, "reply": reply_text})

                if token and phone_id:
                    async with httpx.AsyncClient(timeout=10.0) as client:
                        await client.post(
                            f"https://graph.facebook.com/v21.0/{phone_id}/messages",
                            headers={"Authorization": f"Bearer {token}"},
                            json={
                                "messaging_product": "whatsapp",
                                "to": sender,
                                "type": "text",
                                "text": {"body": reply_text},
                            },
                        )

    return {"status": "ok", "processed": len(replies), "replies": replies}


@app.post("/webhook/twilio")
async def twilio_whatsapp_webhook(request: Request) -> Response:
    raw_body = (await request.body()).decode("utf-8")
    form = parse_qs(raw_body)
    sender_raw = (form.get("From") or [""])[0]
    text = (form.get("Body") or [""])[0].strip()

    sender = sender_raw.replace("whatsapp:", "").lstrip("+").strip()
    demo_override = os.environ.get("DEMO_CUSTOMER", "").strip()
    customer_id = demo_override or sender or "9876543210"

    if not text:
        reply_text = "Namaste! Sharma Kirana Store mein aapka swagat hai. Apna order bhejiye."
    else:
        res = await agent.handle_message(customer_id, text)
        reply_text = res["reply"]

    twiml = f'<?xml version="1.0" encoding="UTF-8"?><Response><Message>{xml_escape(reply_text)}</Message></Response>'
    return Response(content=twiml, media_type="application/xml")
