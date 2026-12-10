"""Terminal CLI chat client for Kirana Store Agent connected to all 4 MCP servers."""

from __future__ import annotations

import asyncio
import sys

from agent.kirana_agent import KiranaAgent
from agent.mcp_hub import MCPHub
from db.store_db import init_db


async def main() -> None:
    init_db()
    hub = MCPHub()
    print("Connecting to 4 Kirana MCP servers (inventory, billing, customer_memory, supplier)...")
    await hub.connect()
    print(f"Connected! Loaded {len(hub.tools_metadata)} MCP tools.\n")

    agent = KiranaAgent(hub)
    customer = sys.argv[1] if len(sys.argv) > 1 else "9876543210"
    print(f"Active customer: {customer} (type 'exit' to quit)\n")

    try:
        while True:
            user_msg = input("Customer > ").strip()
            if not user_msg:
                continue
            if user_msg.lower() in ("exit", "quit"):
                break
            resp = await agent.handle_message(customer, user_msg)
            print(f"\nKirana Uncle > {resp['reply']}\n")
            tools_used = [f"{t['server']}.{t['tool']}" for t in resp.get("mcp_trace", [])]
            print(f"[MCP tools used: {', '.join(tools_used)}]\n")
    finally:
        await hub.close()


if __name__ == "__main__":
    asyncio.run(main())
