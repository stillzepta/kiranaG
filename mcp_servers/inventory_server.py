"""MCP Server 1: Inventory Management for Kirana Store."""

from __future__ import annotations

import json
import re
import sys
import uuid
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from mcp.server.mcpserver import MCPServer
from db.store_db import get_connection, init_db, row_to_dict

mcp = MCPServer("kirana-inventory")


@mcp.tool()
def search_product(query: str) -> dict:
    """Search products by English or Hinglish name, brand, category, or alias (e.g. 'doodh', 'maggi', 'biscuit')."""
    init_db()
    q = query.strip().lower()
    conn = get_connection()
    rows = conn.execute("SELECT * FROM products").fetchall()
    conn.close()

    matches = []
    for row in rows:
        p = row_to_dict(row)
        aliases = [a.lower() for a in (p.get("aliases") or [])]
        name_l = p["name"].lower()
        name_base = re.sub(r"\s*\([^)]*\)\s*", " ", name_l).strip()
        q_base = re.sub(r"\s*\([^)]*\)\s*", " ", q).strip()
        brand_l = p["brand"].lower()
        cat_l = p["category"].lower()

        score = 0
        if q == name_l or q in aliases or (q_base and q_base == name_base):
            score = 100
        else:
            matched_aliases = [
                a for a in aliases
                if (len(q) >= 3 and q in a) or re.search(rf"\b{re.escape(a)}\b", q)
            ]
            if matched_aliases:
                best_alias = max(matched_aliases, key=lambda a: (len(a.split()), len(a)))
                score = 85 if len(best_alias.split()) >= 2 else 80
            elif (len(q) >= 3 and (q in name_l or q in brand_l or q in cat_l)) or re.search(rf"\b{re.escape(brand_l)}\b", q):
                score = 60
            else:
                q_tokens = set(re.findall(r"[a-z0-9]+", q))
                text_tokens = set(re.findall(r"[a-z0-9]+", name_l + " " + " ".join(aliases) + " " + cat_l))
                overlap = q_tokens & text_tokens
                if overlap and (len(q_tokens) == 1 or len(overlap) == len(q_tokens)):
                    score = 40 + len(overlap) * 10

        if score > 0:
            p["match_score"] = score
            p["in_stock"] = p["stock"] > 0
            p["is_low_stock"] = p["stock"] <= p["low_stock_threshold"]
            matches.append(p)

    matches.sort(key=lambda x: (x["match_score"], x["stock"] > 0), reverse=True)
    top_score = matches[0]["match_score"] if matches else 0
    tied_top = [m for m in matches if m["match_score"] == top_score and top_score < 100]
    ambiguous = len(tied_top) > 1

    return {
        "query": query,
        "count": len(matches),
        "ambiguous": ambiguous,
        "matches": matches[:5],
    }


@mcp.tool()
def check_availability(product_id: str, quantity: int = 1) -> dict:
    """Check if a product is available in the requested quantity."""
    init_db()
    if not isinstance(quantity, int) or quantity <= 0:
        return {"found": False, "valid": False, "error": "Quantity must be a positive integer"}

    conn = get_connection()
    row = conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
    conn.close()
    if not row:
        return {"found": False, "valid": True, "error": f"Product '{product_id}' not found"}

    p = row_to_dict(row)
    stock = p["stock"]
    available = stock >= quantity
    return {
        "found": True,
        "valid": True,
        "product_id": p["id"],
        "name": p["name"],
        "unit": p["unit"],
        "price_paise": p["price_paise"],
        "price": p["price"],
        "requested_qty": quantity,
        "current_stock": stock,
        "available": available,
        "out_of_stock": stock == 0,
        "partial_available": 0 < stock < quantity,
        "is_low_stock": stock <= p["low_stock_threshold"],
        "low_stock_threshold": p["low_stock_threshold"],
    }


@mcp.tool()
def update_inventory(product_id: str, delta: int) -> dict:
    """Update product stock by delta (negative for sales, positive for restocking)."""
    init_db()
    conn = get_connection()
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
        if not row:
            conn.execute("ROLLBACK")
            conn.close()
            return {"success": False, "error": f"Product '{product_id}' not found"}

        p = row_to_dict(row)
        old_stock = p["stock"]
        new_stock = old_stock + delta
        if new_stock < 0:
            conn.execute("ROLLBACK")
            conn.close()
            return {
                "success": False,
                "error": f"Insufficient stock for {p['name']}. Available: {old_stock}, requested deduction: {abs(delta)}",
                "current_stock": old_stock,
            }

        conn.execute("UPDATE products SET stock = ? WHERE id = ?", (new_stock, product_id))
        conn.execute("COMMIT")
        conn.close()

        is_low = new_stock <= p["low_stock_threshold"]
        return {
            "success": True,
            "product_id": product_id,
            "name": p["name"],
            "old_stock": old_stock,
            "new_stock": new_stock,
            "low_stock_threshold": p["low_stock_threshold"],
            "is_low_stock": is_low,
            "out_of_stock": new_stock == 0,
        }
    except Exception as exc:
        conn.execute("ROLLBACK")
        conn.close()
        return {"success": False, "error": str(exc)}


