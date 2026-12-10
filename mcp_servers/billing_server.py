"""MCP Server 2: Billing & Atomic Checkout Transaction for Kirana Store."""

from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from mcp.server.mcpserver import MCPServer
from db.store_db import format_paise, get_connection, init_db, record_owner_notification, row_to_dict

mcp = MCPServer("kirana-billing")


def _aggregate_items(raw_items: list[dict]) -> tuple[list[dict] | None, str | None]:
    """Aggregate duplicate product_ids and reject invalid quantities."""
    if not raw_items:
        return None, "Cart is empty"

    aggregated: dict[str, int] = {}
    order_keys: list[str] = []
    for entry in raw_items:
        pid = entry.get("product_id")
        if not pid or not isinstance(pid, str):
            return None, "Each item must specify a valid product_id"
        raw_qty = entry.get("quantity", entry.get("qty"))
        if isinstance(raw_qty, bool) or not isinstance(raw_qty, int) or raw_qty <= 0:
            return None, f"Invalid quantity for {pid}: {raw_qty}. Must be a positive integer."
        if pid not in aggregated:
            aggregated[pid] = 0
            order_keys.append(pid)
        aggregated[pid] += raw_qty

    return [{"product_id": pid, "qty": aggregated[pid]} for pid in order_keys], None


def _build_receipt(
    bill_id: str,
    cust_name: str,
    lines: list[dict],
    subtotal_paise: int,
    discount_paise: int,
    total_paise: int,
    payment_mode: str,
) -> str:
    receipt_lines = [f"🧾 *Sharma Kirana Store — {bill_id}*", f"Customer: {cust_name}", ""]
    for idx, line in enumerate(lines, start=1):
        receipt_lines.append(
            f"{idx}. {line['name']} × {line['qty']} = {format_paise(line['line_total_paise'])}"
        )
    receipt_lines.append("")
    if discount_paise > 0:
        receipt_lines.append(
            f"Subtotal: {format_paise(subtotal_paise)} | Discount: -{format_paise(discount_paise)}"
        )
    receipt_lines.append(f"*Total: {format_paise(total_paise)}* ({payment_mode})")
    return "\n".join(receipt_lines)


def _compute_lines(items: list[dict], conn) -> tuple[list[dict], int]:
    lines = []
    total = 0
    for item in items:
        row = conn.execute("SELECT * FROM products WHERE id = ?", (item["product_id"],)).fetchone()
        unit_paise = int(row["price_paise"])
        qty = int(item["qty"])
        line_paise = unit_paise * qty
        total += line_paise
        lines.append({"product_id": row["id"], "name": row["name"], "category": row["category"],
                      "unit": row["unit"], "qty": qty, "unit_price_paise": unit_paise,
                      "line_total_paise": line_paise, "unit_price": unit_paise / 100,
                      "line_total": line_paise / 100})
    return lines, total


