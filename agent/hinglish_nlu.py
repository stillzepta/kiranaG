"""Hinglish & casual conversation NLU for Kirana Store orders."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

HINGLISH_NUMBERS = {
    "ek": 1,
    "ik": 1,
    "one": 1,
    "a": 1,
    "aadha": 1,
    "half": 1,
    "do": 2,
    "two": 2,
    "teen": 3,
    "three": 3,
    "chaar": 4,
    "char": 4,
    "four": 4,
    "paanch": 5,
    "panch": 5,
    "five": 5,
    "che": 6,
    "chhe": 6,
    "six": 6,
    "saat": 7,
    "seven": 7,
    "aath": 8,
    "eight": 8,
    "nau": 9,
    "nine": 9,
    "das": 10,
    "ten": 10,
}

MEMORY_MARKERS = (
    "pichli baar",
    "pichle baar",
    "last time",
    "woh wala",
    "wo wala",
    "vo wala",
    "jo liya tha",
    "jo liye the",
    "usual",
    "same",
    "regular",
    "har baar",
)

FILLER_PHRASES = (
    "bhaiya",
    "bhai",
    "uncle",
    "ji",
    "please",
    "pls",
    "zara",
    "ek kaam karo",
    "chahiye",
    "de do",
    "dedo",
    "bhej do",
    "bhejdo",
    "pack kar do",
    "pack kardo",
    "dena",
    "lena hai",
    "le aana",
    "kar do",
    "batao",
)

UNIT_WORDS = ("packet", "packets", "pack", "packs", "kg", "kilo", "litre", "liter", "bottle", "bottles", "loaf", "loaves", "piece", "pieces", "pcs", "x")


@dataclass
class ParsedItem:
    raw: str
    query: str
    quantity: int = 1
    is_memory_ref: bool = False
    product_id: str | None = None


@dataclass
class ParsedIntent:
    intent: str  # order, confirm_substitute, low_stock_check, supplier_reorder, history_check, greeting, unknown
    items: list[ParsedItem] = field(default_factory=list)
    raw_text: str = ""
    skip_substitute: bool = False


def parse_message(text: str, has_pending_substitute: bool = False) -> ParsedIntent:
    raw = text.strip()
    lower = raw.lower()

    # 1. Handle pending substitute confirmation first
    if has_pending_substitute:
        if any(w in lower for w in ("cancel", "rehne do", "mat dalo", "nahi chahiye", "skip", "no biscuit")):
            return ParsedIntent(intent="confirm_substitute", raw_text=raw, skip_substitute=True)
        # If user says "haan", "ok", "de do", "chalega", or names a biscuit/substitute
        if any(
            w in lower
            for w in (
                "haan",
                "han",
                "ha",
                "ok",
                "okay",
                "theek",
                "thik",
                "chalega",
                "de do",
                "dedo",
                "pack",
                "yes",
                "mom",
                "parle",
                "marie",
                "yippee",
                "mother dairy",
            )
        ):
            return ParsedIntent(intent="confirm_substitute", raw_text=raw)

    # 2. Storekeeper / Owner intents
    if any(p in lower for p in ("low stock", "kya kam hai", "stock alert", "khatam ho", "inventory check")):
        return ParsedIntent(intent="low_stock_check", raw_text=raw)

    if any(p in lower for p in ("reorder", "supplier ko", "mangwa", "order bhej")):
        return ParsedIntent(intent="supplier_reorder", raw_text=raw)

    # 3. Greeting only
    cleaned_for_greet = re.sub(r"[^a-z\s]", "", lower).strip()
    if cleaned_for_greet in ("hi", "hello", "namaste", "hey", "bhaiya", "namaste bhaiya", "hi bhaiya"):
        return ParsedIntent(intent="greeting", raw_text=raw)

    if any(p in lower for p in ("suggest", "recommend", "kya suggest", "kya recommend")):
        return ParsedIntent(intent="suggestions", raw_text=raw)

    # 4. History check (only if not ordering items)
    if any(p in lower for p in ("history", "pichla bill", "last bill", "mera bill")) and not any(
        c in lower for c in (",", " aur ", "chahiye", "de do", "maggi", "doodh")
    ):
        return ParsedIntent(intent="history_check", raw_text=raw)

    # 5. Parse casual Hinglish order
    items = extract_order_items(raw)
    if items:
        return ParsedIntent(intent="order", items=items, raw_text=raw)

    return ParsedIntent(intent="unknown", raw_text=raw)


def extract_order_items(text: str) -> list[ParsedItem]:
    # Normalize separators
    norm = re.sub(r"[.!?;]+", ",", text.strip())
    norm = re.sub(r"\s+(?:aur|and|&|\+)\s+", ",", norm, flags=re.IGNORECASE)
    chunks = [c.strip() for c in norm.split(",") if c.strip()]

    items: list[ParsedItem] = []
    for chunk in chunks:
        parsed = _parse_chunk(chunk)
        if parsed:
            items.append(parsed)
    return items


def _parse_chunk(chunk: str) -> ParsedItem | None:
    lower = chunk.lower().strip()

    # Strip leading greetings/fillers
    for filler in sorted(FILLER_PHRASES, key=len, reverse=True):
        lower = re.sub(rf"\b{re.escape(filler)}\b", " ", lower)
    lower = re.sub(r"\s+", " ", lower).strip()

    if not lower:
        return None

    is_memory_ref = any(m in lower for m in MEMORY_MARKERS)

    # Extract quantity
    qty = 1
    digit_match = re.match(r"^(\d+)\s*(?:x\b)?\s*(.*)$", lower)
    if digit_match:
        qty = max(1, int(digit_match.group(1)))
        lower = digit_match.group(2).strip()
    else:
        tokens = lower.split()
        if tokens and tokens[0] in HINGLISH_NUMBERS:
            qty = HINGLISH_NUMBERS[tokens[0]]
            lower = " ".join(tokens[1:]).strip()

    # Strip leading unit words (e.g. "2 packet maggi" -> "maggi")
    tokens = lower.split()
    while tokens and tokens[0] in UNIT_WORDS:
        tokens.pop(0)
    query = " ".join(tokens).strip()

    # If it's a memory ref like "woh wala biscuit jo pichli baar liya tha", extract core hint
    if is_memory_ref:
        # Keep the meaningful noun if present (e.g., biscuit, doodh, chai)
        for noun in ("biscuit", "biskut", "cookies", "doodh", "milk", "maggi", "noodles", "chai", "tea", "atta", "butter"):
            if noun in lower:
                query = noun
                break
        if not query:
            query = lower

    if not query:
        return None

    return ParsedItem(raw=chunk, query=query, quantity=qty, is_memory_ref=is_memory_ref)
