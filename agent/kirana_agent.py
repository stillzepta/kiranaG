"""Conversational Kirana agent with persistent carts and MCP-authoritative checkout."""
from __future__ import annotations
import asyncio, json, re, uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from agent.deepseek_client import DeepSeekClient
from agent.hinglish_nlu import ParsedItem, parse_message
from agent.mcp_hub import MCPHub
from db import supabase_sync as sb
from db.store_db import get_connection, init_db

DOSA_METHOD_HI = (
    "डोसा बनाने की विधि\n"
    "1. 2 कप चावल और ½ कप उड़द दाल को धोकर अलग-अलग 4–6 घंटे भिगोएँ।\n"
    "2. थोड़ा पानी डालकर दोनों को अलग पीसें। घोल मिलाकर ढक दें और गरम जगह में 8–12 घंटे खमीर उठने दें।\n"
    "3. नमक मिलाएँ। गरम तवे पर घोल की पतली परत फैलाएँ, किनारों पर थोड़ा तेल डालें और सुनहरा होने तक पकाएँ।"
)
DOSA_METHOD_EN = (
    "How to make dosa\n"
    "1. Rinse and soak 2 cups of rice and ½ cup of urad dal separately for 4–6 hours.\n"
    "2. Grind each with a little water, mix the batters, cover, and ferment in a warm place for 8–12 hours.\n"
    "3. Stir in salt. Spread a thin layer on a heated tawa, drizzle oil around the edges, and cook until golden."
)


def _now(): return datetime.now()
def _fmt(paise: int) -> str: return f"₹{int(paise)/100:.2f}".rstrip("0").rstrip(".")

@dataclass
class PendingOrder:
    customer_id: str
    customer_name: str
    quote_id: str = ""
    quote_items: list[dict[str, Any]] = field(default_factory=list)
    missing_items: list[dict[str, Any]] = field(default_factory=list)
    cart_id: str = ""
    last_activity_at: str = ""

CartSession = PendingOrder

