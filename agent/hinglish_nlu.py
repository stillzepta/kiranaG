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
    "hi",
    "hello",
    "hey",
    "namaste",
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
    "hai kya",
    "h kya",
    "available hai kya",
    "available hai",
    "stock mein hai",
    "milega kya",
    "mil jayega",
    "milega",
    "do you have",
    "is there",
    "have you got",
)

AVAILABILITY_MARKERS = (
    "hai kya",
    "h kya",
    "available hai",
    "stock mein",
    "milega",
    "mil jayega",
    "do you have",
    "is there",
    "have you got",
)

UNIT_WORDS = (
    "packet",
    "packets",
    "pack",
    "packs",
    "kg",
    "kilo",
    "litre",
    "liter",
    "bottle",
    "bottles",
    "loaf",
    "loaves",
    "piece",
    "pieces",
    "pcs",
    "x",
)


@dataclass
class ParsedItem:
    raw: str
    query: str
    quantity: int = 1
    is_memory_ref: bool = False
    product_id: str | None = None


FALLBACK_RECIPES: dict[str, tuple[str, list[str]]] = {
    "momo": ("Veg Momo", ["maida", "veggies", "ginger garlic paste", "soy sauce", "cooking oil", "salt"]),
    "momos": ("Veg Momo", ["maida", "veggies", "ginger garlic paste", "soy sauce", "cooking oil", "salt"]),
    "biryani": ("Biryani", ["basmati rice", "biryani masala", "veggies", "dahi", "ginger garlic paste", "cooking oil", "butter", "salt"]),
    "biriyani": ("Biryani", ["basmati rice", "biryani masala", "veggies", "dahi", "ginger garlic paste", "cooking oil", "butter", "salt"]),
    "chai": ("Masala Chai", ["chai", "doodh", "cheeni"]),
}

RECIPE_MARKERS = (
    "want to make",
    "wanna make",
    "like to make",
    "how to make",
    "banana hai",
    "banani hai",
    "banane ke liye",
    "banane ka",
    "recipe",
    "ingredients for",
    "ingredients to make",
    "kya kya lagega",
    "kya saman chahiye",
)


@dataclass
class ParsedIntent:
    intent: str
    items: list[ParsedItem] = field(default_factory=list)
    raw_text: str = ""
    dish: str = ""


def parse_message(
    text: str,
    has_unresolved: bool = False,
    awaiting_confirmation: bool = False,
    has_last_checkout: bool = False,
) -> ParsedIntent:
    raw = text.strip()
    lower = raw.lower()

    # 1. Explicit cart cancellation
    if any(p in lower for p in ("cancel", "poora order rehne", "order cancel", "mat bhejo")):
        return ParsedIntent(intent="cancel_cart", raw_text=raw)

    # 2. Skip current unresolved item
    if has_unresolved and any(
        p in lower for p in ("skip", "chhodo", "chodo", "rehne do", "mat dalo", "nahi chahiye")
    ):
        return ParsedIntent(intent="skip_item", raw_text=raw)

    # 3. Resolve pending substitute or ambiguous item
    if has_unresolved:
        return ParsedIntent(intent="resolve_option", raw_text=raw)

    # 4. Explicit confirmation when quote is ready (or duplicate confirm replay)
    if awaiting_confirmation or has_last_checkout:
        if any(
            w in lower
            for w in (
                "confirm",
                "haan",
                "han",
                "ha",
                "ok",
                "okay",
                "theek",
                "thik",
                "pack kar",
                "pack",
                "yes",
                "done",
                "bhej do",
            )
        ):
            return ParsedIntent(intent="confirm_order", raw_text=raw)
        if awaiting_confirmation and "rehne do" in lower:
            return ParsedIntent(intent="cancel_cart", raw_text=raw)

    # 5. Storekeeper / Owner intents
    if any(p in lower for p in ("low stock", "kya kam hai", "stock alert", "khatam ho", "inventory check")):
        return ParsedIntent(intent="low_stock_check", raw_text=raw)

    if any(p in lower for p in ("reorder", "supplier ko", "mangwa", "order bhej")):
        return ParsedIntent(intent="supplier_reorder", raw_text=raw)

    # 6. Greeting only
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

    # 6b. Dish / recipe request fallback (DeepSeek handles arbitrary dishes when enabled)
    if any(m in lower for m in RECIPE_MARKERS):
        for key, (dish_name, ing_queries) in FALLBACK_RECIPES.items():
            if re.search(rf"\b{re.escape(key)}\b", lower):
                return ParsedIntent(
                    intent="recipe",
                    dish=dish_name,
                    items=[ParsedItem(raw=q, query=q, quantity=1) for q in ing_queries],
                    raw_text=raw,
                )

    # 7. Availability question vs Order
    is_avail_q = any(m in lower for m in AVAILABILITY_MARKERS) or (
        raw.endswith("?") and not any(w in lower for w in ("de do", "dedo", "pack", "bhej do", "chahiye"))
    )
    items = extract_order_items(raw)
    if items:
        return ParsedIntent(
            intent="availability_check" if is_avail_q else "order",
            items=items,
            raw_text=raw,
        )

    return ParsedIntent(intent="unknown", raw_text=raw)


def extract_order_items(text: str) -> list[ParsedItem]:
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

    for filler in sorted(FILLER_PHRASES, key=len, reverse=True):
        lower = re.sub(rf"\b{re.escape(filler)}\b", " ", lower)
    lower = re.sub(r"\s+", " ", lower).strip()

    if not lower:
        return None

    is_memory_ref = any(m in lower for m in MEMORY_MARKERS)

    qty = 1
    digit_match = re.match(r"^(-?\d+)\s*(?:x\b)?\s*(.*)$", lower)
    if digit_match:
        qty = int(digit_match.group(1))
        lower = digit_match.group(2).strip()
    else:
        tokens = lower.split()
        if tokens and tokens[0] in HINGLISH_NUMBERS:
            qty = HINGLISH_NUMBERS[tokens[0]]
            lower = " ".join(tokens[1:]).strip()

    tokens = lower.split()
    while tokens and tokens[0] in UNIT_WORDS:
        tokens.pop(0)
    query = " ".join(tokens).strip()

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
