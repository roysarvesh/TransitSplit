# TransitSplit — Prototype and Submission Checklist

## 1. Confirm the repository state

Run from the project root:

```bash
cd /home/pranjal/TransitSplit/transitsplit
git status --short
git diff --check
```

Review every changed file before publishing. Confirm that application code, templates, static assets, `.env`, `.gitignore`, tests, and local runtime state contain only intended changes.

## 2. Set up and run locally

```bash
python3 -m venv venv
source venv/bin/activate
pip install flask stripe python-dotenv
cp .env.example .env
```

Set local-only values in `.env`:

```env
STRIPE_SECRET_KEY=<your_test_mode_secret>
STRIPE_WEBHOOK_SECRET=<your_webhook_signing_secret>
APP_BASE_URL=http://localhost:5000
```

Terminal 1:

```bash
source venv/bin/activate
python app.py
```

Terminal 2:

```bash
stripe listen --forward-to localhost:5000/webhooks/stripe
```

Copy the signing secret printed by Stripe CLI into `.env`, restart Flask, and open `http://localhost:5000`.

## 3. Smoke-test every endpoint

### Render the UI

```bash
curl -i http://localhost:5000/
```

Expected result: HTTP 200 and the TransitSplit HTML document.

### Check health

```bash
curl -s http://localhost:5000/api/health
```

Confirm the response includes `ok: true`. The readiness flags are informational and do not expose secret values.

### Create a split

Use a valid Stripe test secret in the local environment before running this command:

```bash
curl -i -X POST http://localhost:5000/api/splits \
  -H 'Content-Type: application/json' \
  -d '{
    "title": "Tokyo Group Rail Pass",
    "totalamount": "100.00",
    "currency": "usd",
    "mode": "checkout",
    "deadline_minutes": 60,
    "members": [
      {"name": "Alice", "email": "alice@example.com", "weight": 1},
      {"name": "Bob", "weight": 1}
    ]
  }'
```

Record the returned `bookingid` and each `shareid` without recording any secret values.

### Read booking state

```bash
curl -s http://localhost:5000/api/bookings/<bookingid>
```

Confirm that shares begin as `pending`, amounts sum to the total, and `locked` is false.

### Reconcile with Stripe

```bash
curl -s 'http://localhost:5000/api/bookings/<bookingid>?sync=1'
```

This invokes the server-side Stripe reconciliation path for unpaid shares.

### Reissue a share

After a share has failed, expired, or remains unpaid:

```bash
curl -i -X POST \
  http://localhost:5000/api/shares/<shareid>/reissue
```

The compatibility route should also remain available:

```bash
curl -i -X POST \
  http://localhost:5000/api/bookings/<bookingid>/shares/<shareid>/reissue
```

Confirm that the attempt count increases and the share returns to `pending`.

### Webhook negative check

This request should be rejected because it has no Stripe signature:

```bash
curl -i -X POST http://localhost:5000/webhooks/stripe \
  -H 'Content-Type: application/json' \
  -d '{}'
```

Use Stripe CLI plus a real Checkout or Payment Link test payment for valid signed webhook verification.

## 4. Run automated tests

```bash
./venv/bin/python -m unittest discover -s tests -v
```

Confirm coverage of exact splitting, weighted splitting, minimum-share validation, Stripe Customer creation, reissue, stale attempts, duplicate events, state persistence, booking locking, webhook rejection, and frontend secret-prefix hygiene.

## 5. End-to-end payment verification

- [ ] Create the Tokyo three-way sample scenario.
- [ ] Pay one share with `4242 4242 4242 4242`.
- [ ] Confirm the share changes to `paid` through webhook processing.
- [ ] Pay one share with `4000 0000 0000 0002`.
- [ ] Confirm the share changes to `failed`.
- [ ] Re-issue the failed share.
- [ ] Confirm the attempt counter increments.
- [ ] Pay the reissued share successfully.
- [ ] Pay the final share successfully.
- [ ] Confirm `LOCKED — ALL SHARES PAID`.
- [ ] Confirm duplicate webhook delivery does not apply a second transition.
- [ ] Confirm a stale event from an older attempt does not overwrite the newer attempt.

## 6. Secret-leak audit

```bash
git status --short
git diff -- . ':!*.md'
rg -n --hidden --glob '!venv/**' --glob '!.git/**' \
  'sk_test_|rk_test_|whsec_' .
```

Before recording or pushing:

- [ ] No real secret appears in `.env` screenshots.
- [ ] No secret appears in terminal output or Stripe CLI recordings.
- [ ] No secret appears in browser URLs, HTML, JavaScript, CSS, or dev tools.
- [ ] `.env` is listed in `.gitignore`.
- [ ] `data/` is listed in `.gitignore` for local state.
- [ ] `venv/`, `__pycache__/`, and compiled Python files are ignored.
- [ ] No real state file is included in the public repository.
- [ ] Git history has been reviewed if this repository has previously contained credentials.

## 7. Applicability notes for judges

### Target users

- Overseas trip organizers.
- Group-tour and rail-pass coordinators.
- Retreat and event organizers.
- Friends or families sharing an international purchase.

### Settlement model

The prototype has no platform pricing or fee calculation. It creates participant-level Stripe payment surfaces in the selected currency. Stripe fees, foreign-exchange costs, taxes, and any organizer markup are outside the current implementation and should not be presented as implemented features.

### Honest limitations

- Local JSON persistence is not a production database.
- There is no authentication or organizer authorization.
- The internal lock state does not reserve external inventory.
- There is no refund, dispute, tax, FX, or fee workflow.
- There is no automated email notification system.
- The overall split request has no client-level idempotency key, although Stripe object creation uses deterministic idempotency keys.
- Webhook processing has no production queue, dead-letter system, or monitoring dashboard.
