"""Comprehensive acceptance & regression tests for Kirana Store MVP."""

from __future__ import annotations

import asyncio
import os
import tempfile
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from agent.kirana_agent import KiranaAgent
from agent.mcp_hub import MCPHub
from db.store_db import init_db


async def run_all_tests() -> None:
    hub = MCPHub()
    await hub.connect()

    try:
        assert set(hub.sessions.keys()) == {"inventory", "billing", "customer_memory", "supplier"}
        assert len(hub.tools_metadata) >= 16

        # =====================================================================
        # TEST 1: Full Judge Demo Flow + Explicit Confirmation + Idempotency
        # =====================================================================
        init_db(reset=True)
        agent = KiranaAgent(hub)

        # Suggestions reflect history, stock, and customer identity.
        suggestions = await agent.handle_message("9876543210", "suggest items")
        assert any(item["product_id"] == "prod_maggi" for item in suggestions["suggestions"])
        assert all(item["product_id"] != "prod_goodday" for item in suggestions["suggestions"])
        newcomer = await agent.handle_message("9000000000", "hello")
        assert newcomer["suggestions"] == []
        other = await agent.handle_message("9000000001", "hello")
        assert newcomer["customer"]["id"] != other["customer"]["id"]
        new_order = await agent.handle_message("9000000000", "2 maggi")
        assert new_order.get("quote")
        new_order = await agent.handle_message("9000000000", "haan")
        assert new_order.get("bill")
        new_suggestions = await agent.handle_message("9000000000", "suggest items")
        assert new_suggestions["suggestions"][0]["total_quantity"] == 2
        assert (await agent.handle_message("9000000001", "hello"))["suggestions"] == []
        # Restore inventory for the demo scenario.
        init_db(reset=True)

        # Step 1: Judge Demo Challenge
        r1 = await agent.handle_message(
            "9876543210",
            "Bhaiya, 2 Maggi, ek doodh, aur woh wala biscuit jo pichli baar liya tha.",
        )
        assert "Good Day" in r1["reply"]
        assert "available nahi" in r1["reply"].lower()
        assert "Mom's Magic" in r1["reply"]
        assert r1.get("pending_substitute")
        tools_1 = {t["tool"] for t in r1["mcp_trace"]}
        assert {"get_or_create_customer", "recall_last_item", "search_product", "check_availability", "suggest_alternatives", "calculate_bill"}.issubset(tools_1)

        # Step 2: Confirm substitute
        selection = await agent.handle_message("9876543210", "Haan Mom's Magic de do")
        assert selection["awaiting_confirmation"] and selection["provisional_bill"]["total"] == 76
        r2 = await agent.handle_message("9876543210", "Confirm", selection["quote"]["quote_id"])
        print("TURN 2 REPLY:\n", r2["reply"], "\n")
        assert r2.get("bill")
        assert r2["bill"]["total"] == 76.0  # 2*14 + 28 + 20
        assert len(r2.get("supplier_drafts", [])) >= 1
        tools_2 = {t["tool"] for t in r2["mcp_trace"]}
        assert {"checkout_quote", "get_low_stock_products", "draft_reorder_message"}.issubset(tools_2)

        maggi = await hub.call_tool("check_availability", {"product_id": "prod_maggi", "quantity": 1})
        assert maggi["current_stock"] == 16
        assert maggi["is_low_stock"] is False
        doodh = await hub.call_tool("check_availability", {"product_id": "prod_doodh_amul", "quantity": 1})
        assert doodh["current_stock"] == 3
        assert doodh["is_low_stock"] is True
        moms = await hub.call_tool("check_availability", {"product_id": "prod_moms_magic", "quantity": 1})
        assert moms["current_stock"] == 13

        hist = await hub.call_tool("get_purchase_history", {"customer_id": "cust_rahul", "limit": 10})
        bill = r2["bill"]
        assert any(p["bill_id"] == bill["bill_id"] and p["product_id"] == "prod_moms_magic" for p in hist["purchases"])

        assert len(r2.get("supplier_drafts", [])) >= 1
        draft_id = r2["supplier_drafts"][0]["draft_id"]
        edited = await hub.call_tool("update_reorder_draft", {"draft_id": draft_id, "message_text": "Updated draft text"})
        assert edited["success"] is True
        assert edited["draft"]["message_text"] == "Updated draft text"

        # Turn 4: Duplicate confirmation -> idempotent replay, no duplicate bill or stock deduction!
        r4 = await agent.handle_message("9876543210", "Confirm", bill["quote_id"])
        assert r4["bill"]["idempotent_replay"]
        assert r4["bill"]["bill_id"] == bill["bill_id"]
        bills_after_dup = await hub.call_tool("list_recent_bills", {"limit": 10})
        assert len(bills_after_dup["bills"]) == 2
        maggi_after_dup = await hub.call_tool("check_availability", {"product_id": "prod_maggi", "quantity": 1})
        assert maggi_after_dup["current_stock"] == 16

        # =====================================================================
        # TEST 2: Cancellation
        # =====================================================================
        init_db(reset=True)
        agent.reset_state()
        await agent.handle_message("9876543210", "2 Maggi, ek doodh")
        r_cancel = await agent.handle_message("9876543210", "Cancel")
        assert r_cancel.get("cart_cancelled") is True
        bills_cancel = await hub.call_tool("list_recent_bills", {"limit": 10})
        assert len(bills_cancel["bills"]) == 1

        # =====================================================================
        # TEST 3: Changed Stock Between Quote and Confirmation
        # =====================================================================
        init_db(reset=True)
        agent.reset_state()
        r_quote = await agent.handle_message("9876543210", "3 Amul Taaza")
        assert r_quote.get("quote")
        # Simulate another customer buying 2 Amul Taaza (4 -> 2 left, so 3 requested fails!)
        await hub.call_tool("update_inventory", {"product_id": "prod_doodh_amul", "delta": -2})
        r_changed = await agent.handle_message("9876543210", "Confirm")
        assert "available: 2" in r_changed["reply"]
        assert not r_changed.get("bill")
        # No bill created
        bills_changed = await hub.call_tool("list_recent_bills", {"limit": 10})
        assert len(bills_changed["bills"]) == 1

        # =====================================================================
        # TEST 4: Billing MCP Duplicate Product Aggregation & Invalid Quantity
        # =====================================================================
        calc_dup = await hub.call_tool(
            "calculate_bill",
            {"items": [{"product_id": "prod_maggi", "qty": 2}, {"product_id": "prod_maggi", "qty": 1}]},
        )
        assert calc_dup["valid"] is True
        assert len(calc_dup["items"]) == 1
        assert calc_dup["items"][0]["qty"] == 3
        assert calc_dup["total_paise"] == 4200

        calc_bad = await hub.call_tool(
            "calculate_bill",
            {"items": [{"product_id": "prod_maggi", "qty": 0}]},
        )
        assert calc_bad["valid"] is False

        print("ALL ACCEPTANCE & REGRESSION TESTS PASSED!")
    finally:
        await hub.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        os.environ["KIRANA_DB_PATH"] = str(Path(directory) / "demo.db")
        asyncio.run(run_all_tests())
