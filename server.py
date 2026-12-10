"""FastAPI backend for Kirana Store Agent & Live MCP Dashboard."""

from __future__ import annotations

import asyncio
import os
import time
import uuid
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
CUSTOMER_HTML = ROOT_DIR / "web" / "customer.html"
OWNER_HTML = ROOT_DIR / "web" / "owner.html"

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
recent_mcp_traces: list[dict] = []
owner_notifications: list[dict] = []


def _push_notification(
    kind: str,
    title: str,
    message: str,
    bill_id: str | None = None,
    amount: float | None = None,
    customer_name: str | None = None,
    payment_status: str | None = None,
) -> dict:
    notif = {
        "id": f"notif-{uuid.uuid4().hex[:8]}",
        "kind": kind,
        "title": title,
        "message": message,
        "bill_id": bill_id,
        "amount": amount,
        "customer_name": customer_name,
        "payment_status": payment_status,
        "created_at": time.time(),
    }
    owner_notifications.insert(0, notif)
    del owner_notifications[30:]
    return notif


async def _ensure_ready() -> None:
    init_db()
    if not hub.connected:
        await hub.connect()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    try:
        await hub.connect()
    except Exception:
        pass
    try:
        yield
    finally:
        if hub.connected:
            await hub.close()


app = FastAPI(title="Kirana Store MCP Agent", lifespan=lifespan)
app.include_router(whatsapp_router(agent))


class ChatRequest(BaseModel):
    customer: str = "9876543210"
    message: str
    quote_id: str | None = None


class RestockRequest(BaseModel):
    product_id: str
    delta: int = 10


class DraftUpdateRequest(BaseModel):
    message_text: str


@app.get("/health")
async def health() -> dict:
    await _ensure_ready()
    return {
        "status": "ok",
        "mcp_connected": hub.connected,
        "mcp_servers": list(hub.sessions.keys()),
        "mcp_tools_count": len(hub.tools_metadata),
        "twilio_configured": bool(os.environ.get("TWILIO_ACCOUNT_SID") and os.environ.get("TWILIO_AUTH_TOKEN")),
        "demo_customer": os.environ.get("DEMO_CUSTOMER", ""),
    }


@app.get("/", response_class=HTMLResponse)
@app.get("/customer", response_class=HTMLResponse)
async def index() -> str:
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
    bill = res.get("bill")
    if bill and not bill.get("idempotent_replay"):
        _push_notification(
            kind="new_order",
            title=f"NEW ORDER {bill.get('bill_id')}",
            message=f"{bill.get('customer_name', req.customer)} placed an order for ₹{bill.get('total')}",
            bill_id=bill.get("bill_id"),
            amount=bill.get("total"),
            customer_name=bill.get("customer_name", req.customer),
            payment_status="Pending Payment",
        )
    return res


@app.get("/api/state")
async def get_state(customer: str = "9876543210") -> dict:
    await _ensure_ready()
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
        "recent_mcp_traces": recent_mcp_traces,
        "notifications": owner_notifications,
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


@app.post("/api/inventory/restock")
async def restock_item(req: RestockRequest) -> dict:
    await _ensure_ready()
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
    await _ensure_ready()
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
    await _ensure_ready()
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


@app.post("/api/drafts/{draft_id}/send")
async def send_draft(draft_id: str) -> dict:
    async with demo_lock:
        return await hub.call_tool("mark_draft_sent", {"draft_id": draft_id})


class PaymentOrderRequest(BaseModel):
    bill_id: str


class RazorpayVerifyRequest(BaseModel):
    bill_id: str
    razorpay_order_id: str
    razorpay_payment_id: str
    method: str = "UPI"


