"""FastAPI backend for Kirana Store Agent & Live MCP Dashboard."""

from __future__ import annotations

import asyncio
import base64
import hmac
import os
import re
import secrets
import time
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs
from xml.sax.saxutils import escape as xml_escape

import httpx
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from pydantic import BaseModel

from agent.kirana_agent import KiranaAgent
from agent.mcp_hub import MCPHub
from db import supabase_sync as sb, udhaar_payments
from db.store_db import get_connection, init_db, row_to_dict
from voice import voice_router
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


def _list_notifications(limit: int = 30) -> list[dict]:
    conn = get_connection()
    rows = conn.execute(
        "SELECT * FROM owner_notifications ORDER BY created_at DESC LIMIT ?", (limit,)
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def _list_all_customers() -> list[dict]:
    conn = get_connection()
    rows = conn.execute("SELECT * FROM customers ORDER BY created_at DESC").fetchall()
    conn.close()
    return [row_to_dict(r) for r in rows]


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


async def _record_turn(customer_identifier: str, user_message: str, res: dict, source: str = "chat") -> None:
    """Persist chat logs, MCP traces, bills, and owner notifications for chat or voice."""
    cust = res.get("customer") or {}
    phone = cust.get("phone") or customer_identifier
    user_text = f"[Voice] {user_message}" if source == "voice" and user_message else user_message
    if user_text:
        await sb.save_chat_message(phone, "user", user_text)
    await sb.save_chat_message(phone, "bot", res.get("reply", ""))
    if cust:
        await sb.upsert_customer(
            phone,
            cust.get("name", phone),
            int(cust.get("udhaar_balance_paise") or 0),
        )
    trace = res.get("mcp_trace", [])
    if trace:
        recent_mcp_traces[:0] = list(reversed(trace))
        del recent_mcp_traces[40:]
    bill = res.get("bill")
    if bill and not bill.get("idempotent_replay"):
        await sb.upsert_bill(bill, phone)
        if bill.get("notification"):
            await sb.save_notification(bill["notification"])


async def _record_voice_turn(customer_identifier: str, transcript: str, res: dict) -> None:
    await _record_turn(customer_identifier, transcript, res, source="voice")


app = FastAPI(title="Kirana Store MCP Agent", lifespan=lifespan)
_cors_origins = [
    o.strip() for o in os.environ.get("CORS_ALLOW_ORIGINS", "*").split(",") if o.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins or ["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(whatsapp_router(agent))
app.include_router(voice_router(agent, demo_lock, ensure_ready=_ensure_ready, on_turn=_record_voice_turn))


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
        "mcp_mode": hub.mode,
        "mcp_servers": list(dict.fromkeys(hub.tool_to_server.values())),
        "mcp_tools_count": len(hub.tools_metadata),
        "ai_enabled": agent.deepseek.enabled,
        "ai_provider": agent.deepseek.provider,
        "deepseek_configured": agent.deepseek.enabled,
        "twilio_configured": bool(os.environ.get("TWILIO_ACCOUNT_SID") and os.environ.get("TWILIO_AUTH_TOKEN")),
        "voice_configured": bool(
            os.environ.get("TWILIO_AUTH_TOKEN")
            and os.environ.get("VOICE_PUBLIC_BASE_URL", "").startswith("https://")
        ),
        "demo_customer": os.environ.get("DEMO_CUSTOMER", ""),
    }


@app.get("/", response_class=HTMLResponse)
@app.get("/customer", response_class=HTMLResponse)
async def index() -> str:
    page = CUSTOMER_HTML.read_text(encoding="utf-8")
    phone = os.environ.get("KIRANA_OWNER_PHONE", "").strip()
    if re.fullmatch(r"\+[1-9][0-9]{7,14}", phone):
        call_link = f'<a class="call-owner" href="tel:{phone}">Call shop</a>'
        return page.replace("<!-- shop-call-link -->", call_link)
    return page


OWNER_SESSION_COOKIE = "kirana_owner_session"
OWNER_SESSION_AGE = 8 * 60 * 60


class OwnerLoginRequest(BaseModel):
    password: str


def _owner_password() -> str:
    return os.environ.get("KIRANA_OWNER_PASSWORD", "").strip()


def _owner_signature(password: str, payload: str) -> str:
    return hmac.digest(password.encode(), f"kirana-owner:{payload}".encode(), "sha256").hex()


def require_owner(request: Request) -> None:
    password = _owner_password()
    token = request.cookies.get(OWNER_SESSION_COOKIE, "")
    payload, _, signature = token.rpartition(".")
    expires, _, nonce = payload.partition(".")
    if (
        not password or len(nonce) != 24 or len(expires) > 12
        or not expires.isascii() or not expires.isdigit() or int(expires) <= time.time()
        or not hmac.compare_digest(signature.encode(), _owner_signature(password, payload).encode())
    ):
        raise HTTPException(401, "Sign in to view the owner dashboard.")


def _set_owner_session(response: Response, request: Request, password: str) -> Response:
    payload = f"{int(time.time()) + OWNER_SESSION_AGE}.{secrets.token_hex(12)}"
    response.set_cookie(
        OWNER_SESSION_COOKIE, f"{payload}.{_owner_signature(password, payload)}",
        max_age=OWNER_SESSION_AGE, httponly=True, samesite="strict", path="/api",
        secure=request.url.hostname not in {"127.0.0.1", "localhost", "::1"},
    )
    return response


@app.post("/api/owner/login")
async def owner_login(req: OwnerLoginRequest, request: Request) -> Response:
    password = _owner_password()
    if not password:
        raise HTTPException(503, "Owner login has not been configured.")
    if not hmac.compare_digest(req.password.encode(), password.encode()):
        raise HTTPException(401, "Incorrect password.")
    return _set_owner_session(
        JSONResponse({"signed_in": True}, headers={"Cache-Control": "no-store"}), request, password
    )


@app.get("/api/owner/access")
async def owner_access(request: Request) -> Response:
    headers = {"Cache-Control": "no-store"}
    dashboard = RedirectResponse("/owner", status_code=303, headers=headers)
    password = _owner_password()
    if not password:
        return PlainTextResponse(
            "Owner access is not configured. Set KIRANA_OWNER_PASSWORD on the backend.",
            status_code=503, headers=headers,
        )

    scheme, _, encoded = request.headers.get("Authorization", "").partition(" ")
    try:
        credentials = base64.b64decode(encoded, validate=True) if scheme.lower() == "basic" else b""
    except ValueError:
        credentials = b""
    username, _, supplied = credentials.partition(b":")
    if username == b"owner" and hmac.compare_digest(supplied, password.encode()):
        return _set_owner_session(dashboard, request, password)

    return PlainTextResponse(
        "Enter owner as the username and your shop password.",
        status_code=401, headers={**headers, "WWW-Authenticate": 'Basic realm="KiranaDesk owner", charset="UTF-8"'},
    )


@app.post("/api/owner/logout")
async def owner_logout() -> Response:
    response = JSONResponse({"signed_in": False}, headers={"Cache-Control": "no-store"})
    response.delete_cookie(OWNER_SESSION_COOKIE, path="/api")
    return response


@app.get("/owner", response_class=HTMLResponse)
async def owner_dashboard() -> str:
    return OWNER_HTML.read_text(encoding="utf-8")


@app.post("/api/chat")
async def chat(req: ChatRequest) -> dict:
    await _ensure_ready()
    res = await agent.handle_message(req.customer, req.message, req.quote_id)
    await _record_turn(req.customer, req.message, res, source="chat")
    return res


@app.get("/api/state")
async def get_customer_state(response: Response, customer: str = "9876543210") -> dict:
    response.headers["Cache-Control"] = "no-store"
    await _ensure_ready()
    profile_result = await hub.call_tool("get_customer_profile", {"identifier": customer})
    profile = profile_result.get("customer")
    inventory = await hub.call_tool("list_inventory", {})
    phone = profile["phone"] if profile else customer
    cloud_bills, messages = await asyncio.gather(sb.fetch_bills(10, customer_phone=phone), sb.fetch_chat_history(phone))
    local_bills = []
    if profile:
        result = await hub.call_tool("list_recent_bills", {"customer_id": profile["id"], "limit": 10})
        local_bills = result.get("bills", [])
    bills = {bill["id"]: bill for bill in cloud_bills}
    bills.update({bill["id"]: bill for bill in local_bills})
    return {
        "customer": profile, "inventory": inventory.get("products", []), "chat_history": messages,
        "bills": sorted(bills.values(), key=lambda bill: bill.get("created_at") or "", reverse=True),
    }


@app.get("/api/owner/state", dependencies=[Depends(require_owner)])
async def get_state(response: Response, customer: str = "9876543210") -> dict:
    response.headers["Cache-Control"] = "no-store"
    await _ensure_ready()
    inv = await hub.call_tool("list_inventory", {})
    low = await hub.call_tool("get_low_stock_products", {})
    bills = await hub.call_tool("list_recent_bills", {"limit": 30})
    drafts = await hub.call_tool("list_reorder_drafts", {})
    prof = await hub.call_tool("get_customer_profile", {"identifier": customer})

    history = {"purchases": []}
    customer_bills = []
    insights = {"behavior": [], "suggestions": []}
    if prof.get("found"):
        insights = await hub.call_tool("get_customer_suggestions", {"customer_id": prof["customer"]["id"]})
        history = await hub.call_tool(
            "get_purchase_history",
            {"customer_id": prof["customer"]["id"], "limit": 10},
        )

        ledger = await hub.call_tool(
            "list_recent_bills", {"customer_id": prof["customer"]["id"], "limit": 30}
        )
        customer_bills = ledger.get("bills", [])

    sb_notifs, sb_customers, sb_bills, chat_history = await asyncio.gather(
        sb.fetch_notifications(), sb.fetch_all_customers(), sb.fetch_bills(30),
        sb.fetch_chat_history(customer),
    )

    local_notifs = _list_notifications()
    local_customers = _list_all_customers()
    local_bills = bills.get("bills", [])

    bills_by_id = {bill["id"]: bill for bill in sb_bills}
    bills_by_id.update({bill["id"]: bill for bill in local_bills})
    merged_bills = sorted(bills_by_id.values(), key=lambda bill: bill.get("created_at") or "", reverse=True)

    notifications_by_id = {note["id"]: note for note in sb_notifs}
    notifications_by_id.update({note["id"]: note for note in local_notifs})

    def event_time(note: dict) -> float:
        value = note["created_at"]
        if isinstance(value, str):
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        return float(value)

    merged_notifs = sorted(notifications_by_id.values(), key=event_time, reverse=True)
    for note in merged_notifs:
        note["bill"] = bills_by_id.get(note.get("bill_id"))

    cust_map = {c["phone"]: c for c in local_customers}
    for c in sb_customers:
        cust_map[c["phone"]] = {**cust_map.get(c["phone"], {}), **c}
    merged_customers = list(cust_map.values())

    active_cust = prof.get("customer")
    norm_phone = "".join(ch for ch in customer if ch.isdigit())[-10:] or customer
    if norm_phone in cust_map:
        active_cust = {**(active_cust or {}), **cust_map[norm_phone]}

    ledger_by_id = {
        bill["id"]: bill for bill in sb_bills
        if active_cust and bill.get("customer_phone") == active_cust.get("phone")
    }
    ledger_by_id.update({bill["id"]: bill for bill in customer_bills})

    return {
        "mcp_servers": ["inventory", "billing", "customer_memory", "supplier"],
        "mcp_tools": hub.tools_metadata,
        "recent_mcp_traces": recent_mcp_traces,
        "notifications": merged_notifs,
        "pending_udhaar_payments": udhaar_payments.pending_payments(),
        "all_customers": merged_customers,
        "chat_history": chat_history,
        "inventory": inv.get("products", []),
        "low_stock": low.get("low_stock_products", []),
        "bills": merged_bills,
        "drafts": drafts.get("drafts", []),
        "customer": active_cust,
        "customer_history": history.get("purchases", []),
        "customer_bills": sorted(ledger_by_id.values(), key=lambda bill: bill.get("created_at") or "", reverse=True),
        "customer_behavior": insights.get("behavior", []),
        "customer_suggestions": insights.get("suggestions", []),
    }


@app.get("/api/cart")
async def get_cart(customer: str = "9876543210") -> dict:
    profile = await hub.call_tool("get_or_create_customer", {"identifier": customer})
    cart = agent._load_cart(profile["customer"]["id"]) if profile.get("found") else None
    return {"cart": agent._quote_info(cart) if cart else None}


@app.get("/api/invoices", dependencies=[Depends(require_owner)])
async def invoices(limit: int = 20) -> dict:
    return await hub.call_tool("list_recent_bills", {"limit": max(1, min(limit, 100))})


@app.get("/api/invoices/{invoice_id}", dependencies=[Depends(require_owner)])
async def invoice(invoice_id: str) -> dict:
    return await hub.call_tool("get_bill", {"bill_id": invoice_id})


@app.post("/api/inventory/restock", dependencies=[Depends(require_owner)])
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


@app.post("/api/drafts/generate", dependencies=[Depends(require_owner)])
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


@app.post("/api/drafts/{draft_id}/edit", dependencies=[Depends(require_owner)])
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


@app.post("/api/drafts/{draft_id}/send", dependencies=[Depends(require_owner)])
async def send_draft(draft_id: str) -> dict:
    async with demo_lock:
        return await hub.call_tool("mark_draft_sent", {"draft_id": draft_id})


class UdhaarPaymentRequest(BaseModel):
    customer: str
    amount_paise: int
    reference: str


class UdhaarReviewRequest(BaseModel):
    reference: str = ""
    approve: bool = True


def _udhaar_upi_id() -> str:
    value = os.getenv("KIRANA_UPI_ID", "").strip()
    return value if re.fullmatch(r"[A-Za-z0-9._-]{2,64}@[A-Za-z0-9.-]{2,64}", value) else ""


@app.get("/api/payments/udhaar/balance")
async def udhaar_balance(response: Response, customer: str) -> dict:
    response.headers["Cache-Control"] = "no-store"
    await _ensure_ready()
    result = await hub.call_tool("get_customer_profile", {"identifier": customer})
    profile = result.get("customer") or {}
    return {
        "amount_paise": profile.get("udhaar_balance_paise") or 0,
        "upi_id": _udhaar_upi_id(),
        "pending": bool(profile and udhaar_payments.is_pending(profile["id"])),
    }


@app.post("/api/payments/udhaar/submit")
async def submit_udhaar_payment(req: UdhaarPaymentRequest) -> dict:
    if not _udhaar_upi_id():
        raise HTTPException(503, "Online Udhaar payment is not set up. Ask the shopkeeper.")
    reference = req.reference.strip().upper()
    if req.amount_paise <= 0 or not re.fullmatch(r"[A-Z0-9]{6,32}", reference):
        raise HTTPException(422, "Enter a valid UPI transaction reference.")
    await _ensure_ready()
    profile = await hub.call_tool("get_customer_profile", {"identifier": req.customer})
    if not profile.get("found"):
        raise HTTPException(404, "Customer not found.")
    payment = udhaar_payments.submit_payment(profile["customer"]["id"], req.amount_paise, reference)
    notification = payment.pop("notification", None)
    if notification:
        await sb.save_notification(notification)
    return payment


@app.post("/api/payments/udhaar/{payment_id}/review", dependencies=[Depends(require_owner)])
async def review_udhaar_payment(payment_id: str, req: UdhaarReviewRequest) -> dict:
    await _ensure_ready()
    result = udhaar_payments.review_payment(payment_id, req.reference.strip().upper(), req.approve)
    notification = result.pop("notification", None)
    customer = result.pop("customer", None)
    bills = result.pop("bills", [])
    if customer:
        await sb.upsert_customer(customer["phone"], customer["name"], customer["udhaar_balance_paise"])
        for bill in bills:
            await sb.upsert_bill({
                **bill, "bill_id": bill["id"], "customer_name": customer["name"], "items": bill["items_json"],
            }, customer["phone"])
    if notification:
        await sb.save_notification(notification)
    return result


class PaymentOrderRequest(BaseModel):
    bill_id: str
    fulfillment: str = "pickup"


@app.post("/api/payments/upi")
async def pay_via_upi_qr(req: PaymentOrderRequest) -> dict:
    await _ensure_ready()
    trace: list[dict] = []
    mode_label = (
        "Home Delivery • UPI QR (Manually recorded)"
        if req.fulfillment == "delivery"
        else "UPI QR (Manually recorded)"
    )
    res = await hub.call_tool(
        "set_bill_payment",
        {
            "bill_id": req.bill_id,
            "payment_mode": mode_label,
            "status": "paid",
            "add_to_udhaar": False,
            "allow_udhaar_payment": False,
        },
        trace=trace,
    )
    if trace:
        recent_mcp_traces[:0] = trace
        del recent_mcp_traces[40:]
    if res.get("success") and not res.get("already_settled"):
        if res.get("notification"):
            await sb.save_notification(res["notification"])
        bill_res = await hub.call_tool("get_bill", {"bill_id": req.bill_id})
        if bill_res.get("found"):
            b = bill_res["bill"]
            b["bill_id"] = b["id"]
            b["items"] = b["items_json"]
            profile = await hub.call_tool("get_customer_profile", {"identifier": b["customer_id"]})
            if profile.get("found"):
                c = profile["customer"]
                b["customer_name"] = c["name"]
                await sb.upsert_bill(b, c["phone"])
                await sb.upsert_customer(c["phone"], c["name"], res["udhaar_balance_paise"])
    return res


@app.post("/api/orders/takeaway")
async def mark_takeaway(req: PaymentOrderRequest) -> dict:
    await _ensure_ready()
    trace: list[dict] = []
    res = await hub.call_tool(
        "set_bill_payment",
        {
            "bill_id": req.bill_id,
            "payment_mode": "Take Away (Pack Order)",
            "status": "takeaway_packing",
            "add_to_udhaar": False,
        },
        trace=trace,
    )
    if trace:
        recent_mcp_traces[:0] = trace
        del recent_mcp_traces[40:]
    if res.get("success") and not res.get("already_settled"):
        if res.get("notification"):
            await sb.save_notification(res["notification"])
        bill_res = await hub.call_tool("get_bill", {"bill_id": req.bill_id})
        if bill_res.get("found"):
            b = bill_res["bill"]
            b["bill_id"] = b["id"]
            b["items"] = b["items_json"]
            profile = await hub.call_tool("get_customer_profile", {"identifier": b["customer_id"]})
            if profile.get("found"):
                c = profile["customer"]
                b["customer_name"] = c["name"]
                await sb.upsert_bill(b, c["phone"])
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
        if res.get("notification"):
            await sb.save_notification(res["notification"])
        bill_res = await hub.call_tool("get_bill", {"bill_id": req.bill_id})
        if bill_res.get("found"):
            b = bill_res["bill"]
            b["bill_id"] = b["id"]
            b["items"] = b["items_json"]
            profile = await hub.call_tool("get_customer_profile", {"identifier": b["customer_id"]})
            if profile.get("found"):
                c = profile["customer"]
                b["customer_name"] = c["name"]
                await sb.upsert_bill(b, c["phone"])
                await sb.upsert_customer(c["phone"], c["name"], int(res.get("udhaar_balance_paise") or 0))
    return res


@app.post("/api/notifications/clear", dependencies=[Depends(require_owner)])
async def clear_notifications() -> dict:
    conn = get_connection()
    conn.execute("DELETE FROM owner_notifications")
    conn.commit()
    conn.close()
    await sb.clear_notifications()
    return {"cleared": True}


@app.post("/api/reset", dependencies=[Depends(require_owner)])
async def reset_demo() -> dict:
    async with demo_lock:
        init_db(reset=True)
        agent.pending_orders.clear()
        agent.pending_recall.clear()
        recent_mcp_traces.clear()
        await sb.reset_cloud_demo()
        return {"reset": True}


class VoiceSTTRequest(BaseModel):
    audio_base64: str
    mime_type: str = "audio/webm"


@app.get("/api/voice/stt")
async def voice_stt_capability() -> Response:
    available = bool(os.environ.get("SARVAM_API_KEY", "").strip())
    return JSONResponse({"available": available}, headers={"Cache-Control": "no-store"})


@app.post("/api/voice/stt")
async def voice_stt(req: VoiceSTTRequest) -> Response:
    """Transcribe a short browser recording with the configured speech provider."""
    sarvam_key = os.environ.get("SARVAM_API_KEY", "").strip()
    if not sarvam_key:
        return JSONResponse({"success": False, "error": "Voice service is unavailable."}, status_code=503)

    mime_type = req.mime_type.split(";", 1)[0].strip().lower()
    extensions = {"audio/webm": "webm", "audio/mp4": "mp4", "audio/wav": "wav", "audio/ogg": "ogg"}
    ext = extensions.get(mime_type)
    if ext is None:
        return JSONResponse({"success": False, "error": "Unsupported recording type."}, status_code=415)

    raw_b64 = req.audio_base64.rsplit(",", 1)[-1]
    if len(raw_b64) > 4_000_000:
        return JSONResponse({"success": False, "error": "Recording is too large."}, status_code=413)
    try:
        audio_bytes = base64.b64decode(raw_b64, validate=True)
    except ValueError:
        audio_bytes = b""
    if not audio_bytes:
        return JSONResponse({"success": False, "error": "Invalid audio data."}, status_code=400)

    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(
                "https://api.sarvam.ai/speech-to-text",
                headers={"api-subscription-key": sarvam_key},
                files={"file": (f"order.{ext}", audio_bytes, mime_type)},
                data={"model": "saarika:v2.5", "language_code": "unknown"},
            )
        resp.raise_for_status()
        data = resp.json()
    except (httpx.HTTPError, ValueError):
        return JSONResponse({"success": False, "error": "Voice service is unavailable."}, status_code=502)
    return JSONResponse({
        "success": True,
        "transcript": (data.get("transcript") or "").strip(),
        "language_code": data.get("language_code", ""),
    })


@app.post("/webhook/voice")
async def voice_incoming() -> Response:
    """Telephony incoming voice call webhook: greets caller and gathers Hinglish/English speech."""
    twiml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Response>'
        '<Gather input="speech" language="en-IN" speechTimeout="auto" action="/webhook/voice/gather" method="POST">'
        '<Say language="en-IN">Namaste! Sharma Kirana Store mein aapka swagat hai. Bataiye aaj kya pack karna hai?</Say>'
        '</Gather>'
        '<Say language="en-IN">Koi awaaz nahi aayi. Phir se call kijiye. Dhanyavaad.</Say>'
        '</Response>'
    )
    return Response(content=twiml, media_type="application/xml")


@app.post("/webhook/voice/gather")
async def voice_gather(request: Request) -> Response:
    """Processes speech-to-text transcript through Kirana Agent + MCP tools and replies via TTS."""
    await _ensure_ready()
    raw_body = (await request.body()).decode("utf-8")
    form = parse_qs(raw_body)
    caller_raw = (form.get("From") or [""])[0]
    speech = (form.get("SpeechResult") or [""])[0].strip()
    caller = caller_raw.lstrip("+").strip()
    customer_id = os.environ.get("DEMO_CUSTOMER", "").strip() or caller or "9876543210"

    if not speech:
        reply_text = "Maaf kijiye, sunai nahi diya. Kripya apna order dobara boliye."
        done = False
    else:
        await sb.save_chat_message(customer_id, "user", f"📞 {speech}")
        res = await agent.handle_message(customer_id, speech)
        reply_text = res.get("reply", "Theek hai.")
        await sb.save_chat_message(customer_id, "bot", reply_text)
        bill = res.get("bill")
        if bill and not bill.get("idempotent_replay"):
            if bill.get("notification"):
                await sb.save_notification(bill["notification"])
            await sb.upsert_bill(bill, customer_id)
        done = bool(bill or res.get("cart_cancelled"))

    clean_tts = xml_escape(reply_text.replace("*", "").replace("🧾", "").replace("🧠", ""))
    if done:
        twiml = f'<?xml version="1.0" encoding="UTF-8"?><Response><Say language="en-IN">{clean_tts}</Say><Hangup/></Response>'
    else:
        twiml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Response>'
            '<Gather input="speech" language="en-IN" speechTimeout="auto" action="/webhook/voice/gather" method="POST">'
            f'<Say language="en-IN">{clean_tts}</Say>'
            '</Gather>'
            '</Response>'
        )
    return Response(content=twiml, media_type="application/xml")
