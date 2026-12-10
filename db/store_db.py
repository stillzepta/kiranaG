"""SQLite database schema and seed data for Sharma Kirana Store."""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

DEFAULT_DB_PATH = str(Path(__file__).resolve().parent.parent / "kirana_store.db")


def get_db_path() -> str:
    return os.environ.get("KIRANA_DB_PATH", DEFAULT_DB_PATH)


def get_connection(db_path: str | None = None) -> sqlite3.Connection:
    path = db_path or get_db_path()
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(db_path: str | None = None, reset: bool = False) -> str:
    path = db_path or get_db_path()
    conn = get_connection(path)
    cur = conn.cursor()

    cur.executescript(
        """
        CREATE TABLE IF NOT EXISTS suppliers (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            contact_person TEXT NOT NULL,
            phone TEXT NOT NULL,
            categories TEXT NOT NULL,
            delivery_eta TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS products (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            brand TEXT NOT NULL,
            category TEXT NOT NULL,
            unit TEXT NOT NULL,
            price REAL NOT NULL,
            stock INTEGER NOT NULL,
            low_stock_threshold INTEGER NOT NULL DEFAULT 5,
            aliases TEXT NOT NULL,
            substitute_ids TEXT NOT NULL,
            supplier_id TEXT NOT NULL,
            FOREIGN KEY (supplier_id) REFERENCES suppliers(id)
        );

        CREATE TABLE IF NOT EXISTS customers (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            phone TEXT UNIQUE NOT NULL,
            nickname TEXT,
            preferences TEXT NOT NULL DEFAULT '{}',
            udhaar_balance REAL NOT NULL DEFAULT 0.0,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS bills (
            id TEXT PRIMARY KEY,
            customer_id TEXT NOT NULL,
            items_json TEXT NOT NULL,
            subtotal REAL NOT NULL,
            discount REAL NOT NULL DEFAULT 0.0,
            total REAL NOT NULL,
            payment_mode TEXT NOT NULL DEFAULT 'UPI/Cash',
            status TEXT NOT NULL DEFAULT 'confirmed',
            created_at TEXT NOT NULL,
            FOREIGN KEY (customer_id) REFERENCES customers(id)
        );

        CREATE TABLE IF NOT EXISTS checkout_receipts (
            quote_id TEXT PRIMARY KEY,
            customer_id TEXT NOT NULL,
            receipt_json TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS customer_purchases (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            customer_id TEXT NOT NULL,
            bill_id TEXT,
            product_id TEXT NOT NULL,
            product_name TEXT NOT NULL,
            category TEXT NOT NULL,
            quantity INTEGER NOT NULL,
            unit_price REAL NOT NULL,
            purchased_at TEXT NOT NULL,
            FOREIGN KEY (customer_id) REFERENCES customers(id),
            FOREIGN KEY (product_id) REFERENCES products(id)
        );

        CREATE TABLE IF NOT EXISTS supplier_drafts (
            id TEXT PRIMARY KEY,
            supplier_id TEXT NOT NULL,
            supplier_name TEXT NOT NULL,
            supplier_phone TEXT NOT NULL,
            items_json TEXT NOT NULL,
            message_text TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'draft',
            created_at TEXT NOT NULL,
            FOREIGN KEY (supplier_id) REFERENCES suppliers(id)
        );
        """
    )

    # This database is the demo store. Reset its data in one transaction so
    # connected MCP servers never observe a partially recreated database.
    if reset:
        for table in ("checkout_receipts", "customer_purchases", "bills", "supplier_drafts", "products", "customers", "suppliers"):
            cur.execute(f"DELETE FROM {table}")
        cur.execute("DELETE FROM sqlite_sequence WHERE name = 'customer_purchases'")

    # Seed only if empty
    existing = cur.execute("SELECT COUNT(*) FROM products").fetchone()[0]
    if existing == 0:
        _seed_data(cur)

    conn.commit()
    conn.close()
    return path


