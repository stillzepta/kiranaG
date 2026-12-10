# Apna Kirana AI — MCP-Powered Kirana Store Agent

A browser-based ordering assistant and shopkeeper dashboard for a neighbourhood Indian kirana store, powered by **4 real MCP servers** connected over `stdio`, SQLite persistence with integer-paise pricing, and atomic checkout transactions.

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
    WA["WhatsApp (Meta Cloud API): /webhooks/whatsapp"]
    OWNER["Shopkeeper (/owner): Stock, Bills, Supplier & Udhaar"]

    CART["Normalize Phone and Load 1-Hour SQLite Cart"]
    NLU["KiranaAgent: Hinglish NLU + Optional DeepSeek with Customer Memory"]
    INTENT{"Intent Routing"}
    MCP["4 MCP Servers (stdio): Memory, Inventory, Billing, Supplier"]
    QUOTE["Provisional Integer-Paise Quote (quote_id) + Proposed Substitutes"]

    GATE{"Explicit Confirmation Gate"}
    MODIFY["Modify Cart, Pick Substitute, or Skip Item"]
    CANCEL["Cancel Cart or 3 Silent Call Retries"]
    CHECKOUT["Atomic checkout_quote: Recheck Stock, Deduct Inventory, Create BILL-xxxx"]

    PAY["Web: Take Away or Deliver Now -> UPI QR or Shop Udhaar"]
    REPLY["Phone Call (Polly.Aditi TTS + Hangup) / WhatsApp Receipt"]
    SYNC["SQLite + Supabase Sync -> Live /owner Alerts, Low-Stock Drafts & Udhaar Review"]

    WEB --> CART
    CALL --> CART
    WA --> CART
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
    OWNER -->|"Restock, Send Supplier Drafts, Review Udhaar"| SYNC
```

1. **Entry & Customer Identity:** Customers enter through Web Chat (`/`, `/customer` — text, Quick-Add, or browser mic via `/api/voice/stt`), Twilio Voice (`/voice/incoming` → `/voice/gather`), or Meta WhatsApp (`/webhooks/whatsapp`), while shopkeepers manage store operations at `/owner`.
2. **Language Understanding & Memory:** `KiranaAgent` loads any active 1-hour SQLite cart, parses with local Hinglish NLU (`agent/hinglish_nlu.py`), and optionally invokes DeepSeek (`agent/deepseek_client.py`) with catalog names and customer memory (recent bills, frequent items, and recent chat) to route orders, past-order recall, recipe ingredients, suggestions, or stock checks.
3. **Authoritative MCP Execution:** `MCPHub` calls the 4 `stdio` MCP servers (`kirana-customer-memory`, `kirana-inventory`, `kirana-billing`, `kirana-supplier`) to resolve history, match aliases, propose in-stock substitutes, and generate an integer-paise quote (`calculate_bill`) bound to a `quote_id`.
4. **Explicit Confirmation Gate:** No order is placed until the customer confirms (`Confirm`, `"haan"`, `"confirm"`, or keypad `1`). Adding items or choosing a substitute refreshes the quote; `"cancel"` or 3 silent call retries clear or end the session without checkout.
5. **Fulfillment, Payment & Owner Sync:** `checkout_quote` atomically commits the bill and deducts stock. Web customers choose **Take Away** or **Deliver Now**, then settle via **UPI QR** (`/api/payments/upi`) or **Shop Udhaar** (`/api/payments/udhaar`); phone callers hear the receipt via `Polly.Aditi` before hangup. Bills, chats, Udhaar balances, low-stock supplier drafts, and notifications sync across SQLite and Supabase to `/owner`.

## Setup

```bash
git clone https://github.com/stillzepta/kiranaG.git
cd kiranaG
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

## Demo & Test Commands

### 1. Run the Web UI & Shopkeeper Dashboard
```bash
.venv/bin/python run_demo.py
```

Open [the browser chatbot](http://127.0.0.1:8000). To rehearse with fresh data, run `KIRANA_DB_PATH="$(mktemp -d)/demo.db" .venv/bin/python run_demo.py`.

### 2. Live Demo Flow (as Rahul Sharma — `9876543210`)
1. **Order:** `"Bhaiya, 2 Maggi, ek doodh, aur woh wala biscuit jo pichli baar liya tha."`
   - Recalls **Britannia Good Day Butter Biscuit (75g)** from Rahul's history, sees it is out of stock, and offers quantity-aware substitutes (**Britannia Marie Gold**, **Sunfeast Mom's Magic**, **Parle-G Gold**).
2. **Choose Substitute:** `"Mom's Magic"`
   - The agent proposes Mom’s Magic in the first quote. Typing a substitute name shows a new quote before confirmation. With Mom’s Magic, the cart shows the **₹76** itemized quote (`2× Maggi ₹28 + 1× Amul Taaza ₹28 + 1× Mom's Magic ₹20`), and waits for explicit confirmation.
