"""Kirana Store Agent orchestrating Inventory, Billing, Customer Memory & Supplier MCP servers."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
import re
import uuid
from typing import Any

from agent.hinglish_nlu import ParsedIntent, ParsedItem, parse_message
from agent.mcp_hub import MCPHub


def _fmt_paise(paise: int) -> str:
    rupees, rem = divmod(int(paise), 100)
    return f"₹{rupees}" if rem == 0 else f"₹{rupees}.{rem:02d}"


@dataclass
class CartSession:
    customer_id: str
    customer_name: str
    ready_items: list[dict[str, Any]] = field(default_factory=list)
    missing_items: list[dict[str, Any]] = field(default_factory=list)
    quote_id: str = ""
    quote_items: list[dict[str, Any]] = field(default_factory=list)
    # Each missing_item: {"requested_name", "product_id", "qty", "reason", "alternatives": [...]}


class KiranaAgent:
    """Conversational AI agent for a neighbourhood kirana store backed by 4 MCP servers."""

    def __init__(self, hub: MCPHub) -> None:
        self.hub = hub
        self.pending_orders: dict[str, PendingOrder] = {}
        self.pending_recall: dict[str, dict[str, Any]] = {}

    async def handle_message(self, customer_identifier: str, message: str, quote_id: str | None = None) -> dict[str, Any]:
        trace: list[dict[str, Any]] = []

        # 1. Identify customer via Customer Memory MCP
        prof_res = await self.hub.call_tool(
            "get_or_create_customer", {"identifier": customer_identifier}, trace=trace
        )
        if prof_res.get("found"):
            customer = prof_res["customer"]
        else:
            return {"reply": "Please provide a customer identifier.", "mcp_trace": trace}

        cust_id = customer["id"]
        cust_nick = customer.get("nickname") or customer["name"].split()[0]
        text = message.strip().lower()
        pending = self.pending_orders.get(cust_id)
        cancel = bool(re.search(r"\b(cancel|cancelled|radd)\b", text))
        remove = bool(re.search(r"\b(rehne do|mat dalo|remove biscuit|no biscuit|skip)\b", text))
        confirm = bool(re.match(r"^(haan|han|ha|yes|ok|okay|confirm(?: order)?|theek|thik|chalega)\b", text))
        if quote_id and (not pending or quote_id != pending.quote_id):
            if confirm:
                receipt = await self.hub.call_tool("checkout_quote", {"quote_id": quote_id,
                    "customer_id": cust_id, "items": []}, trace=trace)
                if receipt.get("success"):
                    return {"reply": receipt["receipt_text"], "bill": receipt, "customer": customer, "mcp_trace": trace}
            return {"reply": "Yeh quote ab active nahi hai. Naya order bataiye.", "customer": customer, "mcp_trace": trace}
        if cancel:
            self.pending_orders.pop(cust_id, None)
            self.pending_recall.pop(cust_id, None)
            return {"reply": "Order cancel kar diya. Kya order karna hai?", "customer": customer, "mcp_trace": trace}
        if remove and not pending:
            return {"reply": "Koi active quote nahi hai. Aap kya order karna chahenge?", "customer": customer, "mcp_trace": trace}
        if remove and pending:
            biscuit_ids = {m["alternatives"][0]["id"] for m in pending.missing_items
                           if m["alternatives"] and "biscuit" in m["requested_name"].lower()}
            if not biscuit_ids:
                return {"reply": "Active quote mein biscuit substitute nahi hai.", "customer": customer, "mcp_trace": trace, "quote": self._quote_info(pending)}
            pending.quote_items = [item for item in pending.quote_items if item["product_id"] not in biscuit_ids]
            pending.missing_items = [m for m in pending.missing_items if "biscuit" not in m["requested_name"].lower()]
            return await self._quote(customer, pending, trace, "Biscuit hata diya.")
        if confirm:
            if not pending:
                return {"reply": "Koi active quote nahi hai. Aap kya order karna chahenge?", "customer": customer, "mcp_trace": trace}
            named = re.sub(r"^(haan|han|ha|yes|ok|okay|confirm(?: order)?|theek|thik|chalega)\b", "", text).strip(" ,.!?")
            named = re.sub(r"\b(de do|dedo|pack kar do|please|ji)\b", "", named).strip(" ,.!?")
            if named:
                normalized = re.sub(r"[^a-z0-9 ]", "", named)
                if not any(normalized and normalized in re.sub(r"[^a-z0-9 ]", "", item["name"].lower()) for item in pending.quote_items):
                    return {"reply": "Yeh item active quote mein nahi hai. Quote review karke confirm karein.", "customer": customer, "mcp_trace": trace, "quote": self._quote_info(pending)}
            return await self._checkout(customer, cust_nick, pending, trace)

        clarification = self.pending_recall.get(cust_id)
        if clarification:
            choices = clarification["choices"]
            query = message.strip().lower().replace("'", "")
            matches = [choice for choice in choices if any(
                len(word) > 3 and word in query
                for word in choice["product_name"].lower().replace("'", "").split()
                if word not in ("biscuit", "biscuits")
            )]
            if choices and len(matches) != 1:
                return {"reply": "Kaunsa biscuit? " + ", ".join(c["product_name"] for c in choices), "customer": customer, "mcp_trace": trace}
            original = clarification["items"][clarification["index"]]
            if choices:
                chosen = matches[0]
                replacement = ParsedItem(raw=chosen["product_name"], query=chosen["product_name"], quantity=original.quantity, product_id=chosen["product_id"])
            else:
                replacement = ParsedItem(raw=message, query=message.strip(), quantity=original.quantity)
            items = list(clarification["items"])
            items[clarification["index"]] = replacement
            self.pending_recall.pop(cust_id, None)
            return await self._process_new_order(customer, cust_nick, items, trace)

        pending = self.pending_orders.get(cust_id)
        has_pending_sub = False

        parsed: ParsedIntent = parse_message(
            message,
            has_unresolved=has_unresolved,
            awaiting_confirmation=awaiting_conf,
            has_last_checkout=has_last,
        )

        if parsed.intent == "cancel_cart":
            self.carts.pop(cust_id, None)
            return {
                "reply": f"Theek hai {cust_nick}, cart cancel kar diya hai. Jab chahiye tab naya order bhejiyega!",
                "mcp_trace": trace,
                "customer": customer,
                "cart_cancelled": True,
            }

        if parsed.intent == "skip_item" and cart and cart.unresolved:
            skipped = cart.unresolved.pop(0)
            note = f"Theek hai {cust_nick}, *{skipped['requested_name']}* skip kar diya hai."
            return await self._advance_cart(customer, cust_nick, cart, trace, prefix_note=note)

        if parsed.intent == "resolve_option" and cart and cart.unresolved:
            return await self._resolve_option(customer, cust_nick, cart, parsed.raw_text, trace)

        if parsed.intent == "confirm_order":
            if cart and cart.awaiting_confirmation:
                return await self._execute_checkout(customer, cust_nick, cart, trace)
            if has_last:
                return await self._replay_last_checkout(customer, cust_nick, trace)

        if parsed.intent in ("greeting", "suggestions"):
            result = await self.hub.call_tool(
                "get_customer_suggestions", {"customer_id": cust_id}, trace=trace
            )
            suggestions = result.get("suggestions", [])
            lines = [f"Namaste {cust_nick}! 🙏 Sharma Kirana Store mein aapka swagat hai."]
            if suggestions:
                lines.append("Aapke pichle orders se kuch suggestions:")
                for item in suggestions:
                    lines.append(f"• {item['name']} — ₹{item['price']:.0f} ({item['order_count']} previous order(s))")
                lines.append("Chahiye toh item ka naam aur quantity bataiye.")
            else:
                lines.append("Abhi koi in-stock past-order suggestion nahi hai. Aaj kya pack karna hai?")
            return {"reply": "\n".join(lines), "mcp_trace": trace,
                    "customer": customer, "suggestions": suggestions}

        if parsed.intent == "low_stock_check":
            low_res = await self.hub.call_tool("get_low_stock_products", {}, trace=trace)
            low_items = low_res.get("low_stock_products", [])
            if not low_items:
                reply = "Sabhi items ka stock full hai bhaiya! Koi low-stock alert nahi hai."
            else:
                lines = ["⚠️ *Low-Stock / Out-of-Stock Alerts:*"]
                for p in low_items:
                    tag = "OUT OF STOCK" if p["stock"] == 0 else f"Only {p['stock']} left (threshold {p['low_stock_threshold']})"
                    lines.append(f"• {p['name']} — {tag}")
                lines.append("\nShopkeeper dashboard mein 'Supplier Drafts' tab dekh sakte hain.")
                reply = "\n".join(lines)
            return {
                "reply": reply,
                "mcp_trace": trace,
                "low_stock_alerts": low_items,
                "customer": customer,
            }

        if parsed.intent == "supplier_reorder":
            low_res = await self.hub.call_tool("get_low_stock_products", {}, trace=trace)
            low_items = low_res.get("low_stock_products", [])
            if not low_items:
                return {
                    "reply": "Abhi koi bhi item low stock mein nahi hai, reorder draft ki zaroorat nahi hai.",
                    "mcp_trace": trace,
                    "customer": customer,
                }
            pids = [p["id"] for p in low_items]
            draft_res = await self.hub.call_tool(
                "draft_reorder_message", {"product_ids": pids}, trace=trace
            )
            drafts = draft_res.get("drafts", [])
            lines = [f"📦 *{len(drafts)} Supplier Reorder Draft(s) Dashboard mein Taiyaar Hain (Review ke liye):*"]
            for d in drafts:
                lines.append(f"\n*To: {d['supplier_name']} ({d['phone']})*\n{d['message_text']}")
            return {
                "reply": "\n".join(lines),
                "mcp_trace": trace,
                "supplier_drafts": drafts,
                "low_stock_alerts": low_items,
                "customer": customer,
            }

        if parsed.intent == "history_check":
            hist_res = await self.hub.call_tool(
                "get_purchase_history", {"customer_id": cust_id, "limit": 5}, trace=trace
            )
            purchases = hist_res.get("purchases", [])
            if not purchases:
                reply = f"{cust_nick}, abhi aapka koi purana order record nahi hai."
            else:
                lines = [f"🧠 *{cust_nick} ke Pichle Orders:*"]
                for p in purchases:
                    lines.append(f"• {p['product_name']} × {p['quantity']} ({_fmt_paise(p['unit_price_paise'])})")
                reply = "\n".join(lines)
            return {"reply": reply, "mcp_trace": trace, "customer": customer}

        if parsed.intent == "order":
            self.pending_orders.pop(cust_id, None)
            return await self._process_new_order(customer, cust_nick, parsed.items, trace)

        return {
            "reply": (
                f"Maaf kijiye {cust_nick}, samajh nahi aaya. Aap seedhe items bol sakte hain — "
                "jaise '2 Maggi, ek doodh, aur pichli baar wala biscuit'."
            ),
            "mcp_trace": trace,
            "customer": customer,
        }

    async def _process_new_order(
        self,
        customer: dict[str, Any],
        cust_nick: str,
        parsed_items: list[ParsedItem],
        trace: list[dict[str, Any]],
    ) -> dict[str, Any]:
        cust_id = customer["id"]
        cart = CartSession(customer_id=cust_id, customer_name=customer["name"])
        unmatched_queries: list[str] = []
        invalid_qty_notes: list[str] = []

        for item_index, item in enumerate(parsed_items):
            product_id: str | None = item.product_id
            product_name: str = item.query

            # Memory reference resolution
            if item.is_memory_ref:
                mem_res = await self.hub.call_tool(
                    "recall_last_item",
                    {"customer_id": cust_id, "hint": item.raw},
                    trace=trace,
                )
                if not mem_res.get("found") and item.query in ("biscuit", "biskut", "cookies"):
                    choices = mem_res.get("choices", [])
                    self.pending_recall[cust_id] = {"items": parsed_items, "index": item_index, "choices": choices}
                    if choices:
                        reply = "Pichle order mein multiple biscuits the. Kaunsa chahiye: " + ", ".join(c["product_name"] for c in choices) + "?"
                    else:
                        reply = "Pichle completed orders mein biscuit nahi mila. Kaunsa biscuit chahiye? Naam bataiye."
                    return {"reply": reply, "customer": customer, "mcp_trace": trace, "clarification_required": True}
                if mem_res.get("found"):
                    recalled = mem_res["recalled_item"]
                    product_id = recalled["product_id"]
                    product_name = recalled["product_name"]
                    cart.recalled_notes.append(
                        f"🧠 Yaad aaya! Pichli baar aapne *{product_name}* liya tha."
                    )
                else:
                    # Unclear purchase reference -> ask customer
                    search_res = await self.hub.call_tool(
                        "search_product", {"query": item.query}, trace=trace
                    )
                    opts = [m for m in search_res.get("matches", []) if m["stock"] >= item.quantity]
                    if opts:
                        cart.unresolved.append(
                            {
                                "kind": "unclear_ref",
                                "requested_name": item.raw,
                                "product_id": None,
                                "qty": item.quantity,
                                "options": opts,
                                "reason": f"'{item.raw}' aapki history mein nahi mila. Inmein se kaunsa chahiye?",
                            }
                        )
                    else:
                        unmatched_queries.append(item.raw)
                    continue

            # Inventory search
            if not product_id:
                search_res = await self.hub.call_tool(
                    "search_product", {"query": item.query}, trace=trace
                )
                matches = search_res.get("matches", [])
                if not matches:
                    unmatched_queries.append(item.raw)
                    continue

                if search_res.get("ambiguous"):
                    in_stock_opts = [m for m in matches if m["stock"] >= item.quantity]
                    if len(in_stock_opts) > 1:
                        cart.unresolved.append(
                            {
                                "kind": "ambiguous",
                                "requested_name": item.raw,
                                "product_id": None,
                                "qty": item.quantity,
                                "options": in_stock_opts,
                                "reason": f"'{item.query}' mein kai options hain. Kaunsa wala pack karun?",
                            }
                        )
                        continue
                    elif len(in_stock_opts) == 1:
                        product_id = in_stock_opts[0]["id"]
                        product_name = in_stock_opts[0]["name"]
                    else:
                        product_id = matches[0]["id"]
                        product_name = matches[0]["name"]
                else:
                    product_id = matches[0]["id"]
                    product_name = matches[0]["name"]

            avail = await self.hub.call_tool(
                "check_availability",
                {"product_id": product_id, "quantity": item.quantity},
                trace=trace,
            )

            if avail.get("available"):
                cart.ready_items.append(
                    {
                        "product_id": product_id,
                        "name": avail["name"],
                        "qty": item.quantity,
                        "unit": avail["unit"],
                        "unit_price_paise": avail["price_paise"],
                        "unit_price": avail["price"],
                    }
                )
            else:
                if avail.get("out_of_stock"):
                    cart.out_of_stock_ids.append(product_id)
                subs_res = await self.hub.call_tool(
                    "suggest_alternatives", {"product_id": product_id, "quantity": item.quantity}, trace=trace
                )
                stock_now = avail.get("current_stock", 0)
                reason = (
                    f"*{avail.get('name', product_name)}* abhi *out of stock* hai (0 bacha hai)."
                    if stock_now == 0
                    else f"*{avail.get('name', product_name)}* ke sirf {stock_now} {avail.get('unit', 'unit')} bache hain (aapne {item.quantity} maange)."
                )
                cart.unresolved.append(
                    {
                        "kind": "substitute",
                        "requested_name": avail.get("name", product_name),
                        "product_id": product_id,
                        "qty": item.quantity,
                        "options": subs_res.get("alternatives", []),
                        "reason": reason,
                    }
                )

        if invalid_qty_notes and not cart.ready_items and not cart.unresolved:
            return {
                "reply": f"{cust_nick}, " + " ".join(invalid_qty_notes),
                "mcp_trace": trace,
                "customer": customer,
            }

        if not cart.ready_items and not cart.unresolved:
            return {
                "reply": (
                    f"{cust_nick}, inmein se koi item store catalog mein nahi mila: "
                    + ", ".join(unmatched_queries)
                ),
                "mcp_trace": trace,
                "customer": customer,
            }

        pending = PendingOrder(customer_id=cust_id, customer_name=customer["name"],
                               ready_items=ready_items, missing_items=missing_items,
                               quote_items=list(ready_items))
        for missing in missing_items:
            if missing["alternatives"]:
                alt = missing["alternatives"][0]
                pending.quote_items.append({"product_id": alt["id"], "name": alt["name"],
                                            "qty": missing["qty"], "unit": alt["unit"], "unit_price": alt["price"]})
        notes = list(recalled_notes)
        for missing in missing_items:
            notes.append(f"{missing['requested_name']} available nahi hai (stock: {missing['current_stock']}).")
            if missing["alternatives"]:
                alt = missing["alternatives"][0]
                notes.append(f"Proposed substitute: {alt['name']} — ₹{alt['price']:.0f} each.")
            else:
                notes.append("Koi substitute available nahi hai; quote mein yeh item nahi hai.")
        return await self._quote(customer, pending, trace, "\n".join(notes))

    @staticmethod
    def _quote_info(pending: PendingOrder) -> dict:
        return {"quote_id": pending.quote_id, "items": pending.quote_items,
                "remove_biscuit": any(m["alternatives"] and "biscuit" in m["requested_name"].lower() for m in pending.missing_items)}

    async def _quote(self, customer, pending, trace, prefix=""):
        if not pending.quote_items:
            self.pending_orders.pop(customer["id"], None)
            return {"reply": (prefix + " Basket empty hai. Kya order karna hai?").strip(), "customer": customer, "mcp_trace": trace}
        grouped = {}
        for item in pending.quote_items:
            if item["product_id"] in grouped:
                grouped[item["product_id"]]["qty"] += item["qty"]
            else:
                grouped[item["product_id"]] = dict(item)
        pending.quote_items = list(grouped.values())
        result = await self.hub.call_tool("calculate_bill", {"items": pending.quote_items}, trace=trace)
        pending.quote_id = uuid.uuid4().hex
        self.pending_orders[customer["id"]] = pending
        lines = [prefix] if prefix else []
        lines.append("🧾 Proposed basket:")
        lines.extend(f"• {line['name']} × {line['qty']} = ₹{line['line_total']:.0f}" for line in result["items"])
        lines.append(f"Total: ₹{result['total']:.0f}. Please confirm or cancel.")
        return {"reply": "\n".join(lines), "customer": customer, "mcp_trace": trace,
                "quote": self._quote_info(pending), "provisional_bill": result,
                "pending_substitute": pending.missing_items}

    async def _checkout(self, customer, cust_nick, pending, trace):
        bill = await self.hub.call_tool("checkout_quote", {"quote_id": pending.quote_id,
            "customer_id": customer["id"], "items": pending.quote_items}, trace=trace)
        if not bill.get("success"):
            if not bill.get("changes"):
                return {"reply": "Checkout nahi hua: " + bill.get("error", "please try again"), "quote": self._quote_info(pending), "customer": customer, "mcp_trace": trace}
            details = []
            refreshed = []
            for item in pending.quote_items:
                availability = await self.hub.call_tool("check_availability", {"product_id": item["product_id"], "quantity": item["qty"]}, trace=trace)
                if not availability.get("available"):
                    details.append(f"{item['name']} ka stock kam ho gaya (available: {availability.get('current_stock', 0)}); item removed.")
                    continue
                if availability["price"] != item["unit_price"]:
                    details.append(f"{item['name']} price ₹{item['unit_price']:.0f} se ₹{availability['price']:.0f} ho gaya.")
                refreshed.append(dict(item, unit_price=availability["price"]))
            pending.quote_items = refreshed
            pending.missing_items = [m for m in pending.missing_items if m["alternatives"] and any(i["product_id"] == m["alternatives"][0]["id"] for i in refreshed)]
            return await self._quote(customer, pending, trace, "\n".join(details) + " Please review the new quote.")
        self.pending_orders.pop(customer["id"], None)
        low_res = await self.hub.call_tool("get_low_stock_products", {}, trace=trace)
        low_items = low_res.get("low_stock_products", [])
        low_ids = list(dict.fromkeys(bill.get("low_stock_ids", []) + [m["product_id"] for m in pending.missing_items]))
        drafts = []
        if low_ids:
            drafts = (await self.hub.call_tool("draft_reorder_message", {"product_ids": low_ids}, trace=trace)).get("drafts", [])
        return {"reply": f"Done {cust_nick}!\n\n" + bill["receipt_text"], "mcp_trace": trace,
                "customer": customer, "bill": bill, "low_stock_alerts": low_items, "supplier_drafts": drafts}
