# Apna Kirana AI — MCP-Powered Kirana Store Agent

A browser chatbot and shopkeeper dashboard for a neighbourhood Indian kirana store. The demo store is named Local Kirana Store. Customers can order in Hinglish, choose substitutes, and review their bills. Shopkeepers can check inventory, see new orders and payment status, and prepare supplier reorders.

The browser chatbot is the MVP ordering channel. WhatsApp is outside the MVP. Phone ordering is available through the optional Twilio Voice adapter.

## Technology

| Technology | Role |
| --- | --- |
| DeepSeek API | Interprets casual Hinglish orders and uses catalog and purchase context to understand requests. The built-in Hinglish parser also handles the demo order. |
| Supabase | Syncs chat messages, customer records and udhaar balances, bills, and owner notifications through PostgREST. |
| SQLite | Stores inventory, carts, purchase history, and supplier drafts, and keeps stock deductions and billing in one transaction. Prices use integer paise. |
| FastAPI and MCP | FastAPI runs the agent and connects it to four MCP servers over `stdio`. |
| Vercel and Google Cloud Run | Vercel serves the browser app and forwards API requests to FastAPI on Cloud Run. |

## Architecture (4 MCP Servers)

1. **`kirana-inventory`** ([mcp_servers/inventory_server.py](mcp_servers/inventory_server.py))
   - Resolves Hinglish aliases (`doodh`, `maggi`, `cheeni`), detects ambiguous matches, checks availability, offers quantity-aware substitutes (`suggest_alternatives(product_id, quantity)`), and flags low-stock products.
2. **`kirana-customer-memory`** ([mcp_servers/customer_memory_server.py](mcp_servers/customer_memory_server.py))
   - Resolves customer identity (`get_customer_profile`), retrieves purchase history (`get_purchase_history`), and recalls vague references (`recall_last_item` for *"pichli baar wala biscuit"*).
3. **`kirana-billing`** ([mcp_servers/billing_server.py](mcp_servers/billing_server.py))
   - Calculates quotes from catalog prices in integer paise (`calculate_bill`, aggregating duplicates and rejecting invalid quantities).
   - Owns the atomic confirmed checkout (`checkout_quote` with stable `quote_id` idempotency): rechecks stock & prices, persists bill, deducts inventory, and records purchase history in one SQLite transaction.
4. **`kirana-supplier`** ([mcp_servers/supplier_server.py](mcp_servers/supplier_server.py))
   - Prepares editable reorder drafts grouped by supplier (`draft_reorder_message`, `update_reorder_draft`, `list_reorder_drafts`) for review in the shopkeeper dashboard.

## End-to-End Userflow

```mermaid
flowchart TD
    WEB["Web Chat (/customer): 10-digit login, Hinglish text, Quick-Add, Mic STT"]
    CALL["Phone Call (Twilio): /voice/incoming and /voice/gather"]
    OWNER["Shopkeeper (/owner): Stock, Bills, Supplier & Udhaar"]

    CART["Normalize Phone and Load 1-Hour SQLite Cart"]
    NLU["KiranaAgent: DeepSeek API + Hinglish Parser with Customer Memory"]
    INTENT{"Intent Routing"}
    MCP["4 MCP Servers (stdio): Memory, Inventory, Billing, Supplier"]
    QUOTE["Provisional Integer-Paise Quote (quote_id) + Proposed Substitutes"]

    GATE{"Explicit Confirmation Gate"}
    MODIFY["Modify Cart, Pick Substitute, or Skip Item"]
    CANCEL["Cancel Cart or 3 Silent Call Retries"]
    CHECKOUT["Atomic checkout_quote: Recheck Stock, Deduct Inventory, Create BILL-xxxx"]

    PAY["Web: Take Away or Deliver Now -> UPI QR or Shop Udhaar"]
    REPLY["Phone Call Receipt via Text-to-Speech"]
    SYNC["SQLite + Supabase Sync -> Live /owner Alerts, Low-Stock Drafts & Udhaar Review"]

    WEB --> CART
    CALL --> CART
    CART --> NLU
    NLU --> INTENT
    INTENT -->|"Order, Recall, Recipe, Check"| MCP
    MCP --> QUOTE
    QUOTE --> GATE

    GATE -->|"Confirm / haan / keypad 1"| CHECKOUT
    GATE -->|"Add item or choose substitute"| MODIFY
    MODIFY --> MCP
    GATE -->|"Cancel or timeout"| CANCEL

    CHECKOUT --> PAY
    CHECKOUT --> REPLY
    CHECKOUT --> SYNC
    PAY --> SYNC
    OWNER -->|"Review Stock, Supplier Drafts, and Udhaar"| SYNC
```

1. Customers order from the browser chatbot at `/` or `/customer` using text, Quick-Add, or the microphone. Shopkeepers open the dashboard at `/owner`.
2. The agent loads the customer's active cart and uses the DeepSeek API or the built-in Hinglish parser to understand the request. MCP tools look up past purchases, match items, and propose available substitutes.
3. Customers choose a substitute or skip the unavailable item. Billing MCP calculates a fresh quote tied to a `quote_id`. Once the customer confirms, checkout rechecks stock and prices, saves the bill, and deducts inventory in a single SQLite transaction.
4. The customer chooses **Take Away** or **Deliver Now**, then **Pay Online** or **Add to Udhaar**. The owner dashboard shows the order, payment status, and supplier drafts for low-stock items.

## Setup

