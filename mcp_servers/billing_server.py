"""MCP Server 2: Billing & Receipts for Kirana Store."""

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

mcp = MCPServer("kirana-billing")


def _compute_lines(items: list[dict], conn) -> tuple[list[dict], float]:
    lines = []
    subtotal = 0.0
    for item in items:
        pid = item.get("product_id")
        qty = int(item.get("quantity") or item.get("qty") or 1)
        row = conn.execute("SELECT id, name, price, unit FROM products WHERE id = ?", (pid,)).fetchone()
        if row:
            unit_price = float(item.get("unit_price", row["price"]))
            name = item.get("name", row["name"])
            unit = row["unit"]
        else:
            unit_price = float(item.get("unit_price", 0.0))
            name = item.get("name", pid or "Item")
            unit = item.get("unit", "unit")

        line_total = round(unit_price * qty, 2)
        subtotal += line_total
        lines.append(
            {
                "product_id": pid,
                "name": name,
                "qty": qty,
                "unit": unit,
                "unit_price": unit_price,
                "line_total": line_total,
            }
        )
    return lines, round(subtotal, 2)


@mcp.tool()
def calculate_bill(items: list[dict], discount: float = 0.0) -> dict:
    """Calculate itemized bill totals without persisting a bill. Each item needs product_id and quantity."""
    init_db()
    conn = get_connection()
    lines, subtotal = _compute_lines(items, conn)
    conn.close()
    total = round(max(0.0, subtotal - discount), 2)
    return {
        "items": lines,
        "subtotal": subtotal,
        "discount": discount,
        "total": total,
    }


