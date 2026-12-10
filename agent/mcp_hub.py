"""MCPHub: Real MCP stdio client connecting to all 4 Kirana Store MCP servers."""

from __future__ import annotations

import json
import os
import sys
import time
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from db.store_db import get_db_path

ROOT_DIR = Path(__file__).resolve().parent.parent

SERVER_SCRIPTS = {
    "inventory": ROOT_DIR / "mcp_servers" / "inventory_server.py",
    "billing": ROOT_DIR / "mcp_servers" / "billing_server.py",
    "customer_memory": ROOT_DIR / "mcp_servers" / "customer_memory_server.py",
    "supplier": ROOT_DIR / "mcp_servers" / "supplier_server.py",
}


class MCPHub:
    """Manages stdio connections to the 4 Kirana MCP servers and routes tool calls."""

    def __init__(self) -> None:
        self._stack = AsyncExitStack()
        self.sessions: dict[str, ClientSession] = {}
        self.tool_to_server: dict[str, str] = {}
        self.tools_metadata: list[dict[str, Any]] = []
        self.connected = False

    async def connect(self) -> None:
        if self.connected:
            return
        python_exe = sys.executable
        existing_pp = os.environ.get("PYTHONPATH", "")
        pythonpath = f"{ROOT_DIR}{os.pathsep}{existing_pp}" if existing_pp else str(ROOT_DIR)
        env = {
            **os.environ,
            "PYTHONPATH": os.pathsep.join([str(ROOT_DIR), *sys.path]),
            "KIRANA_DB_PATH": str(Path(get_db_path()).resolve()),
        }
        for server_name, script_path in SERVER_SCRIPTS.items():
            params = StdioServerParameters(
                command=python_exe,
                args=[str(script_path)],
                env=env,
            )
            read_stream, write_stream = await self._stack.enter_async_context(
                stdio_client(params)
            )
            session = await self._stack.enter_async_context(
                ClientSession(read_stream, write_stream)
            )
            await session.initialize()
            self.sessions[server_name] = session

            tools_resp = await session.list_tools()
            for tool in tools_resp.tools:
                self.tool_to_server[tool.name] = server_name
                self.tools_metadata.append(
                    {
                        "server": server_name,
                        "name": tool.name,
                        "description": tool.description or "",
                    }
                )
        self.connected = True

    async def close(self) -> None:
        await self._stack.aclose()
        self.sessions.clear()
        self.tool_to_server.clear()
        self.tools_metadata.clear()
        self.connected = False

    async def call_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
        trace: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        if not self.connected:
            await self.connect()

        server_name = self.tool_to_server.get(tool_name)
        if not server_name:
            raise ValueError(f"Unknown MCP tool: {tool_name}")

        session = self.sessions[server_name]
        args = arguments or {}
        t0 = time.perf_counter()
        result = await session.call_tool(tool_name, args)
        elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)

        parsed: Any = None
        if result.content:
            texts = [getattr(c, "text", "") for c in result.content if getattr(c, "text", None)]
            joined = "\n".join(texts).strip()
            try:
                parsed = json.loads(joined)
            except json.JSONDecodeError:
                parsed = {"raw": joined}
        else:
            parsed = {}

        if trace is not None:
            trace.append(
                {
                    "server": server_name,
                    "tool": tool_name,
                    "arguments": args,
                    "duration_ms": elapsed_ms,
                    "result": parsed,
                }
            )
        return parsed if isinstance(parsed, dict) else {"data": parsed}
