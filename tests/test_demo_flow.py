"""End-to-end test of all 4 MCP servers and the Judge Live Demo Challenge."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from agent.kirana_agent import KiranaAgent
from agent.mcp_hub import MCPHub
from db.store_db import init_db


async def run_e2e_test() -> None:
    init_db(reset=True)
    hub = MCPHub()
    await hub.connect()

    try:
        assert set(hub.sessions.keys()) == {"inventory", "billing", "customer_memory", "supplier"}
        assert len(hub.tools_metadata) >= 16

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
        print("TURN 1 REPLY:\n", r1["reply"], "\n")
        assert "Good Day" in r1["reply"]
        assert "available nahi" in r1["reply"].lower()
        assert "Mom's Magic" in r1["reply"]
        assert r1.get("pending_substitute")
        tools_1 = {t["tool"] for t in r1["mcp_trace"]}
        assert {"get_or_create_customer", "recall_last_item", "search_product", "check_availability", "suggest_alternatives", "calculate_bill"}.issubset(tools_1)

        # Step 2: Confirm substitute
        r2 = await agent.handle_message("9876543210", "Haan Mom's Magic de do")
        print("TURN 2 REPLY:\n", r2["reply"], "\n")
        assert r2.get("bill")
        assert r2["bill"]["total"] == 76.0  # 2*14 + 28 + 20
        assert len(r2.get("supplier_drafts", [])) >= 1
        tools_2 = {t["tool"] for t in r2["mcp_trace"]}
        assert {"checkout_quote", "get_low_stock_products", "draft_reorder_message"}.issubset(tools_2)

        # Step 3: Verify inventory actually updated
        maggi = await hub.call_tool("check_availability", {"product_id": "prod_maggi", "quantity": 1})
        assert maggi["current_stock"] == 6
        assert maggi["is_low_stock"] is True
        doodh = await hub.call_tool("check_availability", {"product_id": "prod_doodh_amul", "quantity": 1})
        assert doodh["current_stock"] == 3
        assert doodh["is_low_stock"] is True

        # Step 4: Low stock query in Hinglish
        r3 = await agent.handle_message("9876543210", "Bhaiya kya kam hai store mein?")
        assert "Amul Taaza" in r3["reply"]
        assert "Good Day" in r3["reply"]

        print("ALL E2E TESTS PASSED!")
    finally:
        await hub.close()


if __name__ == "__main__":
    asyncio.run(run_e2e_test())