@mcp.tool()
def calculate_bill(items: list[dict], discount_paise: int = 0) -> dict:
    """Calculate itemized quote from catalog prices in integer paise (aggregates duplicates, validates qty)."""
    init_db()
    agg, err = _aggregate_items(items)
    if err:
        return {"valid": False, "error": err}

    if discount_paise < 0:
        return {"valid": False, "error": "Discount cannot be negative"}

    conn = get_connection()
    lines = []
    subtotal_paise = 0

    for entry in agg:
        pid = entry["product_id"]
        qty = entry["qty"]
        row = conn.execute(
            "SELECT id, name, unit, price_paise, stock FROM products WHERE id = ?",
            (pid,),
        ).fetchone()
        if not row:
            conn.close()
            return {"valid": False, "error": f"Product '{pid}' not found in catalog"}
        if row["stock"] < qty:
            conn.close()
            return {
                "valid": False,
                "error_code": "insufficient_stock",
                "error": f"Insufficient stock for {row['name']}: requested {qty}, available {row['stock']}",
                "product_id": pid,
                "available_stock": row["stock"],
            }

        unit_paise = int(row["price_paise"])
        line_paise = unit_paise * qty
        subtotal_paise += line_paise
        lines.append(
            {
                "product_id": pid,
                "name": row["name"],
                "qty": qty,
                "unit": row["unit"],
                "unit_price_paise": unit_paise,
                "line_total_paise": line_paise,
                "unit_price": round(unit_paise / 100.0, 2),
                "line_total": round(line_paise / 100.0, 2),
            }
        )

    conn.close()
    total_paise = max(0, subtotal_paise - int(discount_paise))
    return {
        "valid": True,
        "items": lines,
        "subtotal_paise": subtotal_paise,
        "discount_paise": int(discount_paise),
        "total_paise": total_paise,
        "subtotal": round(subtotal_paise / 100.0, 2),
        "discount": round(int(discount_paise) / 100.0, 2),
        "total": round(total_paise / 100.0, 2),
        "total_formatted": format_paise(total_paise),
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
            return {**json.loads(existing["receipt_json"]), "idempotent_replay": True}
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
            elif int(row["price_paise"]) != int(round(float(item["unit_price"]) * 100)):
                current_price = row["price_paise"] / 100.0
                changes.append({"product_id": pid, "name": row["name"], "reason": "price", "old_price": item["unit_price"], "price": current_price})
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
        bill_cols = {r["name"] for r in conn.execute("PRAGMA table_info(bills)").fetchall()}
        if "subtotal" in bill_cols:
            conn.execute("""INSERT INTO bills
                (id, checkout_id, customer_id, items_json, subtotal, discount, total,
                 subtotal_paise, discount_paise, total_paise, payment_mode, status, receipt_text, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (bill_id, quote_id, customer_id, json.dumps(lines), total / 100, 0, total / 100,
                 total, 0, total, "UPI/Cash", "confirmed", "", now))
        else:
            conn.execute("""INSERT INTO bills
                (id, checkout_id, customer_id, items_json, subtotal_paise, discount_paise, total_paise,
                 payment_mode, status, receipt_text, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (bill_id, quote_id, customer_id, json.dumps(lines), total, 0, total,
                 "UPI/Cash", "confirmed", "", now))
        low_ids = []
        for line in lines:
            conn.execute("UPDATE products SET stock = stock - ? WHERE id = ?", (line["qty"], line["product_id"]))
            product = conn.execute("SELECT * FROM products WHERE id = ?", (line["product_id"],)).fetchone()
            if product["stock"] <= product["low_stock_threshold"]:
                low_ids.append(line["product_id"])
            purchase_cols = {r["name"] for r in conn.execute("PRAGMA table_info(customer_purchases)").fetchall()}
            if "unit_price" in purchase_cols:
                conn.execute("""INSERT INTO customer_purchases
                    (customer_id, bill_id, product_id, product_name, category, quantity, unit_price, unit_price_paise, purchased_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (customer_id, bill_id, line["product_id"], product["name"], product["category"], line["qty"], line["unit_price"], line["unit_price_paise"], now))
            else:
                conn.execute("""INSERT INTO customer_purchases
                    (customer_id, bill_id, product_id, product_name, category, quantity, unit_price_paise, purchased_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (customer_id, bill_id, line["product_id"], product["name"], product["category"], line["qty"], line["unit_price_paise"], now))
        receipt_lines = [f"🧾 *Sharma Kirana Store — {bill_id}*", f"Customer: {customer['name']}", ""]
        receipt_lines += [f"{i}. {line['name']} × {line['qty']} = ₹{line['line_total']:.0f}" for i, line in enumerate(lines, 1)]
        receipt_lines += ["", f"*Total: {format_paise(total)}* (UPI/Cash)"]
        result = {"success": True, "quote_id": quote_id, "bill_id": bill_id, "customer_id": customer_id,
                  "customer_name": customer["name"], "items": lines, "subtotal": total / 100, "discount": 0,
                  "total": total / 100, "subtotal_paise": total, "discount_paise": 0,
                  "total_paise": total, "payment_mode": "UPI/Cash", "created_at": now,
                  "receipt_text": "\n".join(receipt_lines), "low_stock_ids": low_ids}
        notification = record_owner_notification(
            conn, bill_id=bill_id, kind="new_order", title=f"New order · {bill_id}",
            message=f"{customer['name']} placed an order for {format_paise(total)}",
            amount=total / 100, customer_name=customer["name"], payment_status="Payment pending",
        )
        conn.execute("INSERT INTO checkout_receipts VALUES (?, ?, ?)", (quote_id, customer_id, json.dumps(result)))
        conn.commit()
        return {**result, "notification": notification}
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
def list_recent_bills(limit: int = 10, customer_id: str | None = None) -> dict:
    """List recent bills, optionally restricted to one customer ID."""
    init_db()
    conn = get_connection()
    filters = "WHERE b.customer_id = ?" if customer_id is not None else ""
    bounded_limit = max(1, min(limit, 100))
    params = (customer_id, bounded_limit) if customer_id is not None else (bounded_limit,)
    rows = conn.execute(
        f"""SELECT b.*, c.name AS customer_name, c.phone AS customer_phone
        FROM bills b LEFT JOIN customers c ON b.customer_id = c.id
        {filters} ORDER BY b.created_at DESC, b.id DESC LIMIT ?""",
        params,
    ).fetchall()
    conn.close()
    return {"bills": [row_to_dict(r) for r in rows]}


@mcp.tool()
def set_bill_payment(
    bill_id: str,
    payment_mode: str,
    status: str = "paid",
    add_to_udhaar: bool = False,
    allow_udhaar_payment: bool = True,
    delivery_fee_paise: int = 0,
) -> dict:
    """Record a manual payment or move an unpaid invoice to the customer's Udhaar."""
    if status not in ("paid", "udhaar", "takeaway_packing") or add_to_udhaar != (status == "udhaar"):
        return {"success": False, "error": "Invalid payment status"}
    if isinstance(delivery_fee_paise, bool) or not isinstance(delivery_fee_paise, int) or delivery_fee_paise < 0:
        return {"success": False, "error": "Invalid delivery fee"}
    init_db()
    conn = get_connection()
    conn.execute("BEGIN IMMEDIATE")
    try:
        bill = conn.execute("SELECT * FROM bills WHERE id = ?", (bill_id,)).fetchone()
        if not bill:
            conn.execute("ROLLBACK")
            conn.close()
            return {"success": False, "error": f"Bill '{bill_id}' not found"}

        b = row_to_dict(bill)
        cust_id = b["customer_id"]
        raw_items = list(b.get("items_json") or [])
        base_items = [item for item in raw_items if item.get("product_id") != "delivery_fee"]
        existing_fee_paise = sum(
            int(item.get("line_total_paise") or round(float(item.get("line_total") or 0) * 100))
            for item in raw_items
            if item.get("product_id") == "delivery_fee"
        )
        old_total_paise = int(b.get("total_paise") or round(float(b.get("total", 0)) * 100))
        subtotal_paise = int(
            b.get("subtotal_paise")
            or sum(
                int(item.get("line_total_paise") or round(float(item.get("line_total") or 0) * 100))
                for item in base_items
            )
        )
        discount_paise = int(b.get("discount_paise") or 0)

        # Idempotent if already settled with same status and delivery fee
        if (
            b.get("status") == status
            and existing_fee_paise == delivery_fee_paise
            and (status in ("paid", "udhaar") or b["payment_mode"] == payment_mode)
        ):
            cust = conn.execute("SELECT name, udhaar_balance_paise FROM customers WHERE id = ?", (cust_id,)).fetchone()
            udhaar_paise = int(cust["udhaar_balance_paise"]) if cust else 0
            conn.execute("ROLLBACK")
            conn.close()
            return {
                "success": True,
                "bill_id": bill_id,
                "status": status,
                "payment_mode": b["payment_mode"],
                "total_paise": old_total_paise,
                "total": round(old_total_paise / 100.0, 2),
                "delivery_fee_paise": existing_fee_paise,
                "delivery_fee": round(existing_fee_paise / 100.0, 2),
                "udhaar_balance_paise": udhaar_paise,
                "udhaar_balance": round(udhaar_paise / 100.0, 2),
                "already_settled": True,
            }

        if b.get("status") == "paid" or (status == "takeaway_packing" and b.get("status") == "udhaar"):
            conn.execute("ROLLBACK")
            conn.close()
            return {"success": False, "error": "This bill already has a recorded payment status"}
        if b.get("status") == "udhaar" and not allow_udhaar_payment:
            conn.execute("ROLLBACK")
            conn.close()
            return {"success": False, "error": "Pay this bill from the Udhaar balance."}
        if b.get("status") == "udhaar":
            conn.execute(
                """UPDATE customers SET udhaar_balance_paise = MAX(0, udhaar_balance_paise - ?)
                   WHERE id = ?""", (old_total_paise, cust_id)
            )

        items = list(base_items)
        if delivery_fee_paise > 0:
            items.append(
                {
                    "product_id": "delivery_fee",
                    "name": "Home Delivery Charge",
                    "qty": 1,
                    "unit": "order",
                    "unit_price_paise": delivery_fee_paise,
                    "line_total_paise": delivery_fee_paise,
                    "unit_price": round(delivery_fee_paise / 100.0, 2),
                    "line_total": round(delivery_fee_paise / 100.0, 2),
                }
            )
        total_paise = max(0, subtotal_paise - discount_paise + delivery_fee_paise)

        cust = conn.execute("SELECT name, udhaar_balance_paise FROM customers WHERE id = ?", (cust_id,)).fetchone()
        receipt_text = _build_receipt(
            bill_id,
            cust["name"] if cust else cust_id,
            items,
            subtotal_paise,
            discount_paise,
            total_paise,
            payment_mode,
        )
        bill_cols = {r["name"] for r in conn.execute("PRAGMA table_info(bills)").fetchall()}
        if "total" in bill_cols:
            conn.execute(
                "UPDATE bills SET items_json = ?, total = ?, total_paise = ?, payment_mode = ?, status = ?, receipt_text = ? WHERE id = ?",
                (json.dumps(items), total_paise / 100.0, total_paise, payment_mode, status, receipt_text, bill_id),
            )
        else:
            conn.execute(
                "UPDATE bills SET items_json = ?, total_paise = ?, payment_mode = ?, status = ?, receipt_text = ? WHERE id = ?",
                (json.dumps(items), total_paise, payment_mode, status, receipt_text, bill_id),
            )

        if add_to_udhaar:
            conn.execute(
                "UPDATE customers SET udhaar_balance_paise = COALESCE(udhaar_balance_paise, 0) + ? WHERE id = ?",
                (total_paise, cust_id),
            )

        cust = conn.execute("SELECT name, udhaar_balance_paise FROM customers WHERE id = ?", (cust_id,)).fetchone()
        udhaar_paise = int(cust["udhaar_balance_paise"]) if cust else 0
        if status == "takeaway_packing":
            kind, payment_label = "takeaway_order", "Pickup · Payment pending"
        elif status == "udhaar":
            kind, payment_label = "udhaar_added", "Udhaar · Pay later"
        else:
            kind = "delivery_order" if payment_mode.startswith("Home Delivery") else "payment_received"
            payment_label = "Paid · Manually recorded"
        notification = record_owner_notification(
            conn, bill_id=bill_id, kind=kind,
            title=f"{payment_label} · {bill_id}", message=f"{format_paise(total_paise)} · {cust['name']}",
            amount=total_paise / 100, customer_name=cust["name"], payment_status=payment_label,
        )
        conn.execute("COMMIT")
        conn.close()
        return {
            "success": True,
            "bill_id": bill_id,
            "customer_id": cust_id,
            "notification": notification,
            "items": items,
            "delivery_fee_paise": delivery_fee_paise,
            "delivery_fee": round(delivery_fee_paise / 100.0, 2),
            "total_paise": total_paise,
            "total": round(total_paise / 100.0, 2),
            "payment_mode": payment_mode,
            "status": status,
            "udhaar_balance_paise": udhaar_paise,
            "udhaar_balance": round(udhaar_paise / 100.0, 2),
        }
    except Exception as exc:
        conn.execute("ROLLBACK")
        conn.close()
        return {"success": False, "error": str(exc)}


if __name__ == "__main__":
    mcp.run()
