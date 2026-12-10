"""Async Supabase PostgREST sync for chat messages, bills, customers, and owner notifications."""

from __future__ import annotations

import os
from typing import Any

import httpx

DEFAULT_SUPABASE_URL = "https://ewmgihiyvbwgpvfvomto.supabase.co"
DEFAULT_SUPABASE_KEY = "sb_publishable_Xjrq20P9OZgu0Al1Y8oHYg_wbE7GufH"


def _config() -> tuple[str, str]:
    url = os.environ.get("SUPABASE_URL", DEFAULT_SUPABASE_URL).rstrip("/")
    key = os.environ.get("SUPABASE_KEY", DEFAULT_SUPABASE_KEY).strip()
    return url, key


def _headers(prefer: str = "return=minimal") -> dict[str, str]:
    _, key = _config()
    return {
        "apikey": key,
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
        "Prefer": prefer,
    }


def is_enabled() -> bool:
    return os.environ.get("KIRANA_DISABLE_SUPABASE", "").lower() not in ("1", "true", "yes")


async def save_chat_message(
    customer_phone: str,
    role: str,
    message: str,
    metadata: dict[str, Any] | None = None,
) -> None:
    if not is_enabled() or not message:
        return
    url, _ = _config()
    phone = "".join(ch for ch in customer_phone if ch.isdigit())[-10:] or customer_phone
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            await client.post(
                f"{url}/rest/v1/kirana_chat_messages",
                headers=_headers(),
                json={
                    "customer_phone": phone,
                    "role": role,
                    "message": message,
                    "metadata": metadata or {},
                },
            )
    except Exception:
        pass


def _normalize_phone(customer_phone: str) -> str:
    return "".join(ch for ch in customer_phone if ch.isdigit())[-10:] or customer_phone


async def _supabase_get(table: str, params: dict[str, str]) -> list[dict[str, Any]]:
    if not is_enabled():
        return []
    url, _ = _config()
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(
                f"{url}/rest/v1/{table}",
                headers=_headers("return=representation"),
                params=params,
            )
            if resp.status_code == 200:
                data = resp.json()
                return data if isinstance(data, list) else []
    except Exception:
        pass
    return []


async def fetch_chat_history(customer_phone: str, limit: int = 60) -> list[dict[str, Any]]:
    phone = _normalize_phone(customer_phone)
    return await _supabase_get(
        "kirana_chat_messages",
        {
            "customer_phone": f"eq.{phone}",
            "order": "created_at.asc",
            "limit": str(limit),
        },
    )


async def fetch_recent_chat(customer_phone: str, limit: int = 8) -> list[dict[str, Any]]:
    """Fetch the latest chat turns in chronological order for LLM context."""
    phone = _normalize_phone(customer_phone)
    rows = await _supabase_get(
        "kirana_chat_messages",
        {
            "customer_phone": f"eq.{phone}",
            "order": "created_at.desc",
            "limit": str(limit),
        },
    )
    return list(reversed(rows))


async def upsert_customer(phone: str, name: str, udhaar_balance_paise: int = 0) -> None:
    if not is_enabled():
        return
    url, _ = _config()
    norm_phone = "".join(ch for ch in phone if ch.isdigit())[-10:] or phone
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            await client.post(
                f"{url}/rest/v1/kirana_customers",
                headers=_headers("resolution=merge-duplicates,return=minimal"),
                json={
                    "phone": norm_phone,
                    "name": name,
                    "udhaar_balance_paise": int(udhaar_balance_paise),
                },
            )
    except Exception:
        pass


async def fetch_all_customers() -> list[dict[str, Any]]:
    if not is_enabled():
        return []
    url, _ = _config()
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(
                f"{url}/rest/v1/kirana_customers",
                headers=_headers("return=representation"),
                params={"order": "updated_at.desc"},
            )
            if resp.status_code == 200:
                rows = resp.json()
                for r in rows:
                    r["udhaar_balance"] = round(int(r.get("udhaar_balance_paise", 0)) / 100.0, 2)
                return rows
    except Exception:
        pass
    return []


