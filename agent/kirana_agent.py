"""Kirana Store Agent orchestrating Inventory, Billing, Customer Memory & Supplier MCP servers."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from agent.hinglish_nlu import ParsedIntent, ParsedItem, parse_message
from agent.mcp_hub import MCPHub


@dataclass
class PendingOrder:
    customer_id: str
    customer_name: str
    ready_items: list[dict[str, Any]] = field(default_factory=list)
    missing_items: list[dict[str, Any]] = field(default_factory=list)
    # Each missing_item: {"requested_name", "product_id", "qty", "reason", "alternatives": [...]}


class KiranaAgent:
    """Conversational AI agent for a neighbourhood kirana store backed by 4 MCP servers."""

    def __init__(self, hub: MCPHub) -> None:
        self.hub = hub
        self.pending_orders: dict[str, PendingOrder] = {}

    async def handle_message(self, customer_identifier: str, message: str) -> dict[str, Any]:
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
        pending = self.pending_orders.get(cust_id)
        has_pending_sub = bool(pending and pending.missing_items)

        parsed: ParsedIntent = parse_message(message, has_pending_substitute=has_pending_sub)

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
                lines.append("\nKya main supplier ko reorder WhatsApp draft kar doon? ('reorder bhejo' boliye)")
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
                    "reply": "Abhi koi bhi item low stock mein nahi hai, reorder ki zaroorat nahi hai.",
                    "mcp_trace": trace,
                    "customer": customer,
                }
            pids = [p["id"] for p in low_items]
            draft_res = await self.hub.call_tool(
                "draft_reorder_message", {"product_ids": pids}, trace=trace
            )
            drafts = draft_res.get("drafts", [])
            lines = [f"📦 *{len(drafts)} Supplier Reorder Draft(s) Taiyaar Hain:*"]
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
                    lines.append(f"• {p['product_name']} × {p['quantity']} (₹{p['unit_price']:.0f})")
                reply = "\n".join(lines)
            return {"reply": reply, "mcp_trace": trace, "customer": customer}

        if parsed.intent == "confirm_substitute" and pending:
            return await self._resolve_pending_order(customer, cust_nick, pending, parsed, trace)

        if parsed.intent == "order":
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
        ready_items: list[dict[str, Any]] = []
        missing_items: list[dict[str, Any]] = []
        recalled_notes: list[str] = []
        unmatched_queries: list[str] = []

        for item in parsed_items:
            product_id: str | None = None
            product_name: str = item.query

            # Resolve memory references via Customer Memory MCP
            if item.is_memory_ref:
                mem_res = await self.hub.call_tool(
                    "recall_last_item",
                    {"customer_id": cust_id, "hint": item.raw},
                    trace=trace,
                )
                if mem_res.get("found"):
                    recalled = mem_res["recalled_item"]
                    product_id = recalled["product_id"]
                    product_name = recalled["product_name"]
                    recalled_notes.append(
                        f"🧠 Yaad aaya! Pichli baar aapne *{product_name}* liya tha."
                    )

            # Otherwise search inventory via Inventory MCP
            if not product_id:
                search_res = await self.hub.call_tool(
                    "search_product", {"query": item.query}, trace=trace
                )
                matches = search_res.get("matches", [])
                if matches:
                    best = matches[0]
                    product_id = best["id"]
                    product_name = best["name"]

            if not product_id:
                unmatched_queries.append(item.raw)
                continue

            avail = await self.hub.call_tool(
                "check_availability",
                {"product_id": product_id, "quantity": item.quantity},
                trace=trace,
            )

            if avail.get("available"):
                ready_items.append(
                    {
                        "product_id": product_id,
                        "name": avail["name"],
                        "qty": item.quantity,
                        "unit": avail["unit"],
                        "unit_price": avail["price"],
                    }
                )
            else:
                subs_res = await self.hub.call_tool(
                    "suggest_alternatives", {"product_id": product_id}, trace=trace
                )
                missing_items.append(
                    {
                        "requested_name": avail.get("name", product_name),
                        "product_id": product_id,
                        "qty": item.quantity,
                        "current_stock": avail.get("current_stock", 0),
                        "alternatives": subs_res.get("alternatives", []),
                    }
                )

        if not ready_items and not missing_items:
            return {
                "reply": (
                    f"{cust_nick}, inmein se koi item store catalog mein nahi mila: "
                    + ", ".join(unmatched_queries)
                ),
                "mcp_trace": trace,
                "customer": customer,
            }

        # If something is out of stock -> quote available items + suggest substitutes & wait for confirmation
        if missing_items:
            pending = PendingOrder(
                customer_id=cust_id,
                customer_name=customer["name"],
                ready_items=ready_items,
                missing_items=missing_items,
            )
            self.pending_orders[cust_id] = pending

            provisional = None
            if ready_items:
                provisional = await self.hub.call_tool(
                    "calculate_bill", {"items": ready_items}, trace=trace
                )

            lines = [f"Ji {cust_nick}! Order check kar liya:"]
            if recalled_notes:
                lines.extend(recalled_notes)

            if ready_items:
                lines.append("\n✅ *Available Items:*")
                for it in ready_items:
                    lines.append(
                        f"• {it['name']} × {it['qty']} = ₹{it['unit_price'] * it['qty']:.0f}"
                    )
                if provisional:
                    lines.append(f"Subtotal abhi: ₹{provisional['total']:.0f}")

            for m in missing_items:
                lines.append(
                    f"\n❌ *{m['requested_name']}* abhi *out of stock* hai (0 bacha hai)."
                )
                alts = m["alternatives"]
                if alts:
                    lines.append("💡 *Uski jagah yeh fresh options hain:*")
                    for idx, a in enumerate(alts[:3], start=1):
                        lines.append(f"  {idx}. {a['name']} — ₹{a['price']:.0f} ({a['stock']} in stock)")
                    lines.append(
                        f"\nKaunsa wala pack karun? (Jaise: *'{alts[0]['name'].split()[1]} de do'* ya *'rehne do'*)"
                    )

            return {
                "reply": "\n".join(lines),
                "mcp_trace": trace,
                "customer": customer,
                "pending_substitute": missing_items,
                "provisional_bill": provisional,
            }

        # Everything is in stock -> finalize immediately!
        return await self._finalize_order(customer, cust_nick, ready_items, [], trace, recalled_notes)

    async def _resolve_pending_order(
        self,
        customer: dict[str, Any],
        cust_nick: str,
        pending: PendingOrder,
        parsed: ParsedIntent,
        trace: list[dict[str, Any]],
    ) -> dict[str, Any]:
        cust_id = customer["id"]
        lower = parsed.raw_text.lower()
        final_items = list(pending.ready_items)
        out_of_stock_ids = [m["product_id"] for m in pending.missing_items]

        if not parsed.skip_substitute:
            for m in pending.missing_items:
                alts = m["alternatives"]
                if not alts:
                    continue
                chosen = None
                for a in alts:
                    # Match by any meaningful word in brand or product name
                    words = [w.lower() for w in (a["name"] + " " + a["brand"]).replace("'", "").split() if len(w) > 2]
                    if any(w in lower.replace("'", "") for w in words):
                        chosen = a
                        break
                if chosen is None:
                    # Default to top recommended substitute if user said "haan de do / pack kar do"
                    chosen = alts[0]

                final_items.append(
                    {
                        "product_id": chosen["id"],
                        "name": chosen["name"],
                        "qty": m["qty"],
                        "unit": chosen["unit"],
                        "unit_price": chosen["price"],
                    }
                )

        self.pending_orders.pop(cust_id, None)

        if not final_items:
            return {
                "reply": f"Theek hai {cust_nick}, order cancel kar diya hai. Jab chahiye tab bataiyega!",
                "mcp_trace": trace,
                "customer": customer,
            }

        return await self._finalize_order(customer, cust_nick, final_items, out_of_stock_ids, trace)

    async def _finalize_order(
        self,
        customer: dict[str, Any],
        cust_nick: str,
        items: list[dict[str, Any]],
        out_of_stock_ids: list[str],
        trace: list[dict[str, Any]],
        recalled_notes: list[str] | None = None,
    ) -> dict[str, Any]:
        cust_id = customer["id"]
        newly_low_ids = list(out_of_stock_ids)

        # 1. Deduct inventory via Inventory MCP
        for it in items:
            upd = await self.hub.call_tool(
                "update_inventory",
                {"product_id": it["product_id"], "delta": -int(it["qty"])},
                trace=trace,
            )
            if upd.get("is_low_stock") and it["product_id"] not in newly_low_ids:
                newly_low_ids.append(it["product_id"])

        # 2. Generate bill via Billing MCP
        bill = await self.hub.call_tool(
            "generate_bill",
            {"customer_id": cust_id, "items": items, "payment_mode": "UPI/Cash"},
            trace=trace,
        )

        # 3. Record purchase in Customer Memory MCP
        await self.hub.call_tool(
            "record_purchase",
            {"customer_id": cust_id, "bill_id": bill["bill_id"], "items": items},
            trace=trace,
        )

        # 4. Flag low-stock products & draft supplier reorder messages if needed
        low_res = await self.hub.call_tool("get_low_stock_products", {}, trace=trace)
        low_items = low_res.get("low_stock_products", [])

        drafts = []
        if newly_low_ids:
            draft_res = await self.hub.call_tool(
                "draft_reorder_message", {"product_ids": newly_low_ids}, trace=trace
            )
            drafts = draft_res.get("drafts", [])

        reply_parts = []
        if recalled_notes:
            reply_parts.extend(recalled_notes)
        reply_parts.append(f"Done {cust_nick}! Aapka order pack ho raha hai. 🙌\n")
        reply_parts.append(bill["receipt_text"])

        if newly_low_ids or drafts:
            reply_parts.append("\n---")
            reply_parts.append("🔔 *Kirana Uncle Auto-Alerts:*")
            for p in low_items:
                if p["id"] in newly_low_ids:
                    status = "OUT OF STOCK (0)" if p["stock"] == 0 else f"Low Stock ({p['stock']} left)"
                    reply_parts.append(f"• {p['name']}: {status}")
            for d in drafts:
                reply_parts.append(
                    f"• 📩 Reorder draft ready for *{d['supplier_name']}* ({d['draft_id']})"
                )

        return {
            "reply": "\n".join(reply_parts),
            "mcp_trace": trace,
            "customer": customer,
            "bill": bill,
            "low_stock_alerts": low_items,
            "supplier_drafts": drafts,
        }
