# TransitSplit workflow

TransitSplit turns one group booking total into individually payable Stripe shares, then keeps the booking state synchronized with Stripe webhooks.

## At a glance

```text
Browser form
    │ POST /api/splits
    ▼
Validate → convert to minor units → split exactly → create Stripe payment surfaces
    │
    ▼
Persist booking + pending shares in data/state.json
    │
    ├── Browser polls GET /api/bookings/<bookingid>
    ├── Participant pays through Checkout Session or Payment Link
    └── Stripe signs POST /webhooks/stripe
             │
             ▼
       Verify signature → deduplicate event → update share status
             │
             ▼
       All shares paid? → booking is locked
```

## 1. Configure the app

1. Create and activate the project virtual environment.
2. Install Flask, Stripe, and `python-dotenv`.
3. Copy `.env.example` to `.env` and set:
   - `STRIPE_SECRET_KEY` for server-side Stripe API calls.
   - `STRIPE_WEBHOOK_SECRET` for signed webhook verification.
   - `APP_BASE_URL` for Stripe return and redirect URLs.
4. Start the app with `python app.py`.
5. In a second terminal, forward the required Stripe events to `/webhooks/stripe` with the Stripe CLI.

Secrets are loaded only by `app.py`. They must not be copied into templates, JavaScript, CSS, API responses, or logs.

## 2. Build a split in the browser

The UI in `templates/index.html` and `static/app.js` is organized into three stages:

### Stage 01 — Split Configurator

The operator enters:

- Booking title.
- Total amount.
- ISO currency.
- Checkout hold window.
- Checkout Session or Payment Link mode.
- Participant names, optional emails, and optional weights.

The browser previews each share immediately. It uses the same largest-remainder allocation approach as the backend so displayed shares add up to the exact total, including zero-decimal currencies such as JPY.

Sample scenario buttons populate the form without contacting Stripe. The form submits only after local validation passes.

## 3. Create Stripe payment surfaces

`POST /api/splits` performs the authoritative validation:

1. Validate title, currency, mode, deadline, and participants.
2. Convert the total to integer minor units with `Decimal` rounding.
3. Split the total by equal or positive weighted shares.
4. Enforce the configured minimum Stripe charge per share.
5. Create one Stripe payment surface per participant:
   - Checkout mode creates a Checkout Session.
   - Link mode creates a Price and Payment Link.
6. Attach `bookingid`, `shareid`, and `attempt` metadata to Stripe objects.
7. Store the booking and pending shares.
8. Return the serialized booking to the browser with HTTP 201.

Each share contains its name, optional email, amount, payment URL, Stripe object ID, status, and attempt count.

## 4. Track the booking

After creation, the browser shows Stage 02 and starts polling:

```text
GET /api/bookings/<bookingid>
```

The response includes:

- Booking metadata and deadline.
- `pending`, `paid`, `failed`, or `expired` share states.
- Paid, failed, and total share counts.
- `locked`, which is true only when every share is paid.

The UI displays the settlement banner, progress bar, participant amount, share ID, attempt number, status badge, copy-link feedback, payment link, and reissue action.

The **Refresh now** action adds `?sync=1`. That asks the server to reconcile unpaid shares directly with Stripe before returning the latest state. Normal polling uses the endpoint without the sync query.

## 5. Handle payment events

Stripe sends signed events to:

```text
POST /webhooks/stripe
```

The server:

1. Reads the raw request bytes.
2. Verifies the `Stripe-Signature` using `STRIPE_WEBHOOK_SECRET`.
3. Ignores duplicate event IDs.
4. Reads `bookingid`, `shareid`, and `attempt` from Stripe metadata.
5. Applies the event only when it is not older than the current share attempt.
6. Updates the share status:
   - Successful payment → `paid`.
   - Failed or expired payment → `failed` or `expired`.
7. Persists the updated state.

The event types handled by the app include Checkout completion, asynchronous success/failure, PaymentIntent success/failure, and Checkout expiration.

## 6. Reissue an unpaid share

An unpaid, failed, or expired share can be reissued from the UI:

```text
POST /api/shares/<shareid>/reissue
```

The booking-scoped compatibility route is also preserved:

```text
POST /api/bookings/<bookingid>/shares/<shareid>/reissue
```

The server rejects reissue when the booking is locked, the deadline has passed, or the share is already paid. Otherwise it creates a new Stripe payment surface, increments `attempts`, resets the share to `pending`, and persists the new Stripe IDs and URL.

## 7. Persistence and locking

Runtime state is held in `BOOKINGS` and `PROCESSED_EVENT_IDS`, protected by `_store_lock`. The same state is persisted atomically to:

```text
data/state.json
```

Set `TRANSITSPLIT_STATE_FILE` to use a different path. The state file is created on demand and should not be committed if it contains real booking data.

The hard lock rule is evaluated when a booking is serialized: a booking is locked only when it has at least one share and every share has status `paid`.

## 8. Useful endpoints

| Endpoint | Purpose |
| --- | --- |
| `GET /` | Render the operator UI. |
| `GET /api/health` | Return non-sensitive readiness flags and counts. |
| `POST /api/splits` | Validate a brief and create its Stripe shares. |
| `GET /api/bookings/<bookingid>` | Read current settlement state. |
| `POST /api/shares/<shareid>/reissue` | Reissue an unpaid share. |
| `POST /webhooks/stripe` | Verify Stripe events and update statuses. |

## 9. Test the workflow

Run the unit suite from the project directory:

```bash
./venv/bin/python -m unittest discover -s tests -v
```

The tests cover exact and weighted splitting, minimum-share validation, idempotent webhook handling, reissue behavior, booking locking, health responses, and the absence of Stripe secret prefixes in frontend assets.
