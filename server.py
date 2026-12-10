"""FastAPI backend for Kirana Store Agent & Live MCP Dashboard."""

from __future__ import annotations

import asyncio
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
from whatsapp import whatsapp_router

ROOT_DIR = Path(__file__).resolve().parent
WEB_INDEX = ROOT_DIR / "web" / "index.html"

# Load .env if present (without external dependencies)
_env_file = ROOT_DIR / ".env"
if _env_file.exists():
    for _line in _env_file.read_text(encoding="utf-8").splitlines():
        _line = _line.strip()
        if _line and not _line.startswith("#") and "=" in _line:
            _k, _v = _line.split("=", 1)
            os.environ.setdefault(_k.strip(), _v.strip())

hub = MCPHub()
agent = KiranaAgent(hub)
demo_lock = asyncio.Lock()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    await hub.connect()
    try:
        yield
    finally:
        await hub.close()


app = FastAPI(title="Kirana Store MCP Agent", lifespan=lifespan)
app.include_router(whatsapp_router(agent))


class ChatRequest(BaseModel):
    customer: str = "9876543210"
    message: str
    quote_id: str | None = None


class DraftUpdateRequest(BaseModel):
    message_text: str


@app.get("/health")
async def health() -> dict:
    return {
        "status": "ok",
        "mcp_connected": hub.connected,
        "mcp_servers": list(hub.sessions.keys()),
        "mcp_tools_count": len(hub.tools_metadata),
        "twilio_configured": bool(os.environ.get("TWILIO_ACCOUNT_SID") and os.environ.get("TWILIO_AUTH_TOKEN")),
        "demo_customer": os.environ.get("DEMO_CUSTOMER", ""),
    }


@app.get("/", response_class=HTMLResponse)
async def index() -> str:
    return WEB_INDEX.read_text(encoding="utf-8")


@app.post("/api/chat")
async def chat(req: ChatRequest) -> dict:
    async with demo_lock:
        result = await agent.handle_message(req.customer, req.message, req.quote_id)
        customer = result.get("customer")
        pending = agent.pending_orders.get(customer["id"]) if customer else None
        if pending and "quote" not in result:
            result["quote"] = agent._quote_info(pending)
        return result


@app.get("/api/state")
async def get_state(customer: str = "9876543210") -> dict:
    async with demo_lock:
        return await _get_state(customer)


async def _get_state(customer: str) -> dict:
    inv = await hub.call_tool("list_inventory", {})
    low = await hub.call_tool("get_low_stock_products", {})
    bills = await hub.call_tool("list_recent_bills", {"limit": 10})
    drafts = await hub.call_tool("list_reorder_drafts", {})
    prof = await hub.call_tool("get_customer_profile", {"identifier": customer})

    history = {"purchases": []}
    insights = {"behavior": [], "suggestions": []}
    if prof.get("found"):
        insights = await hub.call_tool("get_customer_suggestions", {"customer_id": prof["customer"]["id"]})
        history = await hub.call_tool(
            "get_purchase_history",
            {"customer_id": prof["customer"]["id"], "limit": 10},
        )

    return {
        "mcp_servers": ["inventory", "billing", "customer_memory", "supplier"],
        "mcp_tools": hub.tools_metadata,
        "inventory": inv.get("products", []),
        "low_stock": low.get("low_stock_products", []),
        "bills": bills.get("bills", []),
        "drafts": drafts.get("drafts", []),
        "customer": prof.get("customer"),
        "customer_history": history.get("purchases", []),
        "customer_behavior": insights.get("behavior", []),
        "customer_suggestions": insights.get("suggestions", []),
    }


@app.get("/api/cart")
async def get_cart(customer: str = "9876543210") -> dict:
    profile = await hub.call_tool("get_or_create_customer", {"identifier": customer})
    cart = agent._load_cart(profile["customer"]["id"]) if profile.get("found") else None
    return {"cart": agent._quote_info(cart) if cart else None}


@app.get("/api/invoices")
async def invoices(limit: int = 20) -> dict:
    return await hub.call_tool("list_recent_bills", {"limit": max(1, min(limit, 100))})


@app.get("/api/invoices/{invoice_id}")
async def invoice(invoice_id: str) -> dict:
    return await hub.call_tool("get_bill", {"bill_id": invoice_id})


@app.post("/api/drafts/{draft_id}/send")
async def send_draft(draft_id: str) -> dict:
    async with demo_lock:
        return await hub.call_tool("mark_draft_sent", {"draft_id": draft_id})


@app.post("/api/reset")
async def reset_demo() -> dict:
    async with demo_lock:
        init_db(reset=True)
        agent.pending_orders.clear()
        agent.pending_recall.clear()
        return {"reset": True}
