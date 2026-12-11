# TransitSplit

Cross-border group booking split checkout and payment links powered by **Python**, **Flask**, and **Stripe** (`Checkout Sessions`, `Payment Links`, and signed **Webhooks**).

## Features
- **Exact Integer-Cent & Weighted Splitting**: Distributes totals across group members in minor units (including zero-decimal currencies like `JPY`) using largest-remainder allocation so zero cents are lost.
- **Dual Stripe Flows**: Supports both one-time **Checkout Sessions** (`locale="auto"`, optional `expires_at`) and reusable **Payment Links**, with deterministic `idempotency_key`s and `bookingid` / `shareid` metadata.
- **Webhook-Verified Settlement & Hard Lock Rule**: Verifies `Stripe-Signature` against raw request bytes (`request.get_data()`), deduplicates `event["id"]`, and locks the booking (`locked: true`) only once every share is confirmed `paid`.
- **Failure Recovery & Deadline Tracking**: Re-issue fresh payment links for declined/failed shares (`POST /api/bookings/<bookingid>/shares/<shareid>/reissue`), plus a server-side Stripe API sync fallback on **Refresh Now**.
- **Responsive UI**: Light/dark theme toggle, live share preview, currency guardrails, countdown timer, collapsible activity log, and one-click Stripe test-card copy helpers.

---

## Security & Public Repo Hygiene
- **Never commit `.env`**: `.gitignore` excludes `.env`, `venv/`, `__pycache__/`, and `*.pyc`.
- **No keys in code or frontend**: `STRIPE_SECRET_KEY` and `STRIPE_WEBHOOK_SECRET` are loaded exclusively from environment variables via `python-dotenv` in `app.py` and are never rendered into HTML, JavaScript, API responses, or logs.
- Use `.env.example` as a template with placeholder values only.

---

## Setup & Local Development

### 1. Create Virtual Environment & Install Dependencies
```bash
cd transitsplit
python3 -m venv venv
source venv/bin/activate
pip install flask stripe python-dotenv
```

### 2. Configure Environment Variables
Copy `.env.example` to `.env` and add your own Stripe **test** credentials:
```bash
cp .env.example .env
```

Edit `.env`:
```env
STRIPE_SECRET_KEY=sk_test_your_key_here
STRIPE_WEBHOOK_SECRET=whsec_your_webhook_secret_here
APP_BASE_URL=http://localhost:5000
```

### 3. Run the Flask App
```bash
python app.py
```
Open `http://localhost:5000` in your browser.

### 4. Forward Stripe Webhooks Locally
In a second terminal, run the Stripe CLI listener and copy the printed `whsec_...` signing secret into `.env` as `STRIPE_WEBHOOK_SECRET` (then restart `app.py`):
```bash
stripe listen \
  --events checkout.session.completed,checkout.session.async_payment_succeeded,checkout.session.async_payment_failed,payment_intent.succeeded,payment_intent.payment_failed \
  --forward-to localhost:5000/webhooks/stripe
```

---

## Running Tests
```bash
./venv/bin/python -m unittest discover -s tests -v
```

---

## API Endpoints
- `GET /` — Renders the TransitSplit UI.
- `GET /api/health` — Returns non-sensitive readiness flags (`stripe_configured`, `webhook_secret_configured`) and counts.
- `POST /api/splits` — Creates a booking split and per-member Stripe Checkout Sessions or Payment Links.
- `GET /api/bookings/<bookingid>` — Returns booking status, shares, counts, and `locked` state (supports `?sync=1` for manual Stripe API reconciliation).
- `POST /api/bookings/<bookingid>/shares/<shareid>/reissue` — Issues a new payment link/session for an unpaid or failed share.
- `POST /webhooks/stripe` — Verifies Stripe webhook signatures, deduplicates events, and updates share statuses.