async def upsert_bill(bill: dict[str, Any], customer_phone: str) -> None:
    if not is_enabled():
        return
    url, _ = _config()
    norm_phone = "".join(ch for ch in customer_phone if ch.isdigit())[-10:] or customer_phone
    total_paise = int(bill.get("total_paise") or round(float(bill.get("total", 0)) * 100))
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            await client.post(
                f"{url}/rest/v1/kirana_bills",
                headers=_headers("resolution=merge-duplicates,return=minimal"),
                json={
                    "id": bill["bill_id"],
                    "customer_phone": norm_phone,
                    "customer_name": bill.get("customer_name", norm_phone),
                    "items_json": bill.get("items") or bill.get("items_json") or [],
                    "total_paise": total_paise,
                    "total": round(total_paise / 100.0, 2),
                    "payment_mode": bill.get("payment_mode", "UPI/Cash"),
                    "status": bill.get("status", "confirmed"),
                    "receipt_text": bill.get("receipt_text", ""),
                },
            )
    except Exception:
        pass


async def fetch_bills(limit: int = 20, *, customer_phone: str | None = None) -> list[dict[str, Any]]:
    params = {"order": "created_at.desc", "limit": str(limit)}
    if customer_phone is not None:
        params["customer_phone"] = f"eq.{_normalize_phone(customer_phone)}"
    return await _supabase_get("kirana_bills", params)


async def fetch_customer_bills(customer_phone: str, limit: int = 5) -> list[dict[str, Any]]:
    """Fetch recent bills for one customer from Supabase."""
    return await fetch_bills(limit=limit, customer_phone=customer_phone)


async def fetch_bill_by_id(bill_id: str) -> dict[str, Any] | None:
    """Fetch a single bill by ID from Supabase."""
    rows = await _supabase_get("kirana_bills", {"id": f"eq.{bill_id}", "limit": "1"})
    return rows[0] if rows else None


async def save_notification(notif: dict[str, Any]) -> None:
    if not is_enabled():
        return
    url, _ = _config()
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            await client.post(
                f"{url}/rest/v1/kirana_notifications",
                headers=_headers("resolution=merge-duplicates,return=minimal"),
                json={
                    "id": notif["id"],
                    "kind": notif["kind"],
                    "title": notif["title"],
                    "message": notif["message"],
                    "bill_id": notif.get("bill_id"),
                    "amount": notif.get("amount"),
                    "customer_name": notif.get("customer_name"),
                    "payment_status": notif.get("payment_status"),
                },
            )
    except Exception:
        pass


async def fetch_notifications(limit: int = 30) -> list[dict[str, Any]]:
    if not is_enabled():
        return []
    url, _ = _config()
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(
                f"{url}/rest/v1/kirana_notifications",
                headers=_headers("return=representation"),
                params={"order": "created_at.desc", "limit": str(limit)},
            )
            if resp.status_code == 200:
                return resp.json()
    except Exception:
        pass
    return []


async def clear_chat_history(customer_phone: str) -> None:
    if not is_enabled():
        return
    url, _ = _config()
    phone = "".join(ch for ch in customer_phone if ch.isdigit())[-10:] or customer_phone
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            await client.delete(
                f"{url}/rest/v1/kirana_chat_messages",
                headers=_headers(),
                params={"customer_phone": f"eq.{phone}"},
            )
    except Exception:
        pass


async def clear_notifications() -> None:
    if not is_enabled():
        return
    url, _ = _config()
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            await client.delete(
                f"{url}/rest/v1/kirana_notifications",
                headers=_headers(),
                params={"id": "neq.__none__"},
            )
    except Exception:
        pass


async def reset_cloud_demo() -> None:
    if not is_enabled():
        return
    url, _ = _config()
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            for tbl in ("kirana_chat_messages", "kirana_notifications", "kirana_bills"):
                await client.delete(
                    f"{url}/rest/v1/{tbl}",
                    headers=_headers(),
                    params={"id": "neq.__none__"},
                )
            await client.delete(
                f"{url}/rest/v1/kirana_customers",
                headers=_headers(),
                params={"phone": "neq.__none__"},
            )
    except Exception:
        pass
