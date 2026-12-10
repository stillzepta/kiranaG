# KiranaG product roadmap

The MVP serves one store and demonstrates a real sale in the browser. The judge acts as a seeded returning customer. The shopkeeper sees the receipt, inventory changes, and supplier drafts in the demo dashboard.

| Milestone | Work | Exit criteria |
| --- | --- | --- |
| 1. Reproducible baseline | Keep the existing web chat, SQLite seed data, four stdio MCP servers, and tool trace. Document clone, setup, startup, and isolated test commands. | A fresh checkout can run the seeded judge scenario. |
| 2. Order understanding | Resolve Hinglish quantities, aliases, pack sizes, and purchase references. Preserve the cart during clarification. Offer substitutes that cover the requested quantity. Clarify ambiguous choices and distinguish skipping an item from cancelling the cart. | The judge can vary quantities, reject a substitute, or ask for a different pack size. |
| 3. Quote and checkout | Quote catalog prices in paise. Require confirmation of the final itemized cart. Add an idempotent Billing MCP checkout that aggregates duplicate lines, rechecks stock and prices, and writes stock, bill, and purchase history in one SQLite transaction. Return a revised quote if stock or price changed. | Checkout failure leaves all records intact, a repeated confirmation returns the original bill, and concurrent checkouts cannot oversell. |
| 4. Shopkeeper workflow | Show stock counts, low-stock thresholds, recent bills, and supplier drafts separately from customer chat. Deduplicate drafts on checkout retries. | A completed demo order surfaces the expected alerts and an editable reorder draft for each affected supplier. |
| 5. Demo readiness | Run the seeded happy path and failure cases against a disposable database. Add a demo reset command and rehearse with a second customer. | The demo can be repeated safely and finishes with a visible bill, stock movement, updated history, and draft. |
| 6. After the MVP | Add WhatsApp ingress and customer identity verification, staff authentication, backups, recovery, and monitoring. Evaluate an optional model for broader Hinglish coverage using a fixed order benchmark. | Pilot with one store after the end-to-end checks pass and staff can review operational changes. |

## Demo acceptance checklist

- Rahul asks for two Maggi, one milk, and the biscuit he bought last time. The agent recalls Good Day, shows that it is out of stock, and offers Mom’s Magic among the eligible options.
- Rahul selects Mom’s Magic. The target MVP shows ₹76, then waits for confirmation before changing the database.
- After confirmation, one bill appears. Maggi drops from 18 to 16 and milk from 4 to 3. Rahul’s purchase history includes Mom’s Magic.
- The dashboard shows the low-stock milk and an out-of-stock Good Day alert, together with supplier reorder drafts.
- Alternate runs cover cancellation, unclear choices, insufficient substitute quantities, stock changing after a quote, and repeated confirmation.