@mcp.tool()
def generate_bill(
    customer_id: str,
    items: list[dict],
    payment_mode: str = "UPI/Cash",
    discount: float = 0.0,
) -> dict:
    """Generate and save an itemized kirana bill, returning structured totals and a WhatsApp-ready receipt."""
    init_db()
    conn = get_connection()
    lines, subtotal = _compute_lines(items, conn)
    total = round(max(0.0, subtotal - discount), 2)

    count = conn.execute("SELECT COUNT(*) FROM bills").fetchone()[0]
    bill_id = f"BILL-{1001 + count}"
    created_at = datetime.now().isoformat()

    cust = conn.execute("SELECT name, phone FROM customers WHERE id = ?", (customer_id,)).fetchone()
    cust_name = cust["name"] if cust else customer_id

    conn.execute(
        """INSERT INTO bills (id, customer_id, items_json, subtotal, discount, total, payment_mode, status, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            bill_id,
            customer_id,
            json.dumps(lines),
            subtotal,
            discount,
            total,
            payment_mode,
            "confirmed",
            created_at,
        ),
    )
    conn.commit()
    conn.close()

    receipt_lines = [f"🧾 *Sharma Kirana Store — {bill_id}*", f"Customer: {cust_name}", ""]
    for idx, line in enumerate(lines, start=1):
        receipt_lines.append(
            f"{idx}. {line['name']} × {line['qty']} = ₹{line['line_total']:.0f}"
        )
    receipt_lines.append("")
    if discount > 0:
        receipt_lines.append(f"Subtotal: ₹{subtotal:.0f} | Discount: -₹{discount:.0f}")
    receipt_lines.append(f"*Total: ₹{total:.0f}* ({payment_mode})")

    return {
        "bill_id": bill_id,
        "customer_id": customer_id,
        "customer_name": cust_name,
        "items": lines,
        "subtotal": subtotal,
        "discount": discount,
        "total": total,
        "payment_mode": payment_mode,
        "created_at": created_at,
        "receipt_text": "\n".join(receipt_lines),
    }


@mcp.tool()
def checkout_quote(quote_id: str, customer_id: str, items: list[dict]) -> dict:
    """Atomically validate, bill, deduct stock and record a quoted order once."""
    init_db()
    conn = get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute("SELECT customer_id, receipt_json FROM checkout_receipts WHERE quote_id = ?", (quote_id,)).fetchone()
        if existing:
            if existing["customer_id"] != customer_id:
                return {"success": False, "error": "Quote belongs to another customer"}
            return json.loads(existing["receipt_json"])
        if not items or not quote_id:
            return {"success": False, "error": "Empty quote"}
        grouped = {}
        for item in items:
            pid, qty = item.get("product_id"), int(item.get("qty", 0))
            if not pid or qty <= 0:
                return {"success": False, "error": "Invalid quote item"}
            if pid in grouped and grouped[pid]["unit_price"] != item["unit_price"]:
                return {"success": False, "error": "Conflicting quoted prices"}
            if pid not in grouped:
                grouped[pid] = dict(item, qty=qty)
            else:
                grouped[pid]["qty"] += qty
        changes = []
        for pid, item in grouped.items():
            row = conn.execute("SELECT * FROM products WHERE id = ?", (pid,)).fetchone()
            if not row:
                changes.append({"product_id": pid, "reason": "product unavailable"})
            elif row["stock"] < item["qty"]:
                changes.append({"product_id": pid, "name": row["name"], "reason": "stock", "stock": row["stock"], "requested": item["qty"]})
            elif float(row["price"]) != float(item["unit_price"]):
                changes.append({"product_id": pid, "name": row["name"], "reason": "price", "old_price": item["unit_price"], "price": row["price"]})
        if changes:
            return {"success": False, "changes": changes}
        lines, total = _compute_lines(list(grouped.values()), conn)
        count = conn.execute("SELECT COUNT(*) FROM bills").fetchone()[0]
        while conn.execute("SELECT 1 FROM bills WHERE id = ?", (f"BILL-{1001 + count}",)).fetchone():
            count += 1
        bill_id = f"BILL-{1001 + count}"
        now = datetime.now().isoformat()
        customer = conn.execute("SELECT name FROM customers WHERE id = ?", (customer_id,)).fetchone()
        if not customer:
            return {"success": False, "error": "Customer not found"}
        conn.execute("INSERT INTO bills VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                     (bill_id, customer_id, json.dumps(lines), total, 0, total, "UPI/Cash", "confirmed", now))
        low_ids = []
        for line in lines:
            conn.execute("UPDATE products SET stock = stock - ? WHERE id = ?", (line["qty"], line["product_id"]))
            product = conn.execute("SELECT * FROM products WHERE id = ?", (line["product_id"],)).fetchone()
            if product["stock"] <= product["low_stock_threshold"]:
                low_ids.append(line["product_id"])
            conn.execute("""INSERT INTO customer_purchases
                (customer_id, bill_id, product_id, product_name, category, quantity, unit_price, purchased_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)""", (customer_id, bill_id, line["product_id"], product["name"], product["category"], line["qty"], line["unit_price"], now))
        receipt_lines = [f"🧾 *Sharma Kirana Store — {bill_id}*", f"Customer: {customer['name']}", ""]
        receipt_lines += [f"{i}. {line['name']} × {line['qty']} = ₹{line['line_total']:.0f}" for i, line in enumerate(lines, 1)]
        receipt_lines += ["", f"*Total: ₹{total:.0f}* (UPI/Cash)"]
        result = {"success": True, "quote_id": quote_id, "bill_id": bill_id, "customer_id": customer_id,
                  "customer_name": customer["name"], "items": lines, "subtotal": total, "discount": 0,
                  "total": total, "payment_mode": "UPI/Cash", "created_at": now,
                  "receipt_text": "\n".join(receipt_lines), "low_stock_ids": low_ids}
        conn.execute("INSERT INTO checkout_receipts VALUES (?, ?, ?)", (quote_id, customer_id, json.dumps(result)))
        conn.commit()
        return result
    finally:
        conn.close()


@mcp.tool()
def get_bill(bill_id: str) -> dict:
    """Fetch a bill by its bill_id."""
    init_db()
    conn = get_connection()
    row = conn.execute("SELECT * FROM bills WHERE id = ?", (bill_id,)).fetchone()
    conn.close()
    if not row:
        return {"found": False, "error": f"Bill '{bill_id}' not found"}
    return {"found": True, "bill": row_to_dict(row)}


@mcp.tool()
def list_recent_bills(limit: int = 10) -> dict:
    """List the most recent bills."""
    init_db()
    conn = get_connection()
    rows = conn.execute(
        """SELECT b.*, c.name AS customer_name
        FROM bills b LEFT JOIN customers c ON b.customer_id = c.id
        ORDER BY b.created_at DESC LIMIT ?""",
        (limit,),
    ).fetchall()
    conn.close()
    return {"bills": [row_to_dict(r) for r in rows]}


if __name__ == "__main__":
    mcp.run()
