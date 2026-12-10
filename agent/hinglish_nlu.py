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
    "kitne ka hai",
    "kitne ki hai",
    "kitne ka",
    "kitne ki",
    "kya price hai",
    "price kya hai",
    "kya rate hai",
    "rate kya hai",
    "how much is",
    "how much",
    "price",
    "rate",
    "daam",
    "bhaav",
    "kitna bacha",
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
    "kitne ka",
    "kitne ki",
    "price",
    "rate",
    "daam",
    "bhaav",
    "how much",
    "kitna bacha",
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


# Deterministic recipe book: works even when no AI provider is configured.
# Ingredient queries prefer names/aliases that exist in the store catalog.
FALLBACK_RECIPES: dict[str, tuple[str, list[str]]] = {
    # Breakfast / South Indian
    "masala dosa": ("Masala Dosa", ["rice", "urad dal", "salt", "oil", "potato", "onion", "curry leaves"]),
    "dosa": ("Dosa", ["rice", "urad dal", "salt", "oil", "coconut", "chana dal", "curry leaves"]),
    "idli": ("Idli", ["rice", "urad dal", "salt", "oil"]),
    "poha": ("Poha", ["poha", "onion", "tomato", "oil", "salt", "peanuts", "curry leaves"]),
    "pohe": ("Poha", ["poha", "onion", "tomato", "oil", "salt", "peanuts", "curry leaves"]),
    "upma": ("Upma", ["rava", "onion", "tomato", "oil", "salt", "curry leaves", "peanuts"]),
    # North Indian / mains
    "paneer butter masala": ("Paneer Butter Masala", ["paneer", "butter", "doodh", "onion", "tomato", "ginger garlic paste", "oil", "salt", "garam masala"]),
    "paneer masala": ("Paneer Butter Masala", ["paneer", "butter", "doodh", "onion", "tomato", "ginger garlic paste", "oil", "salt", "garam masala"]),
    "paneer": ("Paneer Butter Masala", ["paneer", "butter", "doodh", "onion", "tomato", "ginger garlic paste", "oil", "salt", "garam masala"]),
    "aloo paratha": ("Aloo Paratha", ["atta", "potato", "oil", "salt", "butter"]),
    "paratha": ("Aloo Paratha", ["atta", "potato", "oil", "salt", "butter"]),
    "rajma": ("Rajma", ["rajma", "onion", "tomato", "oil", "salt", "garam masala"]),
    "chole": ("Chole", ["chole", "onion", "tomato", "oil", "salt", "garam masala"]),
    "chana masala": ("Chole", ["chole", "onion", "tomato", "oil", "salt", "garam masala"]),
    "dal fry": ("Dal Fry", ["dal", "onion", "tomato", "oil", "salt", "turmeric", "garam masala"]),
    "dal": ("Dal Fry", ["dal", "onion", "tomato", "oil", "salt", "turmeric", "garam masala"]),
    "khichdi": ("Khichdi", ["rice", "dal", "veggies", "oil", "salt", "turmeric"]),
    "pulao": ("Pulao", ["rice", "veggies", "oil", "salt", "garam masala"]),
    "fried rice": ("Fried Rice", ["rice", "onion", "tomato", "oil", "salt", "soy sauce", "ginger garlic paste"]),
    "biryani": ("Biryani", ["basmati rice", "biryani masala", "veggies", "dahi", "ginger garlic paste", "cooking oil", "butter", "salt"]),
    "biriyani": ("Biryani", ["basmati rice", "biryani masala", "veggies", "dahi", "ginger garlic paste", "cooking oil", "butter", "salt"]),
    # Snacks / fast food
    "momo": ("Veg Momo", ["maida", "veggies", "ginger garlic paste", "soy sauce", "cooking oil", "salt"]),
    "momos": ("Veg Momo", ["maida", "veggies", "ginger garlic paste", "soy sauce", "cooking oil", "salt"]),
    "sandwich": ("Veg Sandwich", ["bread", "butter", "onion", "tomato", "salt"]),
    "omelette": ("Omelette", ["eggs", "onion", "tomato", "oil", "salt"]),
    "omelet": ("Omelette", ["eggs", "onion", "tomato", "oil", "salt"]),
    "pasta": ("Pasta", ["pasta", "onion", "tomato", "oil", "salt", "cheese", "garlic"]),
    "pizza": ("Pizza", ["maida", "onion", "tomato", "oil", "salt", "cheese"]),
    "burger": ("Burger", ["bread", "potato", "onion", "tomato", "oil", "salt"]),
    "soup": ("Veg Soup", ["veggies", "salt", "pepper", "cornflour"]),
    # Drinks / sweets
    "chai": ("Masala Chai", ["chai", "doodh", "cheeni"]),
    "tea": ("Masala Chai", ["chai", "doodh", "cheeni"]),
    "coffee": ("Coffee", ["coffee", "doodh", "cheeni"]),
    "kheer": ("Kheer", ["doodh", "rice", "cheeni", "dry fruits"]),
    "halwa": ("Halwa", ["atta", "ghee", "cheeni", "dry fruits"]),
    "cake": ("Cake", ["maida", "cheeni", "butter", "doodh", "eggs"]),
}

