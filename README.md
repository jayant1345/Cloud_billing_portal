# CloudBill Portal

A full-stack **Python (Flask + SQLAlchemy + PostgreSQL)** Client Cloud Infrastructure & AI Usage Billing and Payment Portal — designed with a refined, light-mode architectural UI crafted via **Google Stitch MCP**.

[![Repository](https://img.shields.io/badge/GitHub-Cloud__billing__portal-0F766E?style=flat-square&logo=github)](https://github.com/jayant1345/Cloud_billing_portal)
[![Python](https://img.shields.io/badge/Python-3.11%2B-0F766E?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![Flask](https://img.shields.io/badge/Flask-3.1-0F172A?style=flat-square&logo=flask&logoColor=white)](https://flask.palletsprojects.com/)
[![Railway](https://img.shields.io/badge/Deploy-Railway-0F766E?style=flat-square&logo=railway&logoColor=white)](https://railway.com/)

---

## Key Capabilities

- **Light Architectural Design System (`DESIGN.md`):** Luminous porcelain canvas (`#F8FAFC`), alabaster cards (`#FFFFFF`), 1px hairline borders (`#E2E8F0`), `Geist` + tabular `JetBrains Mono` typography, and Deep Coastal Teal (`#0F766E`) accents.
- **Railway GraphQL Usage Sync (`services/railway_client.py`):** Queries `https://backboard.railway.com/graphql/v2` for monthly CPU, Memory, Network Egress, and Volume usage per project. Automatically uses deterministic **Mock Mode** when `RAILWAY_API_TOKEN` is empty.
- **AI Token Metering & Monthly Reconciliation (`services/ai_usage_service.py`):**
  - Exposes `POST /api/usage/ai` secured by the `X-Ingest-Key` header to log `{project_id, api_key_label, model_name, prompt_tokens, output_tokens}` and calculate `cost_usd` from `AIRateCard`.
  - Built-in monthly reconciliation helper compares `sum(ai_usage_logs)` against a manual Google AI Studio console total and records adjustments automatically.
- **Exact Monthly Billing Engine (`services/billing_engine.py`):**
  ```text
  Project Total (INR) = (Railway_USD + AI_Studio_USD) * USD_TO_INR_RATE * (1 + markup_pct / 100)
                        + monthly_dev_fee_inr

  Invoice Total (INR) = sum(Project Totals) + sum(One-Time Dev Items) + GST (if enabled for client)
  ```
- **Unified Payment Gateway (`services/payment_gateway.py`):**
  - Switch between **Razorpay** and **Cashfree** live from **Admin -> Settings** (`AppSetting`).
  - Automatic interactive **Mock Checkout** when gateway credentials are empty — dispatches real **HMAC-SHA256 signed webhooks** through `/webhooks/razorpay` and `/webhooks/cashfree`.
  - Invoices transition to `PAID` **strictly after cryptographic webhook verification**.
- **Public UUID Client Payment Portal & PDF Receipts:**
  - Unauthenticated clients access `/pay/<public_token>` via a UUID token to review project-wise breakdowns, pay via the active gateway, and download ReportLab PDF invoices or verified payment receipts (`/pay/<public_token>/receipt.pdf`).

---

## Project Structure

```text
Cloud_billing_portal/
├── app.py                        # Flask app factory, Admin/Public/Webhook routes
├── config.py                     # Environment config (PostgreSQL + SQLite fallback, Railway domain)
├── models.py                     # SQLAlchemy models (Client, Project, AIRateCard, AIUsageLog,
│                                 #   UsageSnapshot, Invoice, InvoiceItem, Payment, AppSetting)
├── seed.py                       # Idempotent seeder (2 clients, 3 projects, 5 Gemini cards, logs, invoices)
├── services/
│   ├── railway_client.py         # Railway GraphQL v2 client + Mock mode
│   ├── ai_usage_service.py       # POST /api/usage/ai blueprint + monthly reconciliation
│   ├── billing_engine.py         # Exact INR + FX + markup + dev fee + GST calculator
│   ├── payment_gateway.py        # Unified Razorpay & Cashfree providers + HMAC webhook verifier
│   └── pdf_service.py            # ReportLab PDF invoice & verified receipt generator
├── templates/
│   ├── login.html                # Session-authenticated admin sign-in
│   ├── admin/                    # Dashboard, Clients/Projects, Usage Sync, Rate Cards, Invoices, Settings
│   └── public/                   # Public /pay/<public_token> portal & Mock Checkout simulator
├── static/css/cloudbill.css      # Light architectural styles & micro-transitions
├── tests/verify_app.py           # End-to-end automated verification suite
├── Procfile                      # Gunicorn web process definition
├── railway.json                  # Railway Railpack build, startCommand & /health check config
├── DESIGN.md                     # Semantic light-theme design system specification
├── .env.example                  # Environment variable template
└── requirements.txt              # Python dependencies
```

---

## Environment Configuration

Copy `.env.example` to `.env` for local development or configure these variables in your **Railway Service -> Variables** tab:

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `DATABASE_URL` | Prod | Local SQLite | PostgreSQL URI (on Railway: `${{Postgres.DATABASE_URL}}`) |
| `FLASK_SECRET_KEY` | Prod | dev fallback | Strong random secret key for Flask sessions |
| `ADMIN_PASSWORD` | Yes | `admin123` | Administrator login password |
| `RAILWAY_API_TOKEN` | Optional | *(empty = Mock)* | Railway GraphQL API token for live infrastructure usage |
| `USD_TO_INR_RATE` | Optional | `86.50` | Default USD to INR conversion rate |
| `ACTIVE_GATEWAY` | Optional | `razorpay` | Default gateway (`razorpay` or `cashfree`) |
| `RAZORPAY_KEY_ID` | Optional | *(empty = Mock)* | Razorpay API Key ID |
| `RAZORPAY_KEY_SECRET` | Optional | *(empty = Mock)* | Razorpay API Key Secret |
| `RAZORPAY_WEBHOOK_SECRET` | Optional | mock secret | Razorpay HMAC-SHA256 webhook signing secret |
| `CASHFREE_APP_ID` | Optional | *(empty = Mock)* | Cashfree App ID |
| `CASHFREE_SECRET_KEY` | Optional | *(empty = Mock)* | Cashfree Secret Key |
| `CASHFREE_WEBHOOK_SECRET` | Optional | mock secret | Cashfree Base64 HMAC-SHA256 webhook signing secret |
| `INGEST_API_KEY` | Yes | dev key | Secret expected in `X-Ingest-Key` for `POST /api/usage/ai` |
| `APP_BASE_URL` | Optional | Auto-detected | Automatically uses `https://$RAILWAY_PUBLIC_DOMAIN` on Railway |

---

## Local Development Setup

```bash
# 1. Clone the repository
git clone https://github.com/jayant1345/Cloud_billing_portal.git
cd Cloud_billing_portal

# 2. Create and activate a virtual environment
python -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# macOS / Linux:
# source .venv/bin/activate

# 3. Install dependencies
pip install -r requirements.txt

# 4. Configure environment
cp .env.example .env

# 5. Seed sample clients, projects, Gemini rate cards, usage logs & invoices
python seed.py

# 6. Run end-to-end verification tests
python tests/verify_app.py

# 7. Start the development server
python app.py
```

Open `http://127.0.0.1:5000` and sign in with `ADMIN_PASSWORD`.

---

## Deploying to Railway

This repository is pre-configured for **Railway** (`railway.json`, `Procfile`, `ProxyFix`, and `/health` check):

1. **Provision PostgreSQL + Web Service via Railway CLI:**
   ```bash
   railway init --name Cloud_billing_portal
   railway add --database postgres --json
   railway add --service cloudbill-portal --json
   ```
2. **Wire PostgreSQL & App Variables:**
   ```bash
   railway variable set DATABASE_URL='${{Postgres.DATABASE_URL}}' --service cloudbill-portal
   railway variable set FLASK_SECRET_KEY='<strong-random-secret>' --service cloudbill-portal
   railway variable set ADMIN_PASSWORD='<your-admin-password>' --service cloudbill-portal
   railway variable set INGEST_API_KEY='<your-ingest-key>' --service cloudbill-portal
   railway variable set USD_TO_INR_RATE='86.50' --service cloudbill-portal
   railway variable set ACTIVE_GATEWAY='razorpay' --service cloudbill-portal
   ```
3. **Deploy & Generate Public Domain:**
   ```bash
   railway up --service cloudbill-portal --ci -m "Initial deploy"
   railway domain --service cloudbill-portal --json
   ```

On boot, Railway runs `python seed.py && gunicorn app:app --bind 0.0.0.0:$PORT --workers 2 --threads 4 --timeout 120`, automatically creating PostgreSQL tables and seeding initial sample records idempotently.

---

## API & Webhook Reference

### Log AI Token Usage (`POST /api/usage/ai`)
```bash
curl -X POST https://<your-domain>/api/usage/ai \
  -H "Content-Type: application/json" \
  -H "X-Ingest-Key: <INGEST_API_KEY>" \
  -d '{
    "project_id": 1,
    "api_key_label": "kaveri-ledger-prod",
    "model_name": "gemini-2.5-flash",
    "prompt_tokens": 1200000,
    "output_tokens": 350000
  }'
```

### Payment Webhooks
- **Razorpay:** `POST /webhooks/razorpay` — verified via `X-Razorpay-Signature` (hex HMAC-SHA256 of raw request body).
- **Cashfree:** `POST /webhooks/cashfree` — verified via `x-webhook-signature` + `x-webhook-timestamp` (Base64 HMAC-SHA256).

### Health Check
- `GET /health` — returns JSON with active gateway, mock/live status, and current FX rate.
