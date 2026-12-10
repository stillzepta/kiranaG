"""Optional DeepSeek language layer; MCP remains authoritative for store state."""
from __future__ import annotations

import json
import os
from typing import Any

import httpx


class DeepSeekClient:
    def __init__(self) -> None:
        self.api_key = os.getenv("DEEPSEEK_API_KEY", "").strip()
        self.base_url = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/")
        self.model = os.getenv("DEEPSEEK_MODEL", "deepseek-chat")
        self.timeout = float(os.getenv("DEEPSEEK_TIMEOUT_SECONDS", "8"))

    @property
    def enabled(self) -> bool:
        return bool(self.api_key)

    async def parse_order(self, text: str) -> dict[str, Any] | None:
        if not self.enabled:
            return None
        payload = {
            "model": self.model,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": (
                    "Parse a kirana customer message into JSON. Return only {intent,items}. "
                    "items is an array of {raw,query,quantity,is_memory_ref}. Never invent product IDs, prices, stock, or totals. "
                    "Use intent order, confirm, cancel, cart, or unknown. Hinglish and misspellings are allowed."
                )},
                {"role": "user", "content": text},
            ],
        }
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.post(
                    f"{self.base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    json=payload,
                )
                response.raise_for_status()
                content = response.json()["choices"][0]["message"]["content"]
                result = json.loads(content)
                return result if isinstance(result, dict) else None
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError, json.JSONDecodeError):
            return None
