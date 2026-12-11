# TransitSplit

TransitSplit is a Flask and Stripe prototype for cross-border group bookings. An organizer creates one booking total, assigns it across participants, and gives each participant an individual Stripe payment surface. The booking becomes locked only after every share has been confirmed paid by a signed Stripe webhook.

## Problem

Overseas group bookings often require one organizer to pay the full amount upfront, then chase participants for reimbursement. TransitSplit separates the booking total into exact participant shares and gives the organizer a live view of pending, paid, failed, expired, and re-issued payments.

## What the prototype implements

- Exact integer minor-unit splitting, including weighted shares and zero-decimal currencies such as JPY.
- Stripe Checkout Sessions for one-time hosted participant payments.
- Stripe Payment Links backed by Stripe Prices for shareable participant links.
- Optional Stripe Customer creation when a participant email is supplied.
- `bookingid`, `shareid`, and `attempt` metadata on Stripe objects.
- Open-until-settled lifecycle: a split stays open until every share is paid.
- Signed webhook verification against the raw request body.
- `event.id` deduplication.
- Stale webhook protection when a share has been re-issued.
- File-backed local state in `data/state.json`.
- Live browser polling, safe unpaid-only deletion, reissue actions, and a settlement activity log.

## Architecture

```text
Browser UI
  │
  ├── POST /api/splits ───────────────┐
  │                                   ▼
  │                         Validate and split in minor units
  │                                   │
  │                                   ▼
  │                         Create Checkout or Payment Link
  │                                   │
  │                                   ▼
  ├── GET /api/bookings/<id> ◄── persisted booking state
  │
  └── POST /api/shares/<id>/reissue

Stripe ── signed POST /webhooks/stripe ──► verify, deduplicate, update share
                                                │
                                                ▼
                                      all shares paid → locked
```

## Local setup

```bash
cd transitsplit
python3 -m venv venv
source venv/bin/activate
pip install flask stripe python-dotenv
```

Create a local environment file:

```bash
cp .env.example .env
```

Use placeholders while preparing the file, then supply your own Stripe test-mode values locally:

```env
STRIPE_SECRET_KEY=<your_test_mode_secret>
STRIPE_WEBHOOK_SECRET=<your_local_webhook_signing_secret>
APP_BASE_URL=http://localhost:5000
```

Do not commit `.env` or real credentials.

## Run the app and Stripe CLI

Terminal 1:

```bash
source venv/bin/activate
python app.py
```

Open <http://localhost:5000>.

Terminal 2:

```bash
stripe listen --forward-to localhost:5000/webhooks/stripe
```

Copy the signing secret printed by Stripe CLI into `STRIPE_WEBHOOK_SECRET` and restart the Flask process.

## Demo cards

The UI exposes these Stripe test cards:

| Scenario | Card |
| --- | --- |
| Successful payment | `4242 4242 4242 4242` |
| Declined payment | `4000 0000 0000 0002` |
| 3DS authentication flow | `4000 0000 0000 3220` |

Use any future expiry date and valid CVC/ZIP values when requested.

## API routes

| Method | Route | Purpose |
| --- | --- | --- |
| `GET` | `/` | Render the operator UI. |
| `GET` | `/api/health` | Return non-sensitive readiness flags and counts. |
| `POST` | `/api/splits` | Validate the brief and create per-participant Stripe objects. |
| `GET` | `/api/bookings` | List saved split sessions for the switcher. |
| `GET` | `/api/bookings/<bookingid>` | Return booking, share, and lock state. |
| `DELETE` | `/api/bookings/<bookingid>` | Delete only when no share has been paid; otherwise return `409`. |
| `POST` | `/api/shares/<shareid>/reissue` | Re-issue an unpaid share. |
| `POST` | `/api/bookings/<bookingid>/shares/<shareid>/reissue` | Booking-scoped reissue route. |
| `POST` | `/webhooks/stripe` | Verify Stripe events and update share statuses. |

## Webhook and settlement integrity

The webhook handler reads `request.get_data()` before calling Stripe signature verification. It rejects missing or invalid signatures, tracks processed `event.id` values, and ignores duplicate deliveries. Stripe metadata identifies the booking, share, and payment attempt. If a share is re-issued, an event from an older attempt cannot overwrite the newer attempt.

The booking lock is derived only when at least one share exists and every share has status `paid`. A browser redirect alone does not lock the booking.

## Security and public-repository hygiene

- Keep Stripe credentials in `.env` only.
- Never place server secrets in templates, JavaScript, CSS, API responses, screenshots, or logs.
- Keep `data/` local; it contains runtime state and is ignored by Git.
- Review `git status`, `git diff`, terminal output, browser URLs, and screenshots before publishing.

## Tests

```bash
./venv/bin/python -m unittest discover -s tests -v
```

The test suite covers exact and weighted splitting, minimum-share validation, customer and Checkout creation, webhook signature rejection, reissue, stale-attempt protection, duplicate events, final locking, state reload, and frontend secret-prefix hygiene.

## Current prototype boundaries

The repository does not implement user authentication, a production database, booking inventory reservation, automated email delivery, refunds, disputes, tax calculation, fee calculation, or currency conversion. Stripe fees and FX costs are therefore not calculated by TransitSplit.
