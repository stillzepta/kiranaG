"""MCP Server 3: Customer Memory & Purchase History for Kirana Store."""

from __future__ import annotations

import json
import sys
import uuid
from datetime import datetime
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from mcp.server.mcpserver import MCPServer
from db.store_db import get_connection, init_db, row_to_dict

mcp = MCPServer("kirana-customer-memory")


@mcp.tool()
def get_customer_profile(identifier: str) -> dict:
    """Look up a regular customer by ID, phone number, or name/nickname."""
    init_db()
    q = identifier.strip().lower()
    if not q:
        return {"found": False, "identifier": identifier}
    conn = get_connection()
    rows = conn.execute("SELECT * FROM customers").fetchall()
    conn.close()

    for row in rows:
        c = row_to_dict(row)
        c_digits = "".join(ch for ch in c["phone"] if ch.isdigit())
        if (
            c["id"].lower() == q
            or c["phone"].lower() == q
            or q == c["name"].lower()
            or (c.get("nickname") and q == c["nickname"].lower())
        ):
            return {"found": True, "customer": c}

    return {"found": False, "identifier": identifier}


@mcp.tool()
def get_or_create_customer(identifier: str) -> dict:
    """Find or create a customer so purchase history stays separate per identifier."""
    identifier = identifier.strip()
    if not identifier:
        return {"found": False, "error": "Customer identifier is required"}
    profile = get_customer_profile(identifier)
    if profile.get("found"):
        return profile
    conn = get_connection()
    customer_id = "cust_" + uuid.uuid4().hex
    conn.execute(
        "INSERT INTO customers (id, name, phone, nickname, created_at) VALUES (?, ?, ?, ?, ?)",
        (customer_id, identifier, identifier, None, datetime.now().isoformat()),
    )
    conn.commit()
    customer = row_to_dict(conn.execute("SELECT * FROM customers WHERE id = ?", (customer_id,)).fetchone())
    conn.close()
    return {"found": True, "customer": customer, "created": True}


@mcp.tool()
def get_customer_suggestions(customer_id: str, limit: int = 3) -> dict:
    """Summarize purchase behavior and suggest previously purchased, in-stock products."""
    init_db()
    conn = get_connection()
    rows = conn.execute(
        """SELECT p.id AS product_id, p.name, p.category, p.price_paise, p.stock, p.unit,
                  COUNT(DISTINCT COALESCE(cp.bill_id, 'purchase-' || cp.id)) AS order_count,
                  SUM(cp.quantity) AS total_quantity, MAX(cp.purchased_at) AS last_purchased
           FROM customer_purchases cp JOIN products p ON p.id = cp.product_id
           WHERE cp.customer_id = ?
           GROUP BY p.id
           ORDER BY order_count DESC, last_purchased DESC, p.name ASC""",
        (customer_id,),
    ).fetchall()
    conn.close()
    behavior = [row_to_dict(row) for row in rows]
    suggestions = [item for item in behavior if item["stock"] > 0][:max(0, min(limit, 20))]
    return {"customer_id": customer_id, "behavior": behavior, "suggestions": suggestions}


@mcp.tool()
def get_purchase_history(
    customer_id: str,
    category: str | None = None,
    limit: int = 10,
) -> dict:
    """Fetch a customer's past purchases, optionally filtered by category (e.g. 'biscuits', 'dairy', 'noodles')."""
    init_db()
    conn = get_connection()
    if category:
        rows = conn.execute(
            """SELECT * FROM customer_purchases
            WHERE customer_id = ? AND LOWER(category) = LOWER(?)
            ORDER BY purchased_at DESC LIMIT ?""",
            (customer_id, category, limit),
        ).fetchall()
    else:
        rows = conn.execute(
            """SELECT * FROM customer_purchases
            WHERE customer_id = ?
            ORDER BY purchased_at DESC LIMIT ?""",
            (customer_id, limit),
        ).fetchall()
    conn.close()
    return {
        "customer_id": customer_id,
        "category": category,
        "purchases": [row_to_dict(r) for r in rows],
    }