def _seed_data(cur: sqlite3.Cursor) -> None:
    suppliers = [
        (
            "sup_fmcg",
            "Gupta Wholesale Distributors",
            "Ramesh Gupta",
            "+91 98110 22334",
            json.dumps(["noodles", "biscuits", "snacks", "tea_coffee", "staples"]),
            "Same day evening (4-6 PM)",
        ),
        (
            "sup_dairy",
            "Amul Dairy & Fresh Agency",
            "Suresh Patel",
            "+91 98201 55667",
            json.dumps(["dairy", "bread"]),
            "Tomorrow morning 6:30 AM",
        ),
        (
            "sup_beverages",
            "Mahalaxmi Cold Drinks & Beverages",
            "Vikram Jain",
            "+91 99100 77889",
            json.dumps(["beverages", "dairy"]),
            "Within 4 hours",
        ),
    ]
    cur.executemany(
        "INSERT INTO suppliers (id, name, contact_person, phone, categories, delivery_eta) VALUES (?, ?, ?, ?, ?, ?)",
        suppliers,
    )

    products = [
        # Noodles
        (
            "prod_maggi",
            "Maggi 2-Minute Masala Noodles (70g)",
            "Nestle",
            "noodles",
            "packet",
            14.0,
            8,
            6,
            json.dumps(["maggi", "maggie", "masala maggi", "noodles", "2 minute noodles"]),
            json.dumps(["prod_yippee", "prod_topramen"]),
            "sup_fmcg",
        ),
        (
            "prod_yippee",
            "Sunfeast YiPPee! Magic Masala (70g)",
            "Sunfeast",
            "noodles",
            "packet",
            14.0,
            12,
            5,
            json.dumps(["yippee", "yippe", "sunfeast noodles"]),
            json.dumps(["prod_maggi", "prod_topramen"]),
            "sup_fmcg",
        ),
        (
            "prod_topramen",
            "Top Ramen Curry Noodles (70g)",
            "Nissin",
            "noodles",
            "packet",
            15.0,
            8,
            4,
            json.dumps(["top ramen", "ramen"]),
            json.dumps(["prod_maggi", "prod_yippee"]),
            "sup_fmcg",
        ),
        # Dairy & Bread
        (
            "prod_doodh_amul",
            "Amul Taaza Toned Milk (500ml)",
            "Amul",
            "dairy",
            "packet",
            28.0,
            4,  # Intentionally near low-stock threshold (5) -> drops to 3 and triggers alert!
            5,
            json.dumps(["doodh", "milk", "amul doodh", "amul taaza", "taaza", "toned milk"]),
            json.dumps(["prod_doodh_mother", "prod_doodh_fullcream"]),
            "sup_dairy",
        ),
        (
            "prod_doodh_mother",
            "Mother Dairy Toned Milk (500ml)",
            "Mother Dairy",
            "dairy",
            "packet",
            28.0,
            10,
            5,
            json.dumps(["mother dairy", "mother dairy milk", "mother dairy doodh"]),
            json.dumps(["prod_doodh_amul", "prod_doodh_fullcream"]),
            "sup_dairy",
        ),
        (
            "prod_doodh_fullcream",
            "Amul Gold Full Cream Milk (500ml)",
            "Amul",
            "dairy",
            "packet",
            34.0,
            6,
            4,
            json.dumps(["amul gold", "full cream milk", "full cream doodh"]),
            json.dumps(["prod_doodh_amul", "prod_doodh_mother"]),
            "sup_dairy",
        ),
        (
            "prod_bread",
            "Harvest Gold White Bread (400g)",
            "Harvest Gold",
            "bread",
            "loaf",
            45.0,
            7,
            3,
            json.dumps(["bread", "double roti", "harvest gold"]),
            json.dumps([]),
            "sup_dairy",
        ),
        (
            "prod_butter",
            "Amul Pasteurised Butter (100g)",
            "Amul",
            "dairy",
            "pack",
            58.0,
            3,
            4,  # Already low stock
            json.dumps(["butter", "makkhan", "amul butter"]),
            json.dumps([]),
            "sup_dairy",
        ),
        # Biscuits (Good Day Butter is OUT OF STOCK for the live demo challenge!)
        (
            "prod_goodday",
            "Britannia Good Day Butter Biscuit (75g)",
            "Britannia",
            "biscuits",
            "packet",
            20.0,
            0,  # OUT OF STOCK for live demo!
            6,
            json.dumps(["good day", "goodday", "butter biscuit", "good day butter", "biscuit"]),
            json.dumps(["prod_moms_magic", "prod_parleg", "prod_marie"]),
            "sup_fmcg",
        ),
        (
            "prod_moms_magic",
            "Sunfeast Mom's Magic Cashew & Butter (75g)",
            "Sunfeast",
            "biscuits",
            "packet",
            20.0,
            14,
            5,
            json.dumps(["moms magic", "mom's magic", "cashew biscuit", "sunfeast biscuit"]),
            json.dumps(["prod_goodday", "prod_parleg"]),
            "sup_fmcg",
        ),
        (
            "prod_parleg",
            "Parle-G Gold Glucose Biscuit (100g)",
            "Parle",
            "biscuits",
            "packet",
            10.0,
            25,
            8,
            json.dumps(["parle g", "parle-g", "parleg", "glucose biscuit"]),
            json.dumps(["prod_goodday", "prod_moms_magic"]),
            "sup_fmcg",
        ),
        (
            "prod_marie",
            "Britannia Marie Gold Biscuit (120g)",
            "Britannia",
            "biscuits",
            "packet",
            25.0,
            9,
            4,
            json.dumps(["marie", "marie gold", "tea biscuit"]),
            json.dumps(["prod_goodday", "prod_parleg"]),
            "sup_fmcg",
        ),
        # Staples & Daily Essentials
        (
            "prod_atta",
            "Aashirvaad Shudh Chakki Atta (5kg)",
            "Aashirvaad",
            "staples",
            "bag",
            245.0,
            6,
            3,
            json.dumps(["atta", "aata", "aashirvaad atta", "flour"]),
            json.dumps([]),
            "sup_fmcg",
        ),
        (
            "prod_chai",
            "Tata Tea Gold (250g)",
            "Tata",
            "tea_coffee",
            "pack",
            145.0,
            2,  # Low stock
            4,
            json.dumps(["chai", "chai patti", "tata tea", "tea"]),
            json.dumps([]),
            "sup_fmcg",
        ),
        (
            "prod_sugar",
            "Madhur Pure & Hygienic Sugar (1kg)",
            "Madhur",
            "staples",
            "pack",
            52.0,
            11,
            5,
            json.dumps(["cheeni", "chini", "sugar", "shakkar"]),
            json.dumps([]),
            "sup_fmcg",
        ),
        (
            "prod_coke",
            "Coca-Cola (750ml)",
            "Coca-Cola",
            "beverages",
            "bottle",
            40.0,
            15,
            6,
            json.dumps(["coke", "coca cola", "cola", "cold drink", "thanda"]),
            json.dumps([]),
            "sup_beverages",
        ),
    ]
    cur.executemany(
        """INSERT INTO products
        (id, name, brand, category, unit, price, stock, low_stock_threshold, aliases, substitute_ids, supplier_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        products,
    )

    now = datetime.now()
    customers = [
        (
            "cust_rahul",
            "Rahul Sharma",
            "9876543210",
            "Rahul bhai",
            json.dumps({"usual_milk": "Amul Taaza Toned Milk (500ml)", "usual_biscuit": "Britannia Good Day Butter Biscuit (75g)", "sunday_habit": "Buys Maggi every Sunday"}),
            0.0,
            (now - timedelta(days=90)).isoformat(),
        ),
        (
            "cust_priya",
            "Priya Verma",
            "9811223344",
            "Priya ji",
            json.dumps({"usual_tea": "Tata Tea Gold (250g)", "usual_biscuit": "Britannia Marie Gold Biscuit (120g)"}),
            120.0,
            (now - timedelta(days=45)).isoformat(),
        ),
    ]
    cur.executemany(
        "INSERT INTO customers (id, name, phone, nickname, preferences, udhaar_balance, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        customers,
    )

    # Seed Rahul's past purchases (including Good Day Butter Biscuit last time & Maggi on Sundays!)
    past_purchases = [
        (
            "cust_rahul",
            "BILL-1001",
            "prod_maggi",
            "Maggi 2-Minute Masala Noodles (70g)",
            "noodles",
            4,
            14.0,
            (now - timedelta(days=7)).isoformat(),
        ),
        (
            "cust_rahul",
            "BILL-1001",
            "prod_goodday",
            "Britannia Good Day Butter Biscuit (75g)",
            "biscuits",
            2,
            20.0,
            (now - timedelta(days=4)).isoformat(),
        ),
        (
            "cust_rahul",
            "BILL-1002",
            "prod_doodh_amul",
            "Amul Taaza Toned Milk (500ml)",
            "dairy",
            1,
            28.0,
            (now - timedelta(days=2)).isoformat(),
        ),
        (
            "cust_priya",
            "BILL-1003",
            "prod_chai",
            "Tata Tea Gold (250g)",
            "tea_coffee",
            1,
            145.0,
            (now - timedelta(days=5)).isoformat(),
        ),
        (
            "cust_priya",
            "BILL-1003",
            "prod_marie",
            "Britannia Marie Gold Biscuit (120g)",
            "biscuits",
            2,
            25.0,
            (now - timedelta(days=5)).isoformat(),
        ),
    ]
    cur.executemany(
        """INSERT INTO customer_purchases
        (customer_id, bill_id, product_id, product_name, category, quantity, unit_price, purchased_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        past_purchases,
    )

    # Seed historical bill for reference
    cur.execute(
        """INSERT INTO bills (id, customer_id, items_json, subtotal, discount, total, payment_mode, status, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            "BILL-1001",
            "cust_rahul",
            json.dumps([
                {"product_id": "prod_maggi", "name": "Maggi 2-Minute Masala Noodles (70g)", "qty": 4, "unit_price": 14.0, "line_total": 56.0},
                {"product_id": "prod_goodday", "name": "Britannia Good Day Butter Biscuit (75g)", "qty": 2, "unit_price": 20.0, "line_total": 40.0},
            ]),
            96.0,
            0.0,
            96.0,
            "UPI",
            "paid",
            (now - timedelta(days=4)).isoformat(),
        ),
    )


def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    d = dict(row)
    for key in ("aliases", "substitute_ids", "categories", "items_json"):
        if key in d and isinstance(d[key], str):
            try:
                d[key] = json.loads(d[key])
            except json.JSONDecodeError:
                pass
    if "preferences" in d and isinstance(d["preferences"], str):
        try:
            d["preferences"] = json.loads(d["preferences"])
        except json.JSONDecodeError:
            pass
    return d