HINDI_RECIPE_MARKERS = ("रेसिपी", "रेसिपि", "विधि", "कैसे बन", "क्या लगेगा")
DOSA_SPOKEN_NAMES = re.compile(
    r"(?<![\w\u0900-\u097f])(?:डोसा|दोसा|डोसे|दोसे|dosai)(?![\w\u0900-\u097f])"
)

RECIPE_MARKERS = (
    *HINDI_RECIPE_MARKERS,
    "बनाने के लिए",
    "बनाना है",
    "want to make",
    "wanna make",
    "like to make",
    "how to make",
    "how do i make",
    "want to cook",
    "wanna cook",
    "how to cook",
    "how do i cook",
    "make a",
    "make some",
    "make me",
    "making",
    "cook",
    "cooking",
    "banana hai",
    "banani hai",
    "banane ke liye",
    "banane ka",
    "kaise banaye",
    "kaise banate",
    "kaise banaiye",
    "kaise banaen",
    "recipe",
    "recipe for",
    "ingredients for",
    "ingredients to make",
    "ingredients of",
    "kya kya lagega",
    "kya saman chahiye",
)

# Only these clearly ask for a recipe. Ambiguous phrases like "2 maggi banana hai"
# are treated as orders when the dish is not in the built-in recipe book.
STRONG_RECIPE_MARKERS = (
    *HINDI_RECIPE_MARKERS,
    "want to make",
    "wanna make",
    "like to make",
    "how to make",
    "how do i make",
    "want to cook",
    "wanna cook",
    "how to cook",
    "how do i cook",
    "make a",
    "make some",
    "make me",
    "kaise banaye",
    "kaise banate",
    "kaise banaiye",
    "kaise banaen",
    "recipe",
    "recipe for",
    "ingredients for",
    "ingredients to make",
    "ingredients of",
    "kya kya lagega",
    "kya saman chahiye",
)


def _extract_dish_hint(text: str) -> str:
    """Best-effort dish name for an unmatched recipe request."""
    cleaned = text.lower()
    for marker in sorted(RECIPE_MARKERS, key=len, reverse=True):
        cleaned = cleaned.replace(marker, " ")
    cleaned = re.sub(
        r"\b(i|we|me|mujhe|please|pls|bhaiya|bhai|ji|want|wanna|like|to|make|making|"
        r"cook|cooking|how|do|can|you|tell|some|a|an|the|recipe|ingredients?)\b",
        " ",
        cleaned,
    )
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .,!?-")
    return cleaned[:60]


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
        recipe_text = DOSA_SPOKEN_NAMES.sub("dosa", lower).replace("मसाला dosa", "masala dosa")
        # Longest key first so "masala dosa" wins over "dosa", "paneer butter masala" over "paneer".
        for key in sorted(FALLBACK_RECIPES, key=len, reverse=True):
            if re.search(rf"\b{re.escape(key)}\b", recipe_text):
                dish_name, ing_queries = FALLBACK_RECIPES[key]
                return ParsedIntent(
                    intent="recipe",
                    dish=dish_name,
                    items=[ParsedItem(raw=q, query=q, quantity=1) for q in ing_queries],
                    raw_text=raw,
                )
        # Recipe request for a dish outside the built-in book: keep it as a recipe
        # instead of misreading it as an order for an unavailable product.
        if any(m in lower for m in STRONG_RECIPE_MARKERS):
            return ParsedIntent(
                intent="recipe_unknown",
                dish=_extract_dish_hint(raw),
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
    words = {"एक": "ek", "दो": "do", "तीन": "teen", "चार": "chaar",
             "मैगी": "maggi", "दूध": "doodh", "नमक": "salt", "बिस्कुट": "biscuit",
             "चाहिए": "chahiye", "और": "aur"}
    norm = re.sub(r"[ऀ-ॣ०-ॿ]+", lambda match: words.get(match[0], match[0]), text.strip())
    norm = re.sub(r"^\s*(?:(?:bhaiya|please|mujhe|i want|i need|give me|add)\s+)+", "", norm, flags=re.IGNORECASE)
    norm = re.sub(r"[!?;।\n]+|(?<!\d)\.|\.(?!\d)", ",", norm)
    norm = re.sub(r"\b(?:aur|and)\b|[+&]", ",", norm, flags=re.IGNORECASE)
    # A new quantity starts the next item in dictated lists without punctuation.
    # Keep pack sizes such as "500 ml" and "1 kg" with their product.
    norm = re.sub(r"(?<=\S)\s+(?=(?:\d+|ek|one|two|teen|three|chaar|four)\s+(?!(?:kg|g|ml|l|litres?|grams?)\b)[^\W\d_])",
                  ",", norm, flags=re.IGNORECASE)
    norm = re.sub(r"(?<!\bde)(?<!\bkar)(?<!\bbhej)(?<=\S)\s+do\s+(?!(?:please|ji)\b)(?=[^\W\d_])", ",do ", norm, flags=re.IGNORECASE)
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