class KiranaAgent:
    def __init__(self, hub: MCPHub) -> None:
        self.hub = hub
        self.pending_orders: dict[str, PendingOrder] = {}
        self.pending_recall: dict[str, dict[str, Any]] = {}
        self.pending_recipes: dict[str, list[ParsedItem]] = {}
        self.deepseek = DeepSeekClient()
        init_db()

    def reset_state(self) -> None:
        self.pending_orders.clear(); self.pending_recall.clear(); self.pending_recipes.clear()

    def _load_cart(self, customer_id: str):
        init_db(); conn = get_connection()
        row = conn.execute("SELECT * FROM carts WHERE customer_id=? AND status='active'", (customer_id,)).fetchone()
        if not row:
            conn.close(); return None
        if datetime.fromisoformat(row["expires_at"]) <= _now():
            conn.execute("UPDATE carts SET status='expired' WHERE id=?", (row["id"],)); conn.commit(); conn.close(); return None
        conn.close()
        return PendingOrder(customer_id, "", row["quote_id"], json.loads(row["items_json"]),
                            json.loads(row["missing_items_json"]), row["id"], row["last_activity_at"])

    def _save_cart(self, cart: PendingOrder) -> None:
        init_db(); now = _now(); expires = now + timedelta(hours=1); cart.last_activity_at = now.isoformat()
        conn = get_connection()
        conn.execute("""INSERT INTO carts(id,customer_id,status,items_json,missing_items_json,quote_id,created_at,last_activity_at,expires_at,version)
          VALUES(?,?,?,?,?,?,?,?,?,0) ON CONFLICT(customer_id) DO UPDATE SET status='active',items_json=excluded.items_json,
          missing_items_json=excluded.missing_items_json,
          quote_id=excluded.quote_id,last_activity_at=excluded.last_activity_at,expires_at=excluded.expires_at,version=carts.version+1""",
          (cart.cart_id or uuid.uuid4().hex, cart.customer_id, "active", json.dumps(cart.quote_items), json.dumps(cart.missing_items), cart.quote_id, now.isoformat(), now.isoformat(), expires.isoformat()))
        cart.cart_id = conn.execute("SELECT id FROM carts WHERE customer_id=?", (cart.customer_id,)).fetchone()["id"]
        conn.commit(); conn.close()

    def _clear_cart(self, customer_id: str, status: str = "cancelled") -> None:
        conn = get_connection(); conn.execute("UPDATE carts SET status=? WHERE customer_id=? AND status='active'", (status, customer_id)); conn.commit(); conn.close()
        self.pending_orders.pop(customer_id, None)

    async def handle_message(self, customer_identifier: str, message: str, quote_id: str | None = None) -> dict[str, Any]:
        trace=[]; prof=await self.hub.call_tool("get_or_create_customer", {"identifier":customer_identifier}, trace=trace)
        if not prof.get("found"): return {"reply":"Please provide a customer identifier.","mcp_trace":trace}
        customer=prof["customer"]; cid=customer["id"]; nick=customer.get("nickname") or customer["name"].split()[0]
        cart=self._load_cart(cid)
        if cart: cart.customer_name=customer["name"]; self.pending_orders[cid]=cart
        lower=message.strip().lower()
        if re.search(r"\b(cancel|cancelled|radd)\b", lower):
            self._clear_cart(cid); self.pending_recipes.pop(cid, None); return {"reply":"Order cancel kar diya. Kya order karna hai?","customer":customer,"cart_cancelled":True,"mcp_trace":trace}
        if not cart and quote_id and re.fullmatch(r"(?:confirm(?: order)?|haan|yes|ok)[.!]?", lower):
            receipt = await self.hub.call_tool(
                "checkout_quote", {"quote_id": quote_id, "customer_id": cid, "items": []}, trace=trace
            )
            if receipt.get("success"):
                return {"reply": receipt["receipt_text"], "bill": receipt, "customer": customer, "mcp_trace": trace}
            return {"reply": "Yeh quote ab active nahi hai.", "customer": customer, "mcp_trace": trace}
        if cart and quote_id and quote_id != cart.quote_id: return {"reply":"Yeh quote ab active nahi hai. Naya order bataiye.","customer":customer,"mcp_trace":trace}
        if cart and re.match(r"^(haan|han|ha|yes|ok|okay|confirm|theek|thik|chalega)\b", lower):
            named=re.sub(r"^(haan|han|ha|yes|ok|okay|confirm(?: order)?|theek|thik|chalega)\b","",lower).strip(" ,.!?")
            named=re.sub(r"\b(de do|dedo|please|ji|pack kar do)\b","",named).strip(" ,.!?")
            if cart.missing_items:
                replacement = self._match_substitute(named, cart.missing_items[0])
                if replacement:
                    return await self._select_substitute(customer, cart, replacement, trace)
                return await self._quote(customer, cart, trace, "Pehle substitute choose karein, ya skip bolein.")
            if named and not any(named.replace("'","") in i["name"].lower().replace("'","") for i in cart.quote_items):
                return {"reply":"Yeh item active quote mein nahi hai. Quote review karke confirm karein.","customer":customer,"quote":self._quote_info(cart),"mcp_trace":trace}
            return await self._checkout(customer,nick,cart,trace)
        if cart and re.search(r"\b(rehne do|skip|remove|hata do|nikal do|kam karo)\b", lower):
            if cart.missing_items:
                skipped = cart.missing_items.pop(0)
                return await self._quote(customer, cart, trace, f"Theek hai, {skipped['requested_name']} skip kar diya.")
            rem_tokens = [t for t in re.findall(r"[a-z0-9]+", lower) if t not in ("rehne", "do", "skip", "remove", "hata", "nikal", "kam", "karo", "item", "from", "cart")]
            if rem_tokens:
                kept = [
                    i for i in cart.quote_items
                    if not any(t in i["name"].lower() or (t == "doodh" and "milk" in i["name"].lower()) for t in rem_tokens)
                ]
                if len(kept) < len(cart.quote_items):
                    cart.quote_items = kept
                    if not cart.quote_items:
                        self._clear_cart(cid)
                        return {"reply": "Cart khaali ho gaya hai. Naya order bataiye!", "customer": customer, "cart_cancelled": True, "mcp_trace": trace}
                    return await self._quote(customer, cart, trace, "Item cart se hata diya.")
            cart.quote_items=[i for i in cart.quote_items if not ("biscuit" in lower and "biscuit" in i["name"].lower())]
            return await self._quote(customer,cart,trace,"Item hata diya.")
        if lower in ("cart","cart dikhao","show cart","bill phir se batao") and cart: return await self._quote(customer,cart,trace)
        if not self.deepseek.enabled:
            if lower in ("hello","hi","namaste","hey"):
                return {"reply": f"Namaste {nick}! 🙏 Bataiye aaj kya pack karna hai?", "suggestions": [], "customer": customer, "mcp_trace": trace}
            if "suggest" in lower or "recommend" in lower:
                suggestions=(await self.hub.call_tool("get_customer_suggestions",{"customer_id":cid},trace=trace)).get("suggestions",[])
                return {
                    "reply": "Aapke liye yeh in-stock suggestions hain:" if suggestions else "Abhi koi suggestion nahi hai.",
                    "suggestions": suggestions,
                    "pending_substitute": [{"requested_name": "Suggestions", "alternatives": suggestions[:3]}] if suggestions else [],
                    "customer": customer,
                    "mcp_trace": trace,
                }
        if cart and cart.missing_items:
            replacement = self._match_substitute(message, cart.missing_items[0])
            if replacement:
                return await self._select_substitute(customer, cart, replacement, trace)

        if cid in self.pending_recipes and re.fullmatch(
            r"(?:add all(?: ingredients)?|order all|sab (?:add|de do|dedo|daal do|dal do)(?: kar do| kardo)?|haan sab(?: de do)?)[.!]?",
            lower,
        ):
            recipe_items = self.pending_recipes.pop(cid)
            return await self._process_order(customer, recipe_items, trace, existing_cart=cart)
        parsed=parse_message(message)
        is_recipe_request = parsed.intent in ("recipe", "recipe_unknown")
        recipe_dish = parsed.dish
        recipe_intro = ""
        if parsed.intent == "recipe" and recipe_dish == "Dosa":
            method = DOSA_METHOD_HI if re.search(r"[\u0900-\u097f]", message) else DOSA_METHOD_EN
            return await self._handle_recipe(customer, nick, recipe_dish, parsed.items, trace, intro=method)
        if self.deepseek.enabled:
            inv_names = [p["name"] for p in (await self.hub.call_tool("list_inventory", {}, trace=trace)).get("products", [])]
            memory_ctx = await self._build_customer_memory(customer, trace)
            ai = await self.deepseek.parse_order(message, catalog_names=inv_names, customer_memory=memory_ctx)
            if ai:
                ai_intent = ai.get("intent", "")
                if ai_intent == "chitchat" and ai.get("reply") and not is_recipe_request:
                    return {"reply": ai["reply"], "customer": customer, "mcp_trace": trace}
                if ai_intent == "cancel":
                    self._clear_cart(cid); self.pending_recipes.pop(cid, None)
                    return {"reply": "Order cancel kar diya. Kya order karna hai?", "customer": customer, "cart_cancelled": True, "mcp_trace": trace}
                if ai_intent == "confirm" and cart:
                    return await self._checkout(customer, nick, cart, trace)
                if ai_intent in ("recommend", "suggestions") and not is_recipe_request:
                    rec_items = [
                        ParsedItem(
                            raw=i.get("raw", i.get("query", "")),
                            query=i.get("query", ""),
                            quantity=max(1, int(i.get("quantity", 1))),
                        )
                        for i in ai.get("items", [])
                        if i.get("query") or i.get("raw")
                    ]
                    return await self._handle_recommendation(
                        customer, nick, rec_items, trace, reply=(ai.get("reply") or "").strip(), memory_ctx=memory_ctx
                    )
                if ai_intent == "repeat_order" and not is_recipe_request:
                    rep_items = [
                        ParsedItem(
                            raw=i.get("raw", i.get("query", "")),
                            query=i.get("query", ""),
                            quantity=max(1, int(i.get("quantity", 1))),
                            is_memory_ref=bool(i.get("is_memory_ref")),
                        )
                        for i in ai.get("items", [])
                        if i.get("query") or i.get("raw")
                    ]
                    if rep_items:
                        return await self._process_order(customer, rep_items, trace, existing_cart=cart)
                    return await self._handle_recommendation(
                        customer, nick, [], trace, reply=(ai.get("reply") or "").strip(), memory_ctx=memory_ctx
                    )
                if ai_intent == "recipe" and ai.get("items") and parsed.intent == "recipe_unknown":
                    parsed.items = [
                        ParsedItem(
                            raw=i.get("raw", i.get("query", "")),
                            query=i.get("query", ""),
                            quantity=max(1, int(i.get("quantity", 1))),
                            is_memory_ref=False,
                        )
                        for i in ai["items"]
                        if i.get("query") or i.get("raw")
                    ]
                    parsed.intent = "recipe"
                    recipe_dish = (ai.get("dish") or "").strip() or recipe_dish or "your dish"
                    recipe_intro = (ai.get("reply") or "").strip()
                elif ai_intent in ("order", "availability_check") and ai.get("items") and not is_recipe_request:
                    parsed.items = [
                        ParsedItem(
                            raw=i.get("raw", i.get("query", "")),
                            query=i.get("query", ""),
                            quantity=max(1, int(i.get("quantity", 1))),
                            is_memory_ref=bool(i.get("is_memory_ref")),
                        )
                        for i in ai["items"]
                    ]
                    parsed.intent = ai_intent
            if lower in ("hello","hi","namaste","hey") and not ai:
                return {"reply": f"Namaste {nick}! 🙏 Bataiye aaj kya pack karna hai?", "suggestions": [], "customer": customer, "mcp_trace": trace}
            if ("suggest" in lower or "recommend" in lower) and not ai:
                return await self._handle_recommendation(customer, nick, [], trace, memory_ctx=memory_ctx)
        if parsed.intent == "recipe":
            return await self._handle_recipe(customer, nick, recipe_dish or "your dish", parsed.items, trace, intro=recipe_intro)
        if parsed.intent == "recipe_unknown":
            dish = recipe_dish or "is dish"
            return {
                "reply": (
                    f"Sorry {nick}, **{dish}** ki exact recipe mere recipe book mein nahi hai. "
                    "Main dosa, idli, poha, upma, paneer butter masala, biryani, momo, pasta, "
                    "sandwich, pizza, rajma, chole aur kheer ke ingredients bata sakta hoon."
                ),
                "customer": customer,
                "mcp_trace": trace,
            }
        if parsed.intent == "availability_check":
            return await self._handle_availability(customer, nick, parsed.items, trace)
        if parsed.intent!="order": return {"reply":f"Maaf kijiye {nick}, item aur quantity bataiye.","customer":customer,"mcp_trace":trace}
        return await self._process_order(customer,parsed.items,trace,existing_cart=cart)

    @staticmethod
    def _infer_categories(query: str) -> set[str]:
        q = query.lower()
        cats = set()
        if any(w in q for w in ("biscuit", "biskut", "cookie", "choco", "chocos", "chocolate", "oreo", "cream", "snack")):
            cats.add("biscuits")
        if any(w in q for w in ("doodh", "milk", "butter", "makkhan", "paneer", "curd", "dahi")):
            cats.add("dairy")
        if any(w in q for w in ("maggi", "noodle", "ramen", "pasta")):
            cats.add("noodles")
        if any(w in q for w in ("chai", "tea", "coffee")):
            cats.add("tea_coffee")
        if any(w in q for w in ("coke", "cola", "drink", "juice", "pepsi", "chocolate")):
            cats.add("beverages")
        if any(w in q for w in ("bread", "roti", "bun")):
            cats.add("bread")
        if any(w in q for w in ("atta", "sugar", "cheeni", "rice", "dal", "maida", "oil", "masala", "salt", "namak")):
            cats.add("staples")
        if any(w in q for w in ("veggie", "vegetable", "sabzi", "onion", "pyaz", "cabbage", "carrot", "tomato", "capsicum")):
            cats.add("vegetables")
        return cats

    async def _build_customer_memory(
        self, customer: dict[str, Any], trace: list[dict[str, Any]]
    ) -> dict[str, Any]:
        cid = customer["id"]
        phone = customer.get("phone") or cid
        bills_res, sugg_res, sb_bills, sb_chat = await asyncio.gather(
            self.hub.call_tool("list_recent_bills", {"customer_id": cid, "limit": 5}, trace=trace),
            self.hub.call_tool("get_customer_suggestions", {"customer_id": cid, "limit": 5}, trace=trace),
            sb.fetch_customer_bills(phone, limit=5),
            sb.fetch_recent_chat(phone, limit=6),
        )

        bills_by_id: dict[str, dict[str, Any]] = {}
        for b in sb_bills:
            if b.get("id"):
                bills_by_id[b["id"]] = b
        for b in bills_res.get("bills", []):
            if b.get("id"):
                bills_by_id[b["id"]] = b

        merged_bills = sorted(
            bills_by_id.values(),
            key=lambda b: str(b.get("created_at") or ""),
            reverse=True,
        )[:5]

        past_orders = []
        freq_counts: dict[str, dict[str, Any]] = {}
        for b in merged_bills:
            items = [
                {
                    "name": it.get("name"),
                    "qty": int(it.get("qty") or it.get("quantity") or 1),
                }
                for it in (b.get("items_json") or b.get("items") or [])
                if it.get("name")
            ]
            past_orders.append(
                {
                    "bill_id": b.get("id"),
                    "date": str(b.get("created_at") or "")[:10],
                    "total": b.get("total"),
                    "status": b.get("status"),
                    "items": items,
                }
            )
            for it in items:
                entry = freq_counts.setdefault(it["name"], {"name": it["name"], "orders": 0, "total_qty": 0})
                entry["orders"] += 1
                entry["total_qty"] += it["qty"]

        frequent_items = [
            {
                "name": item["name"],
                "order_count": item["order_count"],
                "total_quantity": item["total_quantity"],
                "in_stock": item["stock"] > 0,
            }
            for item in sugg_res.get("behavior", [])[:5]
        ]
        if not frequent_items and freq_counts:
            frequent_items = sorted(
                freq_counts.values(),
                key=lambda x: (x["orders"], x["total_qty"]),
                reverse=True,
            )[:5]

        recent_chat = [
            {"role": m.get("role", ""), "message": str(m.get("message") or "")[:160]}
            for m in sb_chat
            if m.get("message")
        ]

        return {
            "customer_name": customer.get("name", phone),
            "nickname": customer.get("nickname"),
            "preferences": customer.get("preferences") or {},
            "past_orders": past_orders,
            "frequent_items": frequent_items,
            "recent_chat": recent_chat,
        }

    async def _handle_recommendation(
        self,
        customer: dict[str, Any],
        nick: str,
        items: list[ParsedItem],
        trace: list[dict[str, Any]],
        reply: str = "",
        memory_ctx: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        cid = customer["id"]
        rec_products: list[dict[str, Any]] = []
        seen_pids: set[str] = set()

        for item in items:
            q = (item.query or item.raw).strip()
            if not q:
                continue
            search = await self.hub.call_tool("search_product", {"query": q}, trace=trace)
            stocked = [m for m in search.get("matches", []) if m["stock"] > 0]
            if not stocked:
                continue
            chosen = stocked[0]
            if chosen["id"] not in seen_pids:
                seen_pids.add(chosen["id"])
                rec_products.append(chosen)

        if not rec_products:
            sugg = await self.hub.call_tool("get_customer_suggestions", {"customer_id": cid, "limit": 3}, trace=trace)
            for p in sugg.get("suggestions", []):
                pid = p.get("product_id") or p.get("id")
                if pid and pid not in seen_pids:
                    seen_pids.add(pid)
                    rec_products.append({**p, "id": pid})

        if not reply:
            past = (memory_ctx or {}).get("past_orders") or []
            if past and past[0].get("items"):
                last_names = ", ".join(f"{it['qty']}× {it['name']}" for it in past[0]["items"][:3])
                reply = f"Namaste {nick}! Pichli baar aapne {last_names} liya tha. Next order ke liye yeh options stock mein ready hain:"
            elif rec_products:
                reply = "Aapke liye yeh in-stock suggestions hain:"
            else:
                reply = "Abhi koi suggestion nahi hai."

        return {
            "reply": reply,
            "suggestions": rec_products,
            "pending_substitute": [
                {"requested_name": "Suggestions", "alternatives": rec_products[:3]}
            ]
            if rec_products
            else [],
            "customer": customer,
            "mcp_trace": trace,
        }

    async def _handle_recipe(
        self,
        customer: dict[str, Any],
        nick: str,
        dish: str,
        items: list[ParsedItem],
        trace: list[dict[str, Any]],
        intro: str = "",
    ) -> dict[str, Any]:
        cid = customer["id"]
        available_products: list[dict[str, Any]] = []
        seen_pids: set[str] = set()
        unavailable: list[str] = []

        for item in items:
            q = (item.query or item.raw).strip()
            if not q:
                continue
            search = await self.hub.call_tool("search_product", {"query": q}, trace=trace)
            matches = search.get("matches", [])
            stocked = [m for m in matches if m["stock"] >= item.quantity]
            if not stocked:
                label = item.raw or item.query
                if label and label not in unavailable:
                    unavailable.append(label)
                continue
            chosen = stocked[0]
            pid = chosen["id"]
            if pid in seen_pids:
                continue
            avail = await self.hub.call_tool(
                "check_availability", {"product_id": pid, "quantity": item.quantity}, trace=trace
            )
            if avail.get("available"):
                seen_pids.add(pid)
                available_products.append(
                    {
                        "id": pid,
                        "name": avail["name"],
                        "price": avail["price"],
                        "stock": avail["current_stock"],
                        "unit": avail["unit"],
                        "qty": item.quantity,
                        "ingredient_label": item.raw or item.query,
                    }
                )
            else:
                label = item.raw or item.query
                if label and label not in unavailable:
                    unavailable.append(label)

        if available_products:
            self.pending_recipes[cid] = [
                ParsedItem(raw=p["name"], query=p["name"], quantity=p["qty"], product_id=p["id"])
                for p in available_products
            ]
        else:
            self.pending_recipes.pop(cid, None)

        header = intro or f"Wah {nick}! **{dish}** banane ke liye yeh ingredients lagenge:"
        lines = [header]
        if available_products:
            lines.append("\n🛒 Store mein available ingredients:")
            for p in available_products:
                lines.append(f"• {p['name']} × {p['qty']} = ₹{p['price'] * p['qty']:.0f}")
            bundle_total = sum(p["price"] * p["qty"] for p in available_products)
            lines.append(f"Estimated total: ₹{bundle_total:.0f}")
        if unavailable:
            lines.append(f"\nℹ️ Store mein abhi nahi hai: {', '.join(unavailable)}")
        if available_products:
            lines.append("\nNeeche se pasand ke items add karein, ya sab ek saath order karne ke liye 'add all' bolein!")

        return {
            "reply": "\n".join(lines),
            "customer": customer,
            "recipe_bundle": {
                "dish": dish,
                "ingredients": [i.raw or i.query for i in items],
                "available_products": available_products,
                "unavailable": unavailable,
                "bundle_total": round(sum(p["price"] * p["qty"] for p in available_products), 2),
            },
            "mcp_trace": trace,
        }

    async def _recommend_similar_from_history(self, cid: str, query: str, min_qty: int, trace: list) -> list[dict]:
        hist_res = await self.hub.call_tool("get_purchase_history", {"customer_id": cid, "limit": 20}, trace=trace)
        inv_res = await self.hub.call_tool("list_inventory", {}, trace=trace)
        used_ids = {p["product_id"] for p in hist_res.get("purchases", [])}
        target_cats = self._infer_categories(query)

        in_stock = [p for p in inv_res.get("products", []) if p["stock"] >= min_qty]
        def _score(p: dict) -> tuple[int, int, int]:
            is_used = 1 if p["id"] in used_ids else 0
            is_sim = 1 if (not target_cats or p["category"] in target_cats) else 0
            # Prioritize: (used + similar) > similar > used
            return (is_used + is_sim * 2 if (is_used and is_sim) else (2 if is_sim else (1 if is_used else 0)), is_used, p["stock"])

        if target_cats:
            filtered = [p for p in in_stock if p["category"] in target_cats]
            candidates = filtered or [p for p in in_stock if p["id"] in used_ids] or in_stock
        else:
            candidates = [p for p in in_stock if p["id"] in used_ids] or in_stock

        candidates.sort(key=_score, reverse=True)
        for c in candidates:
            c["used_before"] = c["id"] in used_ids
        return candidates[:3]

    async def _handle_availability(self, customer, nick: str, items: list[ParsedItem], trace: list) -> dict[str, Any]:
        cid = customer["id"]
        item = items[0]
        search = await self.hub.call_tool("search_product", {"query": item.query}, trace=trace)
        matches = search.get("matches", [])
        in_stock_matches = [m for m in matches if m["stock"] >= item.quantity]

        if in_stock_matches and not (search.get("ambiguous") and len(in_stock_matches) > 1):
            p = in_stock_matches[0]
            return {
                "reply": f"Haan {nick}! **{p['name']}** available hai — ₹{p['price']:.0f} ({p['stock']} {p['unit']}s stock mein hain). Cart mein add karun?",
                "customer": customer,
                "pending_substitute": [{"requested_name": p["name"], "alternatives": [p]}],
                "mcp_trace": trace,
            }

        if search.get("ambiguous") and len(in_stock_matches) > 1:
            return {
                "reply": f"Haan {nick}, yeh options stock mein available hain — kaunsa add karun?",
                "customer": customer,
                "pending_substitute": [{"requested_name": item.raw, "alternatives": in_stock_matches[:3]}],
                "mcp_trace": trace,
            }

        # Unavailable (not in catalog or 0 stock) -> recommend what customer has used + is in stock + similar!
        recs = await self._recommend_similar_from_history(cid, item.query, item.quantity, trace)
        if recs:
            used_recs = [r for r in recs if r.get("used_before")]
            note = (
                f"Maaf kijiye {nick}, '{item.query}' abhi available nahi hai.\n"
                + ("🧠 Aapne pehle yeh use kiya hai aur abhi stock mein similar hai:" if used_recs else "💡 Uski jagah yeh similar options abhi stock mein hain:")
            )
            return {
                "reply": note,
                "customer": customer,
                "pending_substitute": [{"requested_name": item.raw, "alternatives": recs}],
                "mcp_trace": trace,
            }

        return {
            "reply": f"Maaf kijiye {nick}, '{item.query}' abhi store mein available nahi hai.",
            "customer": customer,
            "mcp_trace": trace,
        }

    @staticmethod
    def _match_substitute(message: str, missing: dict) -> dict | None:
        query = re.sub(r"^\s*\d+\s+", "", message)
        query = re.sub(r"[^a-z0-9]+", " ", query.lower()).strip()
        if len(query) < 3:
            return None
        matches = [item for item in missing["alternatives"]
                   if f" {query} " in f" {re.sub(r'[^a-z0-9]+', ' ', item['name'].lower()).strip()} "]
        return matches[0] if len(matches) == 1 else None

    async def _select_substitute(self, customer, cart, replacement, trace):
        missing = cart.missing_items.pop(0)
        item = ParsedItem(raw=replacement["name"], query=replacement["name"],
                          quantity=missing["qty"], product_id=replacement["id"])
        return await self._process_order(customer, [item], trace, existing_cart=cart)

    async def _process_order(self, customer, items, trace, existing_cart=None):
        cid=customer["id"]; cart=existing_cart or PendingOrder(cid,customer["name"],cart_id=uuid.uuid4().hex)
        missing=list(cart.missing_items)
        quote_items=[dict(item) for item in cart.quote_items]
        notes=[]
        clarification_required = False
        def _merge_item(new_it):
            for ex in quote_items:
                if ex["product_id"]==new_it["product_id"]:
                    ex["qty"]+=new_it["qty"]
                    return
            quote_items.append(new_it)
        for item in items:
            pid=item.product_id
            if item.is_memory_ref:
                recalled=await self.hub.call_tool("recall_last_item",{"customer_id":cid,"hint":item.raw},trace=trace)
                if not recalled.get("found"):
                    clarification_required = True
                    choices = [
                        {"id": choice["product_id"], "name": choice["product_name"], "price": choice.get("unit_price")}
                        for choice in recalled.get("choices", [])
                    ]
                    if not choices:
                        notes.append("Pichli history mein matching item nahi mila. Naam bataiye.")
                        search = await self.hub.call_tool("search_product", {"query": item.query}, trace=trace)
                        choices = [product for product in search.get("matches", []) if product["stock"] >= item.quantity][:3]
                    missing.append({"requested_name": item.query, "qty": item.quantity,
                                    "alternatives": choices})
                    continue
                pid=recalled["recalled_item"]["product_id"]; notes.append(f"🧠 Pichli baar wala: {recalled['recalled_item']['product_name']}")
            if not pid:
                search=await self.hub.call_tool("search_product",{"query":item.query},trace=trace); matches=search.get("matches",[])
                if not matches:
                    recs = await self._recommend_similar_from_history(cid, item.query, item.quantity, trace)
                    if recs:
                        used_recs = [r for r in recs if r.get("used_before")]
                        msg = (
                            f"'{item.raw}' store mein available nahi hai.\n"
                            + ("🧠 Aapne pehle yeh use kiya hai aur abhi stock mein similar hai:" if used_recs else "💡 Uski jagah yeh similar options stock mein hain:")
                        )
                        return {"reply": msg, "customer": customer, "pending_substitute": [{"requested_name": item.raw, "alternatives": recs}], "mcp_trace": trace}
                    return {"reply":f"{item.raw} catalog mein nahi mila.","customer":customer,"mcp_trace":trace}
                stocked=[m for m in matches if m["stock"]>=item.quantity]
                if search.get("ambiguous") and len(stocked)!=1:
                    opts = stocked[:3] if stocked else matches[:3]
                    return {"reply":"Kaunsa option chahiye? Neeche se choose karein:","customer":customer,"pending_substitute":[{"requested_name":item.raw,"alternatives":opts}],"mcp_trace":trace}
                pid=(stocked or matches)[0]["id"]
            avail=await self.hub.call_tool("check_availability",{"product_id":pid,"quantity":item.quantity},trace=trace)
            if avail.get("available"):
                _merge_item({"product_id":pid,"name":avail["name"],"qty":item.quantity,"unit":avail["unit"],"unit_price":avail["price"],"unit_price_paise":avail["price_paise"]})
            else:
                subs=await self.hub.call_tool("suggest_alternatives",{"product_id":pid,"quantity":item.quantity},trace=trace)
                missing.append({"requested_name":avail.get("name",item.query),"product_id":pid,"qty":item.quantity,"current_stock":avail.get("current_stock",0),"alternatives":subs.get("alternatives",[])})
        cart.quote_items=quote_items[:]; cart.missing_items=missing
        for missing_item in missing:
            name = missing_item["requested_name"]
            options = ", ".join(option["name"] for option in missing_item["alternatives"])
            if missing_item.get("product_id"):
                name += " available nahi hai"
            prompt = f"Options: {options}." if options else "Koi substitute stock mein nahi hai."
            notes.append(f"{name}. {prompt} Choose karein ya 'skip' bolein.")
        result = await self._quote(customer, cart, trace, "\n".join(notes))
        if clarification_required:
            result["clarification_required"] = True
        return result

    async def _quote(self, customer, cart, trace, prefix=""):
        bill = (await self.hub.call_tool("calculate_bill", {"items": cart.quote_items}, trace=trace)
                if cart.quote_items else {"items": [], "total": 0, "total_paise": 0})
        cart.quote_id = uuid.uuid4().hex
        self._save_cart(cart)
        self.pending_orders[customer["id"]] = cart
        awaiting = bool(cart.quote_items and not cart.missing_items and bill.get("valid"))
        lines = [prefix] if prefix else []
        lines.extend(f"• {item['name']} × {item['qty']} = {_fmt(item['line_total_paise'])}" for item in bill.get("items", []))
        if awaiting:
            lines.append(f"Total: {_fmt(bill['total_paise'])}. Please confirm or cancel.")
        elif cart.missing_items:
            lines.append("Order confirm karne se pehle pending items choose ya skip karein.")
        elif bill.get("error"):
            lines.append(bill["error"])
        elif not lines:
            lines.append("Aapka cart abhi khaali hai.")
        return {"reply": "\n".join(lines), "customer": customer, "mcp_trace": trace,
                "quote": self._quote_info(cart), "provisional_bill": bill,
                "pending_substitute": cart.missing_items, "awaiting_confirmation": awaiting}

    async def _checkout(self, customer, nick, cart, trace):
        if cart.missing_items or not cart.quote_items:
            return await self._quote(customer, cart, trace)
        bill=await self.hub.call_tool("checkout_quote",{"quote_id":cart.quote_id,"customer_id":customer["id"],"items":cart.quote_items},trace=trace)
        if not bill.get("success"):
            stock_notes = [
                f"{change['name']} (available: {change['stock']})"
                for change in bill.get("changes", []) if change.get("reason") == "stock"
            ]
            reply = "Stock ya price badal gaya. Quote refresh karke dobara confirm karein."
            if stock_notes:
                reply += " " + ", ".join(stock_notes)
            if bill.get("changes"):
                changes = {change["product_id"]: change for change in bill["changes"]}
                cart.quote_items = [
                    {**item, "unit_price": changes[item["product_id"]]["price"],
                     "unit_price_paise": round(changes[item["product_id"]]["price"] * 100)}
                    if item["product_id"] in changes else item
                    for item in cart.quote_items
                    if item["product_id"] not in changes or changes[item["product_id"]]["reason"] == "price"
                ]
                return await self._quote(customer, cart, trace, reply)
            return {"reply": reply, "customer": customer, "quote": self._quote_info(cart),
                    "pending_substitute": cart.missing_items, "mcp_trace": trace}
        if bill.get("idempotent_replay"):
            self._clear_cart(customer["id"], "completed")
            return {"reply": bill["receipt_text"], "customer": customer, "bill": bill, "mcp_trace": trace}
        self._clear_cart(customer["id"],"completed"); low=(await self.hub.call_tool("get_low_stock_products",{},trace=trace)).get("low_stock_products",[]); ids=[p["id"] for p in low]
        drafts=(await self.hub.call_tool("draft_reorder_message",{"product_ids":ids},trace=trace)).get("drafts",[]) if ids else []
        return {"reply":f"Done {nick}!\n\n{bill['receipt_text']}","customer":customer,"bill":bill,"low_stock_alerts":low,"supplier_drafts":drafts,"mcp_trace":trace}

    @staticmethod
    def _quote_info(cart):
        return {"cart_id": cart.cart_id, "quote_id": cart.quote_id, "items": cart.quote_items,
                "pending_substitute": cart.missing_items}
