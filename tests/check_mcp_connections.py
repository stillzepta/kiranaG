"""Verify configured servers over MCP without invoking store write tools."""
import asyncio
import json
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
READ_CHECKS = {
    "kirana-inventory": ("search_product", {"query": "maggi"}),
    "kirana-billing": ("list_recent_bills", {"limit": 1}),
    "kirana-customer-memory": ("get_customer_profile", {"identifier": "9876543210"}),
    "kirana-supplier": ("list_reorder_drafts", {}),
}


async def main():
    config = json.loads((ROOT / "mcp_config.json").read_text())
    for name, server in config["mcpServers"].items():
        params = StdioServerParameters(**server, cwd=str(ROOT))
        async with asyncio.timeout(30):
            async with stdio_client(params) as (reader, writer):
                async with ClientSession(reader, writer) as session:
                    await session.initialize()
                    result = await session.list_tools()
                    assert result.tools, f"{name} exposed no tools"
                    print(json.dumps({"server": name, "tools": [tool.model_dump(mode="json") for tool in result.tools]}), flush=True)
                    tool, arguments = READ_CHECKS[name]
                    response = await session.call_tool(tool, arguments)
                    assert not response.is_error, response
                    print(json.dumps({"server": name, "tool": tool, "arguments": arguments, "result": response.model_dump(mode="json")}), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
