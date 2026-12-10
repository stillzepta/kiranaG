# MVP product prompt

Build on the existing KiranaG Python application to deliver a browser-based ordering assistant for one neighborhood kirana store. Keep the FastAPI chat, SQLite data store, and four real MCP servers connected over stdio. Use the existing demo as a regression baseline and update its expectations as checkout behavior changes.

## Customer experience

Accept casual Hinglish orders with mixed numeric and spoken quantities, aliases such as “doodh,” and references such as “pichli baar wala biscuit.” Use the selected demo customer’s purchase history to resolve a reference. If the product, pack size, or purchase reference is unclear, ask a short question and preserve the cart. Show exact quantities, prices, and stock constraints. Offer alternatives that can fill the requested quantity. Ask the customer to choose among ambiguous options, skip an item, or cancel the cart. After resolving the cart, show a final itemized quote and wait for explicit confirmation.

## MCP and data behavior

- Inventory MCP resolves aliases, checks availability, offers quantity-aware substitutes, and returns low-stock products.
- Customer Memory MCP resolves the selected customer's identity and returns relevant purchase history.
- Billing MCP calculates totals from catalog prices in integer paise and owns the confirmed checkout transaction. Aggregate duplicate products, reject invalid quantities, recheck stock and quote prices, and persist the bill, inventory deductions, and purchase history atomically. A stable checkout ID returns the original receipt on retry.
- Supplier MCP prepares editable reorder drafts grouped by supplier. Expose drafts in the shopkeeper dashboard for review. Sending WhatsApp messages is outside the MVP.
- Keep business rules in code. If adding a model, use it to interpret orders and follow-up messages, with typed inputs and deterministic validation for MCP operations.

## Acceptance

Start with a seeded, disposable demo database. Submit “Bhaiya, 2 Maggi, ek doodh, aur woh wala biscuit jo pichli baar liya tha” as Rahul. Recall Good Day and offer eligible substitutes. Select Mom’s Magic, verify the ₹76 quote, then confirm. Verify one bill, inventory deductions, the new purchase-history entry, low-stock alerts, and supplier drafts in the dashboard. Cover invalid and ambiguous replacements, cancellation, changed stock, and duplicate confirmation. Document setup and the demo commands in the README.
