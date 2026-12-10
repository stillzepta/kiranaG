"""Store UPI payment claims and settle them after owner verification."""

import json
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from uuid import uuid4

from db.store_db import format_paise, get_connection, record_owner_notification, row_to_dict


@contextmanager
def _write_transaction():
    with closing(get_connection()) as conn:
        conn.execute("BEGIN IMMEDIATE")
        with conn:
            yield conn


def is_pending(customer_id: str) -> bool:
    with closing(get_connection()) as conn:
        row = conn.execute(
            "SELECT 1 FROM udhaar_payments WHERE customer_id = ? AND status = 'pending'",
            (customer_id,),
        ).fetchone()
        return row is not None


def pending_payments() -> list[dict]:
    with closing(get_connection()) as conn:
        rows = conn.execute(
            """SELECT p.id, p.customer_id, p.amount_paise, p.created_at,
                      substr(p.reference, -4) AS reference_suffix, c.name AS customer_name
               FROM udhaar_payments p JOIN customers c ON c.id = p.customer_id
               WHERE p.status = 'pending' ORDER BY p.created_at DESC"""
        ).fetchall()
        return [dict(row) for row in rows]


def submit_payment(customer_id: str, amount_paise: int, reference: str) -> dict:
    with _write_transaction() as conn:
        existing = conn.execute(
            "SELECT * FROM udhaar_payments WHERE reference = ?", (reference,)
        ).fetchone()
        if existing:
            if existing["customer_id"] == customer_id and existing["amount_paise"] == amount_paise:
                return {"success": True, "id": existing["id"], "status": existing["status"]}
            return {"success": False, "error": "This payment reference has already been submitted."}

        customer = conn.execute("SELECT * FROM customers WHERE id = ?", (customer_id,)).fetchone()
        if not customer or amount_paise <= 0 or customer["udhaar_balance_paise"] != amount_paise:
            return {"success": False, "error": "The balance changed. Contact the shop before making another payment."}
        if conn.execute(
            "SELECT 1 FROM udhaar_payments WHERE customer_id = ? AND status = 'pending'", (customer_id,)
        ).fetchone():
            return {"success": False, "error": "A payment is already waiting for the shopkeeper to verify."}

        bills = conn.execute(
            "SELECT id FROM bills WHERE customer_id = ? AND status = 'udhaar'", (customer_id,)
        ).fetchall()
        payment_id = uuid4().hex
        conn.execute(
            """INSERT INTO udhaar_payments (id, customer_id, amount_paise, reference, bill_ids, created_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (payment_id, customer_id, amount_paise, reference,
             json.dumps([bill["id"] for bill in bills]), datetime.now(timezone.utc).isoformat()),
        )
        notice = record_owner_notification(
            conn, kind="udhaar_payment_pending", title="Udhaar payment needs verification",
            message=f"{customer['name']} reported a UPI payment of {format_paise(amount_paise)}.",
            amount=amount_paise / 100, customer_name=customer["name"], payment_status="Check UPI payment",
        )
        return {"success": True, "id": payment_id, "status": "pending", "notification": notice}


def review_payment(payment_id: str, reference: str, approve: bool) -> dict:
    with _write_transaction() as conn:
        payment = conn.execute("SELECT * FROM udhaar_payments WHERE id = ?", (payment_id,)).fetchone()
        if not payment:
            return {"success": False, "error": "Payment request not found."}
        if payment["status"] != "pending":
            return {"success": True, "status": payment["status"]}
        if not approve:
            conn.execute("UPDATE udhaar_payments SET status = 'rejected' WHERE id = ?", (payment_id,))
            return {"success": True, "status": "rejected"}
        if payment["reference"] != reference:
            return {"success": False, "error": "The UPI reference does not match the customer's submission."}

        customer_id = payment["customer_id"]
        amount = payment["amount_paise"]
        customer = conn.execute("SELECT * FROM customers WHERE id = ?", (customer_id,)).fetchone()
        bill_ids = json.loads(payment["bill_ids"])
        bills = conn.execute(
            "SELECT id, total_paise, status FROM bills WHERE customer_id = ?", (customer_id,)
        ).fetchall()
        included = [bill for bill in bills if bill["id"] in bill_ids]
        if (
            customer["udhaar_balance_paise"] < amount
            or len(included) != len(bill_ids)
            or any(bill["status"] != "udhaar" for bill in included)
            or sum(bill["total_paise"] for bill in included) > amount
        ):
            return {"success": False, "error": "This debt changed after submission. Review the customer's ledger."}

        conn.executemany(
            "UPDATE bills SET status = 'paid', payment_mode = 'UPI (Owner verified)' WHERE id = ?",
            [(bill_id,) for bill_id in bill_ids],
        )
        conn.execute(
            "UPDATE customers SET udhaar_balance_paise = udhaar_balance_paise - ? WHERE id = ?",
            (amount, customer_id),
        )
        conn.execute("UPDATE udhaar_payments SET status = 'verified' WHERE id = ?", (payment_id,))
        notice = record_owner_notification(
            conn, kind="udhaar_payment_verified", title="Udhaar payment verified",
            message=f"{customer['name']} paid {format_paise(amount)}.",
            amount=amount / 100, customer_name=customer["name"], payment_status="Paid",
        )
        settled = [row_to_dict(conn.execute("SELECT * FROM bills WHERE id = ?", (bill_id,)).fetchone())
                   for bill_id in bill_ids]
        return {"success": True, "status": "verified", "notification": notice,
                "bills": settled, "customer": {
                    "phone": customer["phone"], "name": customer["name"],
                    "udhaar_balance_paise": customer["udhaar_balance_paise"] - amount,
                }}
