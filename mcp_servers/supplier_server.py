"""MCP Server 4: Supplier Communication & Reorder Drafting for Kirana Store."""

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

mcp = MCPServer("kirana-supplier")


@mcp.tool()
def get_supplier_for_product(product_id: str) -> dict:
    """Get supplier contact details and delivery ETA for a product."""
    init_db()
    conn = get_connection()
    row = conn.execute(
        """SELECT s.*, p.name AS product_name, p.stock, p.low_stock_threshold
        FROM products p JOIN suppliers s ON p.supplier_id = s.id
        WHERE p.id = ?""",
        (product_id,),
    ).fetchone()
    conn.close()
    if not row:
        return {"found": False, "error": f"No supplier found for product '{product_id}'"}
    return {"found": True, "supplier": row_to_dict(row)}


@mcp.tool()
def draft_reorder_message(
    product_ids: list[str],
    quantities: dict[str, int] | None = None,
) -> dict:
    """Draft WhatsApp/SMS reorder messages grouped by supplier for low-stock or out-of-stock products."""
    init_db()
    conn = get_connection()
    quantities = quantities or {}

    by_supplier: dict[str, dict] = {}
    for pid in product_ids:
        row = conn.execute(
            """SELECT p.*, s.id AS sup_id, s.name AS sup_name, s.contact_person, s.phone, s.delivery_eta
            FROM products p JOIN suppliers s ON p.supplier_id = s.id
            WHERE p.id = ?""",
            (pid,),
        ).fetchone()
        if not row:
            continue
        r = row_to_dict(row)
        sup_id = r["sup_id"]
        if sup_id not in by_supplier:
            by_supplier[sup_id] = {
                "supplier_id": sup_id,
                "supplier_name": r["sup_name"],
                "contact_person": r["contact_person"],
                "phone": r["phone"],
                "delivery_eta": r["delivery_eta"],
                "items": [],
            }

        reorder_qty = int(
            quantities.get(pid)
            or max(12, r["low_stock_threshold"] * 3 - r["stock"])
        )
        by_supplier[sup_id]["items"].append(
            {
                "product_id": pid,
                "name": r["name"],
                "unit": r["unit"],
                "current_stock": r["stock"],
                "reorder_qty": reorder_qty,
            }
        )

    drafts = []
    existing_count = conn.execute("SELECT COUNT(*) FROM supplier_drafts").fetchone()[0]
    now = datetime.now().isoformat()

    for idx, sup in enumerate(by_supplier.values(), start=1):
        first_name = sup["contact_person"].split()[0]
        item_lines = "\n".join(
            f"- {it['name']}: {it['reorder_qty']} {it['unit']}s (stock left: {it['current_stock']})"
            for it in sup["items"]
        )
        msg = (
            f"Namaste {first_name} ji,\n"
            f"Sharma Kirana Store se order bhej raha hoon:\n"
            f"{item_lines}\n"
            f"Please aaj {sup['delivery_eta']} tak bhej dijiye. Dhanyavaad!"
        )
        draft_id = f"DRAFT-{101 + existing_count + idx}"
        conn.execute(
            """INSERT INTO supplier_drafts
            (id, supplier_id, supplier_name, supplier_phone, items_json, message_text, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                draft_id,
                sup["supplier_id"],
                sup["supplier_name"],
                sup["phone"],
                json.dumps(sup["items"]),
                msg,
                "draft",
                now,
            ),
        )
        drafts.append(
            {
                "draft_id": draft_id,
                "supplier_name": sup["supplier_name"],
                "contact_person": sup["contact_person"],
                "phone": sup["phone"],
                "delivery_eta": sup["delivery_eta"],
                "items": sup["items"],
                "message_text": msg,
                "status": "draft",
            }
        )

    conn.commit()
    conn.close()
    return {"drafts_created": len(drafts), "drafts": drafts}


@mcp.tool()
def list_reorder_drafts(status: str | None = None) -> dict:
    """List supplier reorder message drafts."""
    init_db()
    conn = get_connection()
    if status:
        rows = conn.execute(
            "SELECT * FROM supplier_drafts WHERE status = ? ORDER BY created_at DESC",
            (status,),
        ).fetchall()
    else:
        rows = conn.execute("SELECT * FROM supplier_drafts ORDER BY created_at DESC").fetchall()
    conn.close()
    return {"drafts": [row_to_dict(r) for r in rows]}


@mcp.tool()
def mark_draft_sent(draft_id: str) -> dict:
    """Mark a supplier reorder draft as sent."""
    init_db()
    conn = get_connection()
    cur = conn.execute("UPDATE supplier_drafts SET status = 'sent' WHERE id = ?", (draft_id,))
    conn.commit()
    updated = cur.rowcount > 0
    conn.close()
    return {"success": updated, "draft_id": draft_id, "status": "sent" if updated else "not_found"}


if __name__ == "__main__":
    mcp.run()
