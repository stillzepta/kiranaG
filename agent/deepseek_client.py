"""Multi-provider AI language layer (Groq, Gemini, OpenRouter, DeepSeek, OpenAI); MCP remains authoritative."""

from __future__ import annotations

import json
import os
from typing import Any

import httpx


class DeepSeekClient:
    """OpenAI-compatible LLM client supporting Groq, Gemini, OpenRouter, DeepSeek, and OpenAI."""

    def __init__(self) -> None:
        self.provider = "none"
        self.api_key = ""
        self.base_url = ""
        self.model = ""
        self.timeout = float(os.getenv("LLM_TIMEOUT_SECONDS", os.getenv("DEEPSEEK_TIMEOUT_SECONDS", "8")))
        self._configure()

    def _configure(self) -> None:
        llm_key = os.getenv("LLM_API_KEY", "").strip()
        groq_key = os.getenv("GROQ_API_KEY", "").strip()
        gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
        openrouter_key = os.getenv("OPENROUTER_API_KEY", "").strip()
        deepseek_key = os.getenv("DEEPSEEK_API_KEY", "").strip()
        openai_key = os.getenv("OPENAI_API_KEY", "").strip()

        if llm_key:
            self.provider = "custom"
            self.api_key = llm_key
            self.base_url = os.getenv("LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/")
            self.model = os.getenv("LLM_MODEL", "gpt-4o-mini")
        elif groq_key:
            self.provider = "groq"
            self.api_key = groq_key
            self.base_url = "https://api.groq.com/openai/v1"
            self.model = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile")
        elif gemini_key:
            self.provider = "gemini"
            self.api_key = gemini_key
            self.base_url = "https://generativelanguage.googleapis.com/v1beta/openai"
            self.model = os.getenv("GEMINI_MODEL", "gemini-2.0-flash")
        elif openrouter_key:
            self.provider = "openrouter"
            self.api_key = openrouter_key
            self.base_url = "https://openrouter.ai/api/v1"
            self.model = os.getenv("OPENROUTER_MODEL", "meta-llama/llama-3.3-70b-instruct:free")
        elif deepseek_key:
            self.provider = "deepseek"
            self.api_key = deepseek_key
            self.base_url = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/")
            self.model = os.getenv("DEEPSEEK_MODEL", "deepseek-chat")
        elif openai_key:
            self.provider = "openai"
            self.api_key = openai_key
            self.base_url = "https://api.openai.com/v1"
            self.model = os.getenv("OPENAI_MODEL", "gpt-4o-mini")

    @property
    def enabled(self) -> bool:
        return bool(self.api_key)

    async def parse_order(self, text: str, catalog_names: list[str] | None = None) -> dict[str, Any] | None:
        if not self.enabled:
            return None
        catalog_hint = ", ".join(catalog_names[:20]) if catalog_names else ""
        payload = {
            "model": self.model,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "You are an NLU parser for an Indian kirana store WhatsApp bot (Hinglish & English). "
                        "Parse the customer's message into JSON ONLY: "
                        '{"intent": "order"|"availability_check"|"confirm"|"cancel"|"cart"|"suggestions"|"chitchat"|"unknown", '
                        '"items": [{"raw": str, "query": str, "quantity": int, "is_memory_ref": bool}], '
                        '"reply": str (only for chitchat, warm 1-2 line Hinglish kirana uncle reply)}. '
                        "Rules: If user asks 'hai kya', 'available hai', 'milega kya' -> intent='availability_check'. "
                        "If user wants to buy/add items -> intent='order'. Fix obvious spelling typos (e.g. 'brirannia'->'britannia') "
                        "only if it matches a real product; NEVER map unrelated items like 'chocolate' to 'Coca-Cola'. "
                        "Never invent prices, stock, or totals. "
                        + (f"Store products: {catalog_hint}" if catalog_hint else "")
                    ),
                },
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
