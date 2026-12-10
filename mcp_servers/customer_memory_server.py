"""MCP Server 3: Customer Memory & Purchase History for Kirana Store."""

from __future__ import annotations

import json
import sys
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
    conn = get_connection()
    rows = conn.execute("SELECT * FROM customers").fetchall()
    conn.close()

    for row in rows:
        c = row_to_dict(row)
        if (
            c["id"].lower() == q
            or c["phone"].lower() == q
            or q in c["name"].lower()
            or (c.get("nickname") and q in c["nickname"].lower())
        ):
            return {"found": True, "customer": c}

    return {"found": False, "identifier": identifier}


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
        """SELECT cp.*, p.price AS current_price, p.stock AS current_stock, p.unit AS unit
        FROM customer_purchases cp
        JOIN products p ON cp.product_id = p.id
        WHERE cp.customer_id = ?
        ORDER BY cp.purchased_at DESC""",
        (customer_id,),
    ).fetchall()
    conn.close()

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
        row = conn.execute("SELECT name, category, price FROM products WHERE id = ?", (pid,)).fetchone()
        if not row:
            continue
        conn.execute(
            """INSERT INTO customer_purchases
            (customer_id, bill_id, product_id, product_name, category, quantity, unit_price, purchased_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                customer_id,
                bill_id,
                pid,
                row["name"],
                row["category"],
                qty,
                float(item.get("unit_price", row["price"])),
                now,
            ),
        )
        recorded += 1

    conn.commit()
    conn.close()
    return {"success": True, "customer_id": customer_id, "bill_id": bill_id, "items_recorded": recorded}


if __name__ == "__main__":
    mcp.run()