```bash
git clone https://github.com/stillzepta/kiranaG.git
cd kiranaG
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

To use DeepSeek and your own Supabase project, set these in the backend environment or a local `.env` file.

| Variable | Value |
| --- | --- |
| `DEEPSEEK_API_KEY` | DeepSeek API key for the ordering assistant |
| `SUPABASE_URL` | Your Supabase project URL |
| `SUPABASE_KEY` | A Supabase API key with access to the app's tables |
| `KIRANA_DISABLE_SUPABASE` | Set to `1` for a local rehearsal using SQLite only |

## Demo & Test Commands

### 1. Run the Web UI & Shopkeeper Dashboard
```bash
.venv/bin/python run_demo.py
```

Open [the browser chatbot](http://127.0.0.1:8000). To rehearse with fresh data, run `KIRANA_DISABLE_SUPABASE=1 KIRANA_DB_PATH="$(mktemp -d)/demo.db" .venv/bin/python run_demo.py`. Open [the shopkeeper dashboard](http://127.0.0.1:8000/owner) in a second tab.

### 2. Live Demo Flow (as Rahul Sharma — `9876543210`)
1. **Order:** `"Bhaiya, 2 Maggi, ek doodh, aur woh wala biscuit jo pichli baar liya tha."`
   - Recalls **Britannia Good Day Butter Biscuit (75g)** from Rahul's history, sees it is out of stock, and offers quantity-aware substitutes (**Britannia Marie Gold**, **Sunfeast Mom's Magic**, **Parle-G Gold**).
2. **Choose Substitute:** `"Mom's Magic"`
   - After you choose Mom’s Magic, the cart shows the **₹76** itemized quote (`2× Maggi ₹28 + 1× Amul Taaza ₹28 + 1× Mom's Magic ₹20`), and waits for explicit confirmation.
3. **Confirm:** `"Confirm"`
   - Runs atomic `checkout_quote` via Billing MCP, generates **BILL-1002**, deducts inventory (`Maggi` 18→16, `Amul Taaza` 4→3, `Mom's Magic` 14→13), records purchase history, flags low-stock alerts, and creates editable supplier reorder drafts under **Supplier messages**. Open **Bills** to check the bill and **Customers** to check the purchase history.

### 3. Run the Terminal CLI
```bash
.venv/bin/python cli_chat.py
```

### 4. Run Acceptance and Regression Tests

```bash
KIRANA_DISABLE_SUPABASE=1 .venv/bin/python tests/test_demo_flow.py
```

## Turn-based phone ordering (Twilio Voice)

`POST /voice/incoming` greets the caller; `POST /voice/gather` accepts Twilio's
`SpeechResult` or keypad input. Twilio performs transcription with `<Gather>` and
reads the agent's responses with `<Say>`. The same KiranaAgent handles catalog,
cart, quotes, checkout, invoice, history, and supplier drafts through MCP.

Set these environment variables on Cloud Run / Render:

| Variable | Value |
| --- | --- |
| `TWILIO_AUTH_TOKEN` | Twilio account auth token, stored as a secret |
| `VOICE_PUBLIC_BASE_URL` | Exact external HTTPS origin, e.g. `https://kirana-backend-549894966197.asia-south1.run.app` (no path) |
| `VOICE_STT_LANGUAGE` | Default `en-IN`; test Hinglish transcription with your callers. `hi-IN` may produce Devanagari that needs the optional interpreter. |
| `VOICE_TTS_VOICE` | Default `Polly.Aditi`; use a Twilio-supported voice/language pair |
| `VOICE_TTS_LANGUAGE` | Default `en-IN` |
| `VOICE_DEMO_CALLER` | Optional specific tester's E.164 number, e.g. `+919876543210` |
| `VOICE_DEMO_CUSTOMER` | Customer identifier for that tester only; defaults to `9876543210` |

Run adapter tests with `.venv/bin/python tests/test_voice.py`. These tests use a
fake agent and do not change store data. A live Twilio call is still required to
validate recognition, pronunciation, phone-number eligibility, and latency.

## Deploy to Google Cloud Run & Connect Vercel

Use [Dockerfile](Dockerfile) to deploy a single-instance backend (`--workers 1`)
with an HTTPS URL:

1. Set your GCP project (with billing/credits linked) and enable the required APIs:
   ```bash
   gcloud config set project YOUR_PROJECT_ID
   gcloud services enable \
     run.googleapis.com \
     cloudbuild.googleapis.com \
     artifactregistry.googleapis.com \
     iamcredentials.googleapis.com
   ```
2. Deploy the backend to Cloud Run (replace `asia-south1` with `us-central1` if preferred):
   ```bash
   gcloud run deploy kirana-backend \
     --source . \
     --region asia-south1 \
     --memory 512Mi \
     --max-instances 1 \
     --min-instances 0 \
     --no-cpu-throttling \
     --allow-unauthenticated
   ```
3. Verify `/health` on the returned `https://...run.app` URL.
4. [vercel.json](vercel.json) forwards browser API requests and `/health` to Cloud Run. Vercel serves the chatbot and owner pages from `public/`.

## Online Udhaar repayments

On Cloud Run, set `KIRANA_UPI_ID` to the shop’s registered UPI address and
`KIRANA_OWNER_PAYMENT_TOKEN` to a private verification code. Customers tap
**Pay Udhaar**, open a UPI app, and submit their transaction reference.
The shopkeeper checks the reference and amount against the shop’s UPI account
and enters the private code to verify the payment in the owner dashboard.
