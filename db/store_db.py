"""SQLite database schema and seed data for Local Kirana Store (integer paise pricing)."""

from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

DEFAULT_DB_PATH = str(Path(__file__).resolve().parent.parent / "kirana_store.db")


def get_db_path() -> str:
    if "KIRANA_DB_PATH" in os.environ:
        return os.environ["KIRANA_DB_PATH"]
    root_dir = Path(__file__).resolve().parent.parent
    if os.environ.get("VERCEL") or not os.access(root_dir, os.W_OK):
        return "/tmp/kirana_store.db"
    return DEFAULT_DB_PATH


def get_connection(db_path: str | None = None, timeout: float = 10.0) -> sqlite3.Connection:
    path = db_path or get_db_path()
    conn = sqlite3.connect(path, timeout=timeout, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def format_paise(paise: int) -> str:
    """Format integer paise as clean INR string (e.g. 7600 -> '₹76', 7650 -> '₹76.50')."""
    rupees, rem = divmod(int(paise), 100)
    if rem == 0:
        return f"₹{rupees}"
    return f"₹{rupees}.{rem:02d}"


def init_db(db_path: str | None = None, reset: bool = False) -> str:
    path = db_path or get_db_path()
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    with closing(get_connection(path)) as conn, conn:
        _init_schema(conn, reset)
    return path


def _init_schema(conn: sqlite3.Connection, reset: bool) -> None:
    cur = conn.cursor()
    cur.executescript(
        """
        BEGIN IMMEDIATE;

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
            price_paise INTEGER NOT NULL,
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
            udhaar_balance_paise INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS bills (
            id TEXT PRIMARY KEY,
            checkout_id TEXT UNIQUE,
            customer_id TEXT NOT NULL,
            items_json TEXT NOT NULL,
            subtotal_paise INTEGER NOT NULL,
            discount_paise INTEGER NOT NULL DEFAULT 0,
            total_paise INTEGER NOT NULL,
            payment_mode TEXT NOT NULL DEFAULT 'UPI/Cash',
            status TEXT NOT NULL DEFAULT 'confirmed',
            receipt_text TEXT NOT NULL DEFAULT '',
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
            unit_price_paise INTEGER NOT NULL,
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
            updated_at TEXT NOT NULL,
            FOREIGN KEY (supplier_id) REFERENCES suppliers(id)
        );

        CREATE TABLE IF NOT EXISTS owner_notifications (
            id TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            title TEXT NOT NULL,
            message TEXT NOT NULL,
            bill_id TEXT,
            amount REAL,
            customer_name TEXT,
            payment_status TEXT,
            created_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS udhaar_payments (
            id TEXT PRIMARY KEY,
            customer_id TEXT NOT NULL REFERENCES customers(id),
            amount_paise INTEGER NOT NULL CHECK (amount_paise > 0),
            reference TEXT NOT NULL UNIQUE,
            bill_ids TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL
        );
        CREATE UNIQUE INDEX IF NOT EXISTS one_pending_udhaar_payment
            ON udhaar_payments(customer_id) WHERE status = 'pending';

        CREATE TABLE IF NOT EXISTS carts (
            id TEXT PRIMARY KEY,
            customer_id TEXT NOT NULL UNIQUE,
            status TEXT NOT NULL DEFAULT 'active',
            items_json TEXT NOT NULL DEFAULT '[]',
            missing_items_json TEXT NOT NULL DEFAULT '[]',
            quote_id TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            last_activity_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            version INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY (customer_id) REFERENCES customers(id)
        );
        """
    )

    cart_cols = {row["name"] for row in cur.execute("PRAGMA table_info(carts)")}
    if "missing_items_json" not in cart_cols:
        cur.execute("ALTER TABLE carts ADD COLUMN missing_items_json TEXT NOT NULL DEFAULT '[]'")

    # Migrate databases created by the original rupee-valued schema.
    product_cols = {r["name"] for r in cur.execute("PRAGMA table_info(products)").fetchall()}
    if "price_paise" not in product_cols:
        cur.execute("ALTER TABLE products ADD COLUMN price_paise INTEGER")
        cur.execute("UPDATE products SET price_paise = CAST(ROUND(price * 100) AS INTEGER)")
    purchase_cols = {r["name"] for r in cur.execute("PRAGMA table_info(customer_purchases)").fetchall()}
    if "unit_price_paise" not in purchase_cols:
        cur.execute("ALTER TABLE customer_purchases ADD COLUMN unit_price_paise INTEGER")
        cur.execute("UPDATE customer_purchases SET unit_price_paise = CAST(ROUND(unit_price * 100) AS INTEGER)")
    bill_cols = {r["name"] for r in cur.execute("PRAGMA table_info(bills)").fetchall()}
    for name, ddl in (
        ("checkout_id", "TEXT"),
        ("subtotal_paise", "INTEGER"),
        ("discount_paise", "INTEGER DEFAULT 0"),
        ("total_paise", "INTEGER"),
        ("receipt_text", "TEXT DEFAULT ''"),
    ):
        if name not in bill_cols:
            cur.execute(f"ALTER TABLE bills ADD COLUMN {name} {ddl}")
    if "subtotal" in bill_cols:
        cur.execute("UPDATE bills SET subtotal_paise=CAST(ROUND(subtotal*100) AS INTEGER) WHERE subtotal_paise IS NULL")
    if "discount" in bill_cols:
        cur.execute("UPDATE bills SET discount_paise=CAST(ROUND(discount*100) AS INTEGER) WHERE discount_paise IS NULL")
    if "total" in bill_cols:
        cur.execute("UPDATE bills SET total_paise=CAST(ROUND(total*100) AS INTEGER) WHERE total_paise IS NULL")
    customer_cols = {r["name"] for r in cur.execute("PRAGMA table_info(customers)").fetchall()}
    if "udhaar_balance_paise" not in customer_cols:
        cur.execute("ALTER TABLE customers ADD COLUMN udhaar_balance_paise INTEGER DEFAULT 0")
        cur.execute("UPDATE customers SET udhaar_balance_paise=CAST(ROUND(udhaar_balance*100) AS INTEGER)")
    draft_cols = {r["name"] for r in cur.execute("PRAGMA table_info(supplier_drafts)").fetchall()}
    if "updated_at" not in draft_cols:
        cur.execute("ALTER TABLE supplier_drafts ADD COLUMN updated_at TEXT")
        cur.execute("UPDATE supplier_drafts SET updated_at=created_at WHERE updated_at IS NULL")

    # This database is the demo store. Reset its data in one transaction so
    # connected MCP servers never observe a partially recreated database.
    if reset:
        for table in ("udhaar_payments", "owner_notifications", "checkout_receipts", "customer_purchases", "bills", "supplier_drafts", "carts", "products", "customers", "suppliers"):
            cur.execute(f"DELETE FROM {table}")
        cur.execute("DELETE FROM sqlite_sequence WHERE name = 'customer_purchases'")

    # Seed only if empty
    existing = cur.execute("SELECT COUNT(*) FROM products").fetchone()[0]
    if existing == 0:
        _seed_data(cur)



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
        (
            "prod_maggi",
            "Maggi 2-Minute Masala Noodles (70g)",
            "Nestle",
            "noodles",
            "packet",
            1400,
            18,
            6,
            json.dumps(["maggi", "maggie", "magi", "masala maggi", "noodles", "2 minute noodles"]),
            json.dumps(["prod_yippee", "prod_topramen"]),
            "sup_fmcg",
        ),
        (
            "prod_yippee",
            "Sunfeast YiPPee! Magic Masala (70g)",
            "Sunfeast",
            "noodles",
            "packet",
            1400,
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
            1500,
            8,
            4,
            json.dumps(["top ramen", "ramen"]),
            json.dumps(["prod_maggi", "prod_yippee"]),
            "sup_fmcg",
        ),
        (
            "prod_doodh_amul",
            "Amul Taaza Toned Milk (500ml)",
            "Amul",
            "dairy",
            "packet",
            2800,
            4,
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
            2800,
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
            3400,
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
            4500,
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
            5800,
            3,
            4,
            json.dumps(["butter", "makkhan", "amul butter"]),
            json.dumps([]),
            "sup_dairy",
        ),
        (
            "prod_goodday",
            "Britannia Good Day Butter Biscuit (75g)",
            "Britannia",
            "biscuits",
            "packet",
            2000,
            0,
            6,
            json.dumps(["good day", "goodday", "butter biscuit", "good day butter"]),
            json.dumps(["prod_moms_magic", "prod_parleg", "prod_marie"]),
            "sup_fmcg",
        ),
        (
            "prod_moms_magic",
            "Sunfeast Mom's Magic Cashew & Butter (75g)",
            "Sunfeast",
            "biscuits",
            "packet",
            2000,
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
            1000,
            25,
            8,
            json.dumps(["parle g", "parle-g", "parleg", "parleji", "glucose biscuit"]),
            json.dumps(["prod_goodday", "prod_moms_magic"]),
            "sup_fmcg",
        ),
        (
            "prod_marie",
            "Britannia Marie Gold Biscuit (120g)",
            "Britannia",
            "biscuits",
            "packet",
            2500,
            9,
            4,
            json.dumps(["marie", "marie gold", "tea biscuit"]),
            json.dumps(["prod_goodday", "prod_parleg"]),
            "sup_fmcg",
        ),
        (
            "prod_atta",
            "Aashirvaad Shudh Chakki Atta (5kg)",
            "Aashirvaad",
            "staples",
            "bag",
            24500,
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
            14500,
            2,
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
            5200,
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
            4000,
            15,
            6,
            json.dumps(["coke", "coca cola", "cola", "cold drink", "thanda"]),
            json.dumps([]),
            "sup_beverages",
        ),
        (
            "prod_maida",
            "Rajdhani Fine Maida (500g)",
            "Rajdhani",
            "staples",
            "pack",
            3500,
            12,
            4,
            json.dumps(["maida", "refined flour", "all purpose flour", "momo flour"]),
            json.dumps(["prod_atta"]),
            "sup_fmcg",
        ),
        (
            "prod_rice",
            "India Gate Basmati Rice (1kg)",
            "India Gate",
            "staples",
            "pack",
            11500,
            10,
            4,
            json.dumps(["basmati rice", "basmati", "rice", "chawal", "biryani rice"]),
            json.dumps([]),
            "sup_fmcg",
        ),
        (
            "prod_oil",
            "Fortune Sunlite Refined Oil (1L)",
            "Fortune",
            "staples",
            "bottle",
            14500,
            8,
            3,
            json.dumps(["oil", "cooking oil", "refined oil", "tel", "fortune oil"]),
            json.dumps([]),
            "sup_fmcg",
        ),
        (
            "prod_paneer",
            "Amul Fresh Malai Paneer (200g)",
            "Amul",
            "dairy",
            "pack",
            9500,
            7,
            3,
            json.dumps(["paneer", "amul paneer", "cottage cheese"]),
            json.dumps([]),
            "sup_dairy",
        ),
        (
            "prod_veggies",
            "Fresh Mixed Veggies Pack (500g)",
            "Fresh Farm",
            "vegetables",
            "pack",
            6000,
            10,
            4,
            json.dumps(["veggies", "vegetables", "sabzi", "sabji", "mixed veggies", "onion", "pyaz", "cabbage", "patta gobhi", "carrot", "gajar", "capsicum", "shimla mirch", "tomato", "tamatar"]),
            json.dumps([]),
            "sup_dairy",
        ),
        (
            "prod_biryani_masala",
            "MDH Bombay Biryani Masala (50g)",
            "MDH",
            "staples",
            "pack",
            4500,
            14,
            5,
            json.dumps(["biryani masala", "garam masala", "masala", "spices", "khada masala"]),
            json.dumps([]),
            "sup_fmcg",
        ),
        (
            "prod_ginger_garlic",
            "Dabur Hommade Ginger Garlic Paste (200g)",
            "Dabur",
            "staples",
            "pack",
            5500,
            9,
            4,
            json.dumps(["ginger garlic paste", "ginger garlic", "adrak lehsun", "adrak", "lehsun", "garlic", "ginger"]),
            json.dumps([]),
            "sup_fmcg",
        ),
        (
            "prod_soya_sauce",
            "Ching's Dark Soy Sauce (200g)",
            "Ching's",
            "staples",
            "bottle",
            4800,
            11,
            4,
            json.dumps(["soy sauce", "soya sauce", "chings soy sauce", "vinegar", "chilli sauce"]),
            json.dumps([]),
            "sup_fmcg",
        ),
        (
            "prod_salt",
            "Tata Salt Iodized (1kg)",
            "Tata",
            "staples",
            "pack",
            2800,
            20,
            6,
            json.dumps(["salt", "namak", "tata salt"]),
            json.dumps([]),
            "sup_fmcg",
        ),
        (
            "prod_curd",
            "Amul Masti Dahi (400g)",
            "Amul",
            "dairy",
            "cup",
            3800,
            8,
            4,
            json.dumps(["dahi", "curd", "yogurt", "amul dahi"]),
            json.dumps([]),
            "sup_dairy",
        ),
        (
            "prod_toor_dal",
            "Tata Sampann Toor Dal (1kg)",
            "Tata Sampann",
            "staples",
            "pack",
            16500,
            12,
            4,
            json.dumps(["toor dal", "arhar dal", "dal", "daal", "tata dal"]),
            json.dumps(["prod_moong_dal"]),
            "sup_fmcg",
        ),
        (
            "prod_moong_dal",
            "Tata Sampann Moong Dal (1kg)",
            "Tata Sampann",
            "staples",
            "pack",
            14500,
            9,
            4,
            json.dumps(["moong dal", "mung dal", "yellow dal"]),
            json.dumps(["prod_toor_dal"]),
            "sup_fmcg",
        ),
        (
            "prod_besan",
            "Fortune Chakki Fresh Besan (500g)",
            "Fortune",
            "staples",
            "pack",
            6500,
            14,
            5,
            json.dumps(["besan", "gram flour"]),
            json.dumps([]),
            "sup_fmcg",
        ),
        (
            "prod_poha",
            "Rajdhani Thick Poha (500g)",
            "Rajdhani",
            "staples",
            "pack",
            4500,
            15,
            5,
            json.dumps(["poha", "chivda", "flattened rice"]),
            json.dumps([]),
            "sup_fmcg",
        ),
        (
            "prod_suji",
            "Rajdhani Sooji / Rava (500g)",
            "Rajdhani",
            "staples",
            "pack",
            4200,
            11,
            4,
            json.dumps(["suji", "sooji", "rava", "semolina"]),
            json.dumps([]),
            "sup_fmcg",
        ),
        (
            "prod_ghee",
            "Amul Pure Cow Ghee (500ml)",
            "Amul",
            "dairy",
            "jar",
            32500,
            6,
            3,
            json.dumps(["ghee", "desi ghee", "amul ghee"]),
            json.dumps([]),
            "sup_dairy",
        ),
        (
            "prod_cheese",
            "Amul Processed Cheese Slices (200g)",
            "Amul",
            "dairy",
            "pack",
            13500,
            8,
            3,
            json.dumps(["cheese", "cheese slice", "amul cheese"]),
            json.dumps([]),
            "sup_dairy",
        ),
        (
            "prod_eggs",
            "Farm Fresh White Eggs (6 pcs)",
            "Farm Fresh",
            "dairy",
            "pack",
            5400,
            10,
            4,
            json.dumps(["eggs", "egg", "anda", "ande"]),
            json.dumps([]),
            "sup_dairy",
        ),
        (
            "prod_coffee",
            "Nescafe Classic Coffee (50g)",
            "Nescafe",
            "tea_coffee",
            "jar",
            17500,
            7,
            3,
            json.dumps(["coffee", "nescafe", "koffee"]),
            json.dumps([]),
            "sup_fmcg",
        ),
        (
            "prod_chips",
            "Lay's India's Magic Masala Chips (50g)",
            "Lay's",
            "snacks",
            "packet",
            2000,
            22,
            6,
            json.dumps(["chips", "lays", "lay's", "wafer"]),
            json.dumps(["prod_bhujia"]),
            "sup_fmcg",
        ),
        (
            "prod_bhujia",
            "Haldiram's Aloo Bhujia (200g)",
            "Haldiram's",
            "snacks",
            "packet",
            5500,
            16,
            5,
            json.dumps(["bhujia", "aloo bhujia", "namkeen", "haldiram"]),
            json.dumps(["prod_chips"]),
            "sup_fmcg",
        ),
        (
            "prod_ketchup",
            "Kissan Fresh Tomato Ketchup (500g)",
            "Kissan",
            "staples",
            "bottle",
            11500,
            9,
            4,
            json.dumps(["ketchup", "tomato ketchup", "sauce", "tomato sauce"]),
            json.dumps([]),
            "sup_fmcg",
        ),
    ]
    if "price" in {r["name"] for r in cur.execute("PRAGMA table_info(products)").fetchall()}:
        legacy_products = [p[:5] + (p[5] / 100, p[5]) + p[6:] for p in products]
        cur.executemany(
            """INSERT INTO products
            (id, name, brand, category, unit, price, price_paise, stock, low_stock_threshold, aliases, substitute_ids, supplier_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            legacy_products,
        )
    else:
        cur.executemany(
            """INSERT INTO products
            (id, name, brand, category, unit, price_paise, stock, low_stock_threshold, aliases, substitute_ids, supplier_id)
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
            json.dumps({
                "usual_milk": "Amul Taaza Toned Milk (500ml)",
                "usual_biscuit": "Britannia Good Day Butter Biscuit (75g)",
                "sunday_habit": "Buys Maggi every Sunday",
            }),
            0,
            (now - timedelta(days=90)).isoformat(),
        ),
        (
            "cust_priya",
            "Priya Verma",
            "9811223344",
            "Priya ji",
            json.dumps({
                "usual_tea": "Tata Tea Gold (250g)",
                "usual_biscuit": "Britannia Marie Gold Biscuit (120g)",
            }),
            12000,
            (now - timedelta(days=45)).isoformat(),
        ),
    ]
    cur.executemany(
        "INSERT INTO customers (id, name, phone, nickname, preferences, udhaar_balance_paise, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        customers,
    )

    past_purchases = [
        (
            "cust_rahul",
            "BILL-1001",
            "prod_maggi",
            "Maggi 2-Minute Masala Noodles (70g)",
            "noodles",
            4,
            1400,
            (now - timedelta(days=7)).isoformat(),
        ),
        (
            "cust_rahul",
            "BILL-1001",
            "prod_goodday",
            "Britannia Good Day Butter Biscuit (75g)",
            "biscuits",
            2,
            2000,
            (now - timedelta(days=4)).isoformat(),
        ),
        (
            "cust_rahul",
            "BILL-1002",
            "prod_doodh_amul",
            "Amul Taaza Toned Milk (500ml)",
            "dairy",
            1,
            2800,
            (now - timedelta(days=2)).isoformat(),
        ),
        (
            "cust_priya",
            "BILL-1003",
            "prod_chai",
            "Tata Tea Gold (250g)",
            "tea_coffee",
            1,
            14500,
            (now - timedelta(days=5)).isoformat(),
        ),
        (
            "cust_priya",
            "BILL-1003",
            "prod_marie",
            "Britannia Marie Gold Biscuit (120g)",
            "biscuits",
            2,
            2500,
            (now - timedelta(days=5)).isoformat(),
        ),
    ]
    if "unit_price" in {r["name"] for r in cur.execute("PRAGMA table_info(customer_purchases)").fetchall()}:
        cur.executemany(
            """INSERT INTO customer_purchases
            (customer_id, bill_id, product_id, product_name, category, quantity, unit_price, unit_price_paise, purchased_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [p[:6] + (p[6] / 100, p[6]) + p[7:] for p in past_purchases],
        )
    else:
        cur.executemany(
            """INSERT INTO customer_purchases
            (customer_id, bill_id, product_id, product_name, category, quantity, unit_price_paise, purchased_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            past_purchases,
        )

    bill_values = (
            "BILL-1001",
            "seed-bill-1001",
            "cust_rahul",
            json.dumps([
                {"product_id": "prod_maggi", "name": "Maggi 2-Minute Masala Noodles (70g)", "qty": 4, "unit": "packet", "unit_price_paise": 1400, "line_total_paise": 5600, "unit_price": 14.0, "line_total": 56.0},
                {"product_id": "prod_goodday", "name": "Britannia Good Day Butter Biscuit (75g)", "qty": 2, "unit": "packet", "unit_price_paise": 2000, "line_total_paise": 4000, "unit_price": 20.0, "line_total": 40.0},
            ]),
            9600,
            0,
            9600,
            "UPI",
            "paid",
            "🧾 *Local Kirana Store — BILL-1001*\nCustomer: Rahul Sharma\n\n1. Maggi 2-Minute Masala Noodles (70g) × 4 = ₹56\n2. Britannia Good Day Butter Biscuit (75g) × 2 = ₹40\n\n*Total: ₹96* (UPI)",
            (now - timedelta(days=4)).isoformat(),
        )
    if "subtotal" in {r["name"] for r in cur.execute("PRAGMA table_info(bills)").fetchall()}:
        cur.execute("""INSERT INTO bills
            (id, checkout_id, customer_id, items_json, subtotal, discount, total, subtotal_paise, discount_paise, total_paise, payment_mode, status, receipt_text, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (bill_values[0], bill_values[1], bill_values[2], bill_values[3], 96.0, 0.0, 96.0, *bill_values[4:]))
    else:
        cur.execute("""INSERT INTO bills
            (id, checkout_id, customer_id, items_json, subtotal_paise, discount_paise, total_paise, payment_mode, status, receipt_text, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""", bill_values)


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
    if "price_paise" in d:
        d["price"] = round(d["price_paise"] / 100.0, 2)
    if "unit_price_paise" in d:
        d["unit_price"] = round(d["unit_price_paise"] / 100.0, 2)
    if "subtotal_paise" in d:
        d["subtotal"] = round(d["subtotal_paise"] / 100.0, 2)
    if "discount_paise" in d:
        d["discount"] = round(d["discount_paise"] / 100.0, 2)
    if "total_paise" in d:
        d["total"] = round(d["total_paise"] / 100.0, 2)
    if "udhaar_balance_paise" in d:
        d["udhaar_balance"] = round((d["udhaar_balance_paise"] or 0) / 100.0, 2)
    return d


def record_owner_notification(
    conn: sqlite3.Connection,
    *,
    kind: str,
    title: str,
    message: str,
    bill_id: str | None = None,
    amount: float | None = None,
    customer_name: str | None = None,
    payment_status: str | None = None,
) -> dict[str, Any]:
    """Insert an owner notification row within the caller's SQLite transaction."""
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
    conn.execute(
        """INSERT INTO owner_notifications
        (id, kind, title, message, bill_id, amount, customer_name, payment_status, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            notif["id"],
            notif["kind"],
            notif["title"],
            notif["message"],
            notif["bill_id"],
            notif["amount"],
            notif["customer_name"],
            notif["payment_status"],
            notif["created_at"],
        ),
    )
    return notif
