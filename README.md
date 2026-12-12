# TransitSplit — Cross-Border Group Settlement Engine

TransitSplit is a cross-border group bill-splitting and settlement platform built with **Flask**, **SQLite**, and **Stripe Sandbox**. It eliminates single-payer float and manual reconciliation by generating exact minor-unit per-participant payment links, tracking webhook-verified settlements, and locking bookings automatically once 100% of shares are paid.

## Core Architecture & Workflow

```
Architect (AI / Manual / Splitwise) → Share Links (Stripe Checkout / Payment Links) → Webhook Settlement → Booking Lock
```

1. **Configure (`01 · Split Configurator`):** Enter a trip or group expense in overseas currencies (`USD`, `EUR`, `GBP`, `SGD`, `CAD`, `AUD` — never `INR`), add participants with mandatory email and international phone (`country_code` + `phone_number`), and preview exact integer-cent shares (weighted or equal).
2. **Share Links (`02 · Participant Shares & Links`):** TransitSplit creates a Stripe `Customer` per participant and issues an isolated **Stripe Checkout Session** or **Stripe Payment Link** (`Price` + `PaymentLink`) with `booking_id`, `share_id`, and `attempt_ref` metadata + `client_reference_id`.
3. **Webhook Settlement & Notifications (`03 · Live Settlement`):** Signed Stripe webhooks (`checkout.session.completed`, `checkout.session.async_payment_succeeded`, `checkout.session.async_payment_failed`, `payment_intent.succeeded`, `payment_intent.payment_failed`, `charge.refunded`) update share statuses with `event.id` deduplication and stale-attempt (`refid`) filtering, triggering live customer notifications.
4. **Booking Lock & Guardrails:**
   - Bookings remain `OPEN — AWAITING SHARES` until every share is `paid`, then transition to `LOCKED — SETTLED`.
   - Standard users can **Edit** or **Delete** a split only when `paidcount == 0` (backend enforces `409 Conflict` once any share is paid; superseded Stripe Payment Links are deactivated with `active=False`).

## Connected AI Agents

- **Split Architect (`POST /api/agents/parse-split`):** Parses natural-language prompts into structured titles, overseas currencies, and participant rows (with deterministic regex fallback when LLM keys are absent).
- **Settlement Guard (`POST /api/agents/plan-settlement`):** Evaluates active shares, recommends payment surfaces, flags failed-share re-issue candidates, and checks `paidcount == 0` edit/delete eligibility.
- **Settlement Concierge (`POST /api/agents/nudge/<booking_id>`):** Generates tailored, copy-ready reminder messages and powers one-click **Email + Phone** reminders (`POST /api/shares/<share_id>/remind` and `POST /api/bookings/<booking_id>/remind-all`).

## Splitwise Integration & Auto-Sync

- Pluggable `ExternalLedgerProvider` + `SplitwiseAdapter` supports Splitwise OAuth 2.0 (`GET /api/v3.0/get_current_user`, `get_groups`, `get_expenses`) as well as a **Demo Login & Sync** fallback when OAuth credentials are unset.
- Idempotent syncing via `external_sync_items` (`UNIQUE(user_id, provider, external_id)` + `external_hash`) prevents duplicate imports.

## Customer vs. Admin Capabilities

- **Customer Workspace:** Strict auth gate (email/password + optional Google Sign-In + Splitwise Demo Login), multi-split switcher, live payment notifications, inline contact editing, and hidden raw system logs (`showLogs = false` by default).
- **Admin Dashboard:** Protected by `admin_required` (`401`/`403`), providing user inspection, cross-user activity/webhook logs, Splitwise connection inspection (`GET /api/admin/splitwise-connections`), and audited admin split deletion (`DELETE /api/admin/bookings/<booking_id>`).

## Local Setup

```bash
cd transitsplit
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Fill in your Stripe Sandbox keys in .env
python app.py
```

Forward Stripe Sandbox webhooks locally:

```bash
stripe listen \
  --events checkout.session.completed,checkout.session.async_payment_succeeded,checkout.session.async_payment_failed,payment_intent.succeeded,payment_intent.payment_failed,charge.refunded \
  --forward-to localhost:5000/webhooks/stripe
```

## Render Deployment & Environment Variables

`Procfile` (`web: gunicorn app:app`) and `requirements.txt` are included for Render. Configure these environment variables in your host (never commit real secrets):

| Variable | Purpose |
| :--- | :--- |
| `STRIPE_SECRET_KEY` | Stripe Sandbox secret key (`sk_test_...` or `rk_test_...`) |
| `STRIPE_WEBHOOK_SECRET` | Stripe webhook signing secret (`whsec_...`) |
| `FLASK_SECRET_KEY` | Session signing secret |
| `APP_BASE_URL` | Public base URL (e.g. `https://your-app.onrender.com`) |
| `GOOGLE_CLIENT_ID` | Optional Google OAuth client ID |
| `OPENAI_API_KEY` / `GEMINI_API_KEY` | Optional LLM keys (deterministic fallbacks built in) |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASS`, `SMTP_FROM` | Optional SMTP credentials for live email reminders |
| `SPLITWISE_CLIENT_ID`, `SPLITWISE_CLIENT_SECRET`, `SPLITWISE_REDIRECT_URI` | Optional Splitwise OAuth 2.0 credentials |
