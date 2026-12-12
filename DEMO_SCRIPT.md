# TransitSplit — 2-Minute Demo Script

**Goal:** Show a live, no-slides walkthrough of cross-border group splitting, Splitwise auto-sync, Stripe Sandbox webhook settlement, and Admin auditability.

---

### `0:00 – 0:20` | Front Page & Splitwise / Auth Entry
- **On Screen:** Start on `http://127.0.0.1:5000/` (signed out).
- **Click:** Highlight the editorial 3-step settlement overview, then click **Continue with Splitwise →** (`#swPortalLoginBtn`) to enter the authenticated workspace immediately.
- **Talking Point:** *"TransitSplit is a cross-border group settlement engine. Users can sign in with email, Google, or directly via Splitwise, which links their account in SQLite and auto-syncs group expenses idempotently."*

---

### `0:20 – 0:55` | AI Quick-Fill, Overseas Currency & Splitwise Import
- **On Screen:** Stage `01 · Split Configurator`.
- **Click:**
  1. In **AI Quick-Fill**, type: `"Split 240 USD Tokyo rail pass between Alice, Bob, and Charlie; Alice pays 50%"` and click **Auto-Fill**.
  2. Point out the overseas-only currency selector (`USD`, `EUR`, `GBP`, `SGD`, `CAD`, `AUD` — never `INR`), mandatory email + international phone fields, and live minor-unit share preview (`$120.00`, `$60.00`, `$60.00`).
  3. Fill/verify participant contacts and click **Create Split & Generate Links**.
- **Talking Point:** *"Our Split Architect agent builds participant rows and exact integer-cent shares with zero rounding loss, while enforcing overseas currencies and verified contact channels."*

---

### `0:55 – 1:35` | Live Stripe Checkout Payment & Webhook Settlement
- **On Screen:** Stage `02 · Participant Shares & Links`.
- **Click:**
  1. Click **Open Checkout** on Alice's share and complete payment using Stripe's `4242...` test card.
  2. Return to TransitSplit — show the **Live Notification** toast/badge updating to `paid` and the progress bar advancing (`1 / 3`).
  3. Click **Send Reminder** on an unpaid share to show one-click Email + SMS dispatch.
- **Talking Point:** *"Every share has its own Stripe Customer and Checkout Session with `booking_id`, `share_id`, and `attempt_ref` metadata. Signed webhooks deduplicate by `event.id`, update the ledger, and notify the organizer in real time."*

---

### `1:35 – 2:00` | Safe Delete Guardrail & Admin Dashboard
- **On Screen:**
  1. Show that **Delete Split** is hidden/blocked on the partially paid split (`paidcount > 0`), and mention that unpaid splits (`paidcount == 0`) can be safely deleted while deactivating Stripe Payment Links (`active=False`).
  2. Sign in as `admin@example.com` (`12345`) to open the **Admin Dashboard** (`#adminDashboard`), showing **Users**, **Splitwise Connections**, and **Admin Logs**.
- **Talking Point:** *"Once any share is paid, standard users cannot delete the split. Admins have full visibility into users, Splitwise connections, and audited override logs."*
