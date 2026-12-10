"""MCPHub: Real MCP stdio client connecting to all 4 Kirana Store MCP servers (with serverless fallback)."""

from __future__ import annotations

import asyncio
import importlib
import inspect
import json
import os
import sys
import time
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any, Callable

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

SERVER_MODULES = {
    "inventory": "mcp_servers.inventory_server",
    "billing": "mcp_servers.billing_server",
    "customer_memory": "mcp_servers.customer_memory_server",
    "supplier": "mcp_servers.supplier_server",
}


class MCPHub:
    """Manages stdio connections to the 4 Kirana MCP servers and routes tool calls."""

    def __init__(self) -> None:
        self._stack = AsyncExitStack()
        self._lock = asyncio.Lock()
        self.sessions: dict[str, ClientSession] = {}
        self._local_tools: dict[str, Callable[..., Any]] = {}
        self.tool_to_server: dict[str, str] = {}
        self.tools_metadata: list[dict[str, Any]] = []
        self.connected = False
        self.mode = "disconnected"

    async def connect(self) -> None:
        async with self._lock:
            if self.connected:
                return
            if os.environ.get("VERCEL") or os.environ.get("KIRANA_INPROCESS_MCP"):
                self._connect_inprocess()
                self.mode = "inprocess"
                self.connected = True
                return
            try:
                await self._connect_stdio()
                self.mode = "stdio"
                self.connected = True
            except BaseException:
                try:
                    await self._stack.aclose()
                except BaseException:
                    pass
                self._stack = AsyncExitStack()
                self.sessions.clear()
                self.tool_to_server.clear()
                self.tools_metadata.clear()
                self._connect_inprocess()
                self.mode = "inprocess"
                self.connected = True

    async def _connect_stdio(self) -> None:
        python_exe = sys.executable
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

    def _connect_inprocess(self) -> None:
        for server_name, mod_name in SERVER_MODULES.items():
            mod = importlib.import_module(mod_name)
            mcp_obj = getattr(mod, "mcp")
            tool_mgr = getattr(mcp_obj, "_tool_manager", None)
            tools_dict = getattr(tool_mgr, "_tools", {}) if tool_mgr else {}
            if tools_dict:
                for tname, tobj in tools_dict.items():
                    fn = getattr(tobj, "fn", None)
                    if callable(fn):
                        self._local_tools[tname] = fn
                        self.tool_to_server[tname] = server_name
                        self.tools_metadata.append(
                            {
                                "server": server_name,
                                "name": tname,
                                "description": getattr(tobj, "description", "") or "",
                            }
                        )
            else:
                for attr_name, fn in inspect.getmembers(mod, inspect.isfunction):
                    if attr_name.startswith("_") or fn.__module__ != mod_name:
                        continue
                    self._local_tools[attr_name] = fn
                    self.tool_to_server[attr_name] = server_name
                    self.tools_metadata.append(
                        {
                            "server": server_name,
                            "name": attr_name,
                            "description": inspect.getdoc(fn) or "",
                        }
                    )

    async def close(self) -> None:
        await self._stack.aclose()
        self.sessions.clear()
        self._local_tools.clear()
        self.tool_to_server.clear()
        self.tools_metadata.clear()
        self.connected = False
        self.mode = "disconnected"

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

        args = arguments or {}
        t0 = time.perf_counter()

        if self.mode == "inprocess" or server_name not in self.sessions:
            fn = self._local_tools[tool_name]
            res = fn(**args)
            if inspect.isawaitable(res):
                res = await res
            parsed = res if isinstance(res, dict) else {"data": res}
        else:
            session = self.sessions[server_name]
            result = await session.call_tool(tool_name, args)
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

        elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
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