3. **Confirm:** `"Confirm"`
   - Runs atomic `checkout_quote` via Billing MCP, generates **BILL-1002**, deducts inventory (`Maggi` 8→6, `Amul Taaza` 4→3, `Mom's Magic` 14→13), records purchase history, flags low-stock alerts, and creates editable supplier reorder drafts in the **Supplier Drafts** tab.

### 3. Run the Terminal CLI
```bash
.venv/bin/python cli_chat.py
```

### 4. Connect to Real WhatsApp (Open-Source QR Bridge)
In a second terminal (while `run_demo.py` is running on port `8000`):
```bash
cd /Users/dhairya/Desktop/kirana-store-agent/whatsapp_bridge
npm install
DEMO_CUSTOMER=9876543210 npm start
```
Scan the QR code in **WhatsApp → Linked Devices → Link a Device**, then send `"Bhaiya, 2 Maggi, ek doodh, aur woh wala biscuit jo pichli baar liya tha."` on WhatsApp! (Set `DEMO_CUSTOMER` only if you want any incoming WhatsApp number to use Rahul's seeded demo history; omit it to use each sender's own 10-digit phone number.)

Alternatively, `server.py` also exposes:
- **Twilio WhatsApp Sandbox Webhook** at `POST /webhook/twilio` (receives `application/x-www-form-urlencoded` `From`/`Body` and returns TwiML XML; set `DEMO_CUSTOMER=9876543210` if you want any WhatsApp number to use Rahul's demo history).
- **Meta WhatsApp Cloud API Webhook** at `GET/POST /webhook/whatsapp` (configured via `WHATSAPP_VERIFY_TOKEN`, `WHATSAPP_ACCESS_TOKEN`, and `WHATSAPP_PHONE_NUMBER_ID`).

### 5. Run Acceptance & Regression Tests
```bash
.venv/bin/python tests/test_demo_flow.py
```

## Connect WhatsApp Cloud API

WhatsApp calls the FastAPI webhook, which uses the same agent and four local MCP
servers as browser chat. Deploy the repo with a persistent SQLite volume and one
application worker for the demo carts. GitHub stores the code. The running
FastAPI process hosts the webhook and starts the MCP processes.

1. In Meta's WhatsApp API Setup, add your phone as a test recipient and send a
   sample message. Copy the test sender's **Phone Number ID**, the access token,
   and the Meta app secret.
2. Set these variables in your shell or hosting platform's secret settings.
   The launcher reads the process environment.

   | Variable | Value |
   | --- | --- |
   | `WHATSAPP_VERIFY_TOKEN` | A random string you create and also enter in Meta |
   | `WHATSAPP_APP_SECRET` | Meta app secret for webhook signature verification |
   | `WHATSAPP_ACCESS_TOKEN` | Cloud API bearer token |
   | `WHATSAPP_PHONE_NUMBER_ID` | Test or registered sender's Phone Number ID |
   | `WHATSAPP_GRAPH_VERSION` | Graph API version shown in Meta's sample request, including the leading `v` |
   | `WHATSAPP_DEMO_SENDER` | Optional verified tester's WhatsApp number with country code and digits only, mapped to Rahul's demo profile |

3. Run `.venv/bin/python run_demo.py`. Configure your HTTPS tunnel or reverse
   proxy to expose only `/webhooks/whatsapp`. Keep the demo's browser, state,
   and reset routes private.
4. Set Meta's callback to `https://YOUR-HOST/webhooks/whatsapp`, enter the verify
   token and subscribe to the `messages` webhook field.
5. Message the test number from the configured tester phone. Send the demo order,
   then `Mom's Magic`, then `Confirm`. The same ₹76 checkout should return as
   a WhatsApp receipt and appear under Bills in the browser.

For registered non-demo customers, store the phone as WhatsApp sends it
(country code and digits only). Unregistered numbers are directed to the
shopkeeper. Text replies are supported. Supplier drafts remain in the dashboard.
Incoming message IDs are stored in SQLite to avoid reprocessing repeat callbacks.
If a worker stops midway through handling a new order, check the dashboard
before asking the customer to retry their confirmation.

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
4. [vercel.json](vercel.json) proxies `/api/*`, `/voice/*`, `/webhook/*`, `/webhooks/*`,
   and `/health` from Vercel to the Cloud Run backend while serving `/`, `/customer`,
   and `/owner` statically from `web/`.

## Online Udhaar repayments

On Cloud Run, set `KIRANA_UPI_ID` to the shop’s registered UPI address and
`KIRANA_OWNER_PAYMENT_TOKEN` to a private verification code. Customers tap
**Pay Udhaar**, open a UPI app, and submit their transaction reference.
The shopkeeper checks the reference and amount against the shop’s UPI account
and enters the private code to verify the payment in the owner dashboard.