@mcp.tool()
def get_low_stock_products() -> dict:
    """Return all products at or below their low-stock threshold (including out-of-stock)."""
    init_db()
    conn = get_connection()
    rows = conn.execute(
        "SELECT * FROM products WHERE stock <= low_stock_threshold ORDER BY stock ASC"
    ).fetchall()
    conn.close()
    items = [row_to_dict(r) for r in rows]
    return {"count": len(items), "low_stock_products": items}


@mcp.tool()
def suggest_alternatives(product_id: str, quantity: int = 1) -> dict:
    """Suggest in-stock substitute products when a requested item is unavailable."""
    init_db()
    req_qty = max(1, int(quantity))
    conn = get_connection()
    row = conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
    if not row:
        conn.close()
        return {"found": False, "alternatives": []}

    target = row_to_dict(row)
    sub_ids = target.get("substitute_ids") or []
    alternatives = []

    # Keep the catalog's preferred substitute order, then consider other items
    # in the same category that can fulfil the entire requested quantity.
    for sub_id in sub_ids:
        candidate = conn.execute(
            "SELECT * FROM products WHERE id = ? AND category = ? AND stock >= ?",
            (sub_id, target["category"], quantity),
        ).fetchone()
        if candidate:
            alternatives.append(row_to_dict(candidate))
    cat_rows = conn.execute(
        "SELECT * FROM products WHERE category = ? AND id != ? AND stock >= ? ORDER BY ABS(price_paise - ?) ASC, id",
        (target["category"], product_id, quantity, target["price_paise"]),
    ).fetchall()
    preferred_ids = {item["id"] for item in alternatives}
    alternatives.extend(row_to_dict(row) for row in cat_rows if row["id"] not in preferred_ids)

    conn.close()
    return {
        "found": True,
        "min_quantity": req_qty,
        "unavailable_product": {
            "id": target["id"],
            "name": target["name"],
            "price_paise": target["price_paise"],
            "price": target["price"],
        },
        "alternatives": [
            {
                "id": a["id"],
                "name": a["name"],
                "brand": a["brand"],
                "price_paise": a["price_paise"],
                "price": a["price"],
                "unit": a["unit"],
                "stock": a["stock"],
            }
            for a in alternatives
        ],
    }


@mcp.tool()
def list_inventory() -> dict:
    """List all products currently in the store inventory."""
    init_db()
    conn = get_connection()
    rows = conn.execute("SELECT * FROM products ORDER BY category, name").fetchall()
    conn.close()
    return {"products": [row_to_dict(r) for r in rows]}


@mcp.tool()
def add_product(
    name: str,
    brand: str = "Local",
    category: str = "staples",
    unit: str = "packet",
    price_rupees: float = 0.0,
    stock: int = 0,
    low_stock_threshold: int = 5,
    aliases: list[str] | None = None,
    supplier_id: str | None = None,
) -> dict:
    """List a new product in the store inventory."""
    init_db()
    clean_name = name.strip()
    if not clean_name:
        return {"success": False, "error": "Product name is required."}
    if price_rupees <= 0:
        return {"success": False, "error": "Price must be greater than 0."}
    if stock < 0 or low_stock_threshold < 0:
        return {"success": False, "error": "Stock and threshold cannot be negative."}

    slug = re.sub(r"[^a-z0-9]+", "_", clean_name.lower()).strip("_")[:24] or "item"
    product_id = f"prod_{slug}_{uuid.uuid4().hex[:4]}"
    price_paise = int(round(float(price_rupees) * 100))

    cat = (category or "staples").strip().lower()
    if not supplier_id:
        if cat in ("dairy", "bread"):
            supplier_id = "sup_dairy"
        elif cat == "beverages":
            supplier_id = "sup_beverages"
        else:
            supplier_id = "sup_fmcg"

    alias_list = [clean_name.lower()]
    short_name = re.sub(r"\s*\([^)]*\)", "", clean_name).strip().lower()
    if short_name and short_name not in alias_list:
        alias_list.append(short_name)
    for a in (aliases or []):
        al = str(a).strip().lower()
        if al and al not in alias_list:
            alias_list.append(al)

    conn = get_connection()
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            """INSERT INTO products
            (id, name, brand, category, unit, price_paise, stock, low_stock_threshold, aliases, substitute_ids, supplier_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                product_id,
                clean_name,
                (brand or "Local").strip(),
                cat,
                (unit or "packet").strip(),
                price_paise,
                int(stock),
                int(low_stock_threshold),
                json.dumps(alias_list),
                json.dumps([]),
                supplier_id,
            ),
        )
        row = conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
        conn.execute("COMMIT")
        conn.close()
        return {"success": True, "product": row_to_dict(row)}
    except Exception as exc:
        conn.execute("ROLLBACK")
        conn.close()
        return {"success": False, "error": str(exc)}


if __name__ == "__main__":
    mcp.run()