@mcp.tool()
def recall_last_item(customer_id: str, hint: str) -> dict:
    """Resolve vague references like 'woh wala biscuit jo pichli baar liya tha' from customer memory."""
    init_db()
    h = hint.strip().lower()
    conn = get_connection()
    rows = conn.execute(
        """SELECT cp.*, p.price_paise AS current_price_paise, p.stock AS current_stock, p.unit AS unit
        FROM customer_purchases cp
        JOIN products p ON cp.product_id = p.id
        WHERE cp.customer_id = ?
        ORDER BY cp.purchased_at DESC""",
        (customer_id,),
    ).fetchall()
    conn.close()

    # Biscuit references resolve against the latest completed order containing
    # biscuits, rather than preferences or an arbitrary purchase row.
    if any(word in h for word in ("biscuit", "biskut", "cookies")):
        conn = get_connection()
        order = conn.execute(
            """SELECT cp.bill_id FROM customer_purchases cp
               JOIN bills b ON b.id = cp.bill_id AND b.customer_id = cp.customer_id
               WHERE cp.customer_id = ? AND LOWER(cp.category) = 'biscuits'
                 AND LOWER(b.status) IN ('paid', 'confirmed', 'completed')
               GROUP BY cp.bill_id ORDER BY MAX(b.created_at) DESC, cp.bill_id DESC LIMIT 1""",
            (customer_id,),
        ).fetchone()
        if not order:
            conn.close()
            return {"found": False, "customer_id": customer_id, "hint": hint}
        purchases = conn.execute(
            """SELECT cp.* FROM customer_purchases cp
               WHERE cp.customer_id = ? AND cp.bill_id = ? AND LOWER(cp.category) = 'biscuits'
               ORDER BY cp.purchased_at DESC, cp.id DESC""", (customer_id, order["bill_id"])
        ).fetchall()
        conn.close()
        distinct = {row["product_id"]: row_to_dict(row) for row in purchases}
        choices = list(distinct.values())
        if len(choices) > 1:
            return {"found": False, "ambiguous": True, "choices": choices}
        return {"found": True, "recalled_item": choices[0], "match_reason": "Latest completed order containing biscuits"}

    # Map common Hinglish category hints
    hint_category_map = {
        "biscuit": "biscuits",
        "biskut": "biscuits",
        "cookies": "biscuits",
        "doodh": "dairy",
        "milk": "dairy",
        "maggi": "noodles",
        "noodles": "noodles",
        "chai": "tea_coffee",
        "tea": "tea_coffee",
    }
    target_cat = None
    for k, v in hint_category_map.items():
        if k in h:
            target_cat = v
            break

    for row in rows:
        item = row_to_dict(row)
        if target_cat and item["category"].lower() == target_cat:
            return {"found": True, "recalled_item": item, "match_reason": f"Last {target_cat} purchase"}
        if h in item["product_name"].lower() or h in item["category"].lower():
            return {"found": True, "recalled_item": item, "match_reason": "Name/category match in history"}

    if rows and any(w in h for w in ("pichli baar", "last time", "usual", "same", "woh wala")):
        item = row_to_dict(rows[0])
        return {"found": True, "recalled_item": item, "match_reason": "Most recent purchase"}

    return {"found": False, "customer_id": customer_id, "hint": hint}


@mcp.tool()
def record_purchase(customer_id: str, bill_id: str, items: list[dict]) -> dict:
    """Save newly purchased items to customer memory for future recall."""
    init_db()
    conn = get_connection()
    now = datetime.now().isoformat()
    recorded = 0
    for item in items:
        pid = item.get("product_id")
        qty = int(item.get("quantity") or item.get("qty") or 1)
        row = conn.execute("SELECT name, category, price_paise FROM products WHERE id = ?", (pid,)).fetchone()
        if not row:
            continue
        unit_price_paise = int(item.get("unit_price_paise", row["price_paise"]))
        conn.execute(
            """INSERT INTO customer_purchases
            (customer_id, bill_id, product_id, product_name, category, quantity, unit_price_paise, purchased_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                customer_id,
                bill_id,
                pid,
                row["name"],
                row["category"],
                qty,
                unit_price_paise,
                now,
            ),
        )
        recorded += 1

    conn.commit()
    conn.close()
    return {"success": True, "customer_id": customer_id, "bill_id": bill_id, "items_recorded": recorded}


if __name__ == "__main__":
    mcp.run()