@app.post("/api/payments/razorpay/create-order")
async def create_razorpay_order(req: PaymentOrderRequest) -> dict:
    await _ensure_ready()
    bill_res = await hub.call_tool("get_bill", {"bill_id": req.bill_id})
    if not bill_res.get("found"):
        return {"success": False, "error": f"Bill {req.bill_id} not found"}
    bill = bill_res["bill"]
    amount_paise = int(bill.get("total_paise") or round(float(bill.get("total", 0)) * 100))

    key_id = os.environ.get("RAZORPAY_KEY_ID", "").strip()
    key_secret = os.environ.get("RAZORPAY_KEY_SECRET", "").strip()
    if key_id and key_secret:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(
                "https://api.razorpay.com/v1/orders",
                auth=(key_id, key_secret),
                json={
                    "amount": amount_paise,
                    "currency": "INR",
                    "receipt": req.bill_id,
                    "payment_capture": 1,
                },
            )
            if resp.status_code in (200, 201):
                rzp = resp.json()
                return {
                    "success": True,
                    "mode": "razorpay_test_api",
                    "key_id": key_id,
                    "order_id": rzp["id"],
                    "amount_paise": rzp["amount"],
                    "amount": round(rzp["amount"] / 100.0, 2),
                    "currency": rzp["currency"],
                    "bill_id": req.bill_id,
                }

    return {
        "success": True,
        "mode": "razorpay_test_simulator",
        "key_id": "rzp_test_kirana_demo",
        "order_id": f"order_test_{req.bill_id}_{uuid.uuid4().hex[:6]}",
        "amount_paise": amount_paise,
        "amount": round(amount_paise / 100.0, 2),
        "currency": "INR",
        "bill_id": req.bill_id,
    }


@app.post("/api/payments/razorpay/verify")
async def verify_razorpay_payment(req: RazorpayVerifyRequest) -> dict:
    await _ensure_ready()
    trace: list[dict] = []
    res = await hub.call_tool(
        "set_bill_payment",
        {
            "bill_id": req.bill_id,
            "payment_mode": f"Razorpay Test ({req.method})",
            "status": "paid",
            "add_to_udhaar": False,
        },
        trace=trace,
    )
    if trace:
        recent_mcp_traces[:0] = trace
        del recent_mcp_traces[40:]
    if res.get("success") and not res.get("already_settled"):
        _push_notification(
            kind="payment_received",
            title=f"PAYMENT RECEIVED • {req.bill_id}",
            message=f"₹{res.get('total')} paid via Razorpay Test ({req.method}) • {req.razorpay_payment_id}",
            bill_id=req.bill_id,
            amount=res.get("total"),
            payment_status="Paid (Razorpay)",
        )
    return res


@app.post("/api/payments/udhaar")
async def pay_via_udhaar(req: PaymentOrderRequest) -> dict:
    await _ensure_ready()
    trace: list[dict] = []
    res = await hub.call_tool(
        "set_bill_payment",
        {
            "bill_id": req.bill_id,
            "payment_mode": "Shop Udhaar (Pay Later)",
            "status": "udhaar",
            "add_to_udhaar": True,
        },
        trace=trace,
    )
    if trace:
        recent_mcp_traces[:0] = trace
        del recent_mcp_traces[40:]
    if res.get("success") and not res.get("already_settled"):
        _push_notification(
            kind="udhaar_added",
            title=f"UDHAAR RECORDED • {req.bill_id}",
            message=f"₹{res.get('total')} added to shop Udhaar (New balance: ₹{res.get('udhaar_balance')})",
            bill_id=req.bill_id,
            amount=res.get("total"),
            payment_status="Udhaar",
        )
    return res


@app.post("/api/notifications/clear")
async def clear_notifications() -> dict:
    owner_notifications.clear()
    return {"cleared": True}


@app.post("/api/reset")
async def reset_demo() -> dict:
    async with demo_lock:
        init_db(reset=True)
        agent.pending_orders.clear()
        agent.pending_recall.clear()
        recent_mcp_traces.clear()
        owner_notifications.clear()
        return {"reset": True}
