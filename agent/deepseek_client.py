"""Multi-provider AI language layer (Sarvam AI, Groq, Gemini, OpenRouter, DeepSeek, OpenAI); MCP remains authoritative."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

import httpx

SKILL_PATH = Path(__file__).resolve().parent / "SKILL.md"
_FALLBACK_SYSTEM_PROMPT = (
    "You are Kirana Uncle, an Indian kirana store assistant (Hinglish & English). "
    "Return ONLY valid JSON: "
    '{"intent":"order|availability_check|recipe|recommend|repeat_order|confirm|cancel|cart|suggestions|chitchat|unknown",'
    '"dish":str,"items":[{"raw":str,"query":str,"quantity":int,"is_memory_ref":bool}],"reply":str}. '
    "Use [CUSTOMER MEMORY] to remember past_orders and recommend next orders (intent='recommend') or repeat them (intent='repeat_order'). "
    "For dish/recipe requests ('make momo', 'biryani banana hai'), use intent='recipe', set dish, and list ingredients in items. "
    "Preserve exact store product names when given; normalize typos/Devanagari; never invent prices, stock, or fake past orders."
)


def _load_system_prompt() -> str:
    try:
        text = SKILL_PATH.read_text(encoding="utf-8").strip()
        if text:
            return text
    except OSError:
        pass
    return _FALLBACK_SYSTEM_PROMPT


class DeepSeekClient:
    """OpenAI-compatible LLM client supporting Sarvam AI, Groq, Gemini, OpenRouter, DeepSeek, and OpenAI."""

    def __init__(self) -> None:
        self.provider = "none"
        self.api_key = ""
        self.base_url = ""
        self.model = ""
        self.timeout = float(os.getenv("LLM_TIMEOUT_SECONDS", os.getenv("DEEPSEEK_TIMEOUT_SECONDS", "12")))
        self.system_prompt = _load_system_prompt()
        self._configure()

    def _configure(self) -> None:
        sarvam_key = os.getenv("SARVAM_API_KEY", "").strip()
        llm_key = os.getenv("LLM_API_KEY", "").strip()
        groq_key = os.getenv("GROQ_API_KEY", "").strip()
        gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
        openrouter_key = os.getenv("OPENROUTER_API_KEY", "").strip()
        deepseek_key = os.getenv("DEEPSEEK_API_KEY", "").strip()
        openai_key = os.getenv("OPENAI_API_KEY", "").strip()

        if sarvam_key:
            self.provider = "sarvam"
            self.api_key = sarvam_key
            self.base_url = os.getenv("SARVAM_BASE_URL", "https://api.sarvam.ai/v1").rstrip("/")
            self.model = os.getenv("SARVAM_MODEL", "sarvam-105b-conversations")
        elif llm_key:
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

    def _headers(self) -> dict[str, str]:
        if self.provider == "sarvam":
            return {
                "api-subscription-key": self.api_key,
                "Content-Type": "application/json",
            }
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

    async def parse_order(
        self,
        text: str,
        catalog_names: list[str] | None = None,
        customer_memory: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        if not self.enabled:
            return None
        catalog_hint = ", ".join(catalog_names) if catalog_names else ""
        sections = [self.system_prompt]
        if customer_memory:
            sections.append(
                "[CUSTOMER MEMORY]\n" + json.dumps(customer_memory, ensure_ascii=False)
            )
        if catalog_hint:
            sections.append(f"Store catalog: {catalog_hint}")
        system_content = "\n\n".join(sections)
        payload: dict[str, Any] = {
            "model": self.model,
            "temperature": 0,
            "max_tokens": 600,
            "messages": [
                {"role": "system", "content": system_content},
                {"role": "user", "content": text},
            ],
        }
        if self.provider != "sarvam":
            payload["response_format"] = {"type": "json_object"}
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.post(
                    f"{self.base_url}/chat/completions",
                    headers=self._headers(),
                    json=payload,
                )
                response.raise_for_status()
                content = response.json()["choices"][0]["message"]["content"] or ""
                match = re.search(r"\{.*\}", content, flags=re.DOTALL)
                if not match:
                    return None
                result = json.loads(match.group(0))
                return result if isinstance(result, dict) else None
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError, json.JSONDecodeError):
            return None
