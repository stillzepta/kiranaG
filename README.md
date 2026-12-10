# Apna Kirana AI — MCP-Powered Kirana Store Agent

An AI agent for neighbourhood Indian kirana stores that understands casual **Hinglish** WhatsApp orders, remembers regular customers' past purchases, checks stock, suggests substitutes when an item is out of stock, generates itemized bills, flags low-stock products, and drafts WhatsApp reorder messages to suppliers — all connected through **4 real MCP servers** over `stdio`.

## Architecture (4 MCP Servers)

1. **`kirana-inventory`** ([mcp_servers/inventory_server.py](mcp_servers/inventory_server.py))
   - `search_product`, `check_availability`, `update_inventory`, `get_low_stock_products`, `suggest_alternatives`, `list_inventory`
2. **`kirana-billing`** ([mcp_servers/billing_server.py](mcp_servers/billing_server.py))
   - `calculate_bill`, `generate_bill`, `get_bill`, `list_recent_bills`
3. **`kirana-customer-memory`** ([mcp_servers/customer_memory_server.py](mcp_servers/customer_memory_server.py))
   - `get_customer_profile`, `get_purchase_history`, `recall_last_item`, `record_purchase`
4. **`kirana-supplier`** ([mcp_servers/supplier_server.py](mcp_servers/supplier_server.py))
   - `get_supplier_for_product`, `draft_reorder_message`, `list_reorder_drafts`, `mark_draft_sent`

## Quick Start

### 1. Run the WhatsApp-Style Web UI + Live MCP Dashboard
```bash
cd /Users/dhairya/Desktop/kirana-store-agent
.venv/bin/python run_demo.py
```
Open `http://127.0.0.1:8000` in your browser.

### 2. Run the Terminal CLI Chat
```bash
.venv/bin/python cli_chat.py
```

### 3. Run the End-to-End Demo Test
```bash
.venv/bin/python tests/test_demo_flow.py
```

### 4. Live Demo Challenge Flow
Try sending as **Rahul Sharma (`9876543210`)**:
1. `"Bhaiya, 2 Maggi, ek doodh, aur woh wala biscuit jo pichli baar liya tha."`
   - Recalls **Britannia Good Day Butter Biscuit** from Rahul's purchase history, detects it is **out of stock**, quotes available items (`2× Maggi + 1× Amul Taaza Doodh = ₹56`), and suggests substitutes (**Sunfeast Mom's Magic**, **Parle-G Gold**, **Britannia Marie Gold**).
2. `"Haan Mom's Magic de do"`
   - Deducts inventory, generates **BILL-1002** (`₹76`), updates Rahul's memory, flags **Amul Taaza Milk** (`3 left`) & **Good Day** (`0 left`) as low-stock, and drafts WhatsApp reorder messages to **Gupta Wholesale** and **Amul Dairy**.
