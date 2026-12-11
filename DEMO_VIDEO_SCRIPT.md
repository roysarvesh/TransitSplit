# TransitSplit — 2.5-Minute Live Demo Script

**Format:** One continuous live-app recording. No slides.

## Pre-recording check

- Start the Flask app and confirm `http://localhost:5000` loads.
- Start Stripe CLI with:

  ```bash
  stripe listen --forward-to localhost:5000/webhooks/stripe
  ```

- Confirm the Stripe CLI terminal shows only event activity and no secret value.
- Confirm `.env` is not visible in the recording.
- Confirm no `sk_test_`, `rk_test_`, or `whsec_` value appears in the app, terminal logs, browser URL, browser dev tools, screenshots, or screen-sharing overlays.
- Close browser developer tools before recording.
- Keep only test-mode cards and test-mode Stripe objects in the demo.

## 00:00–00:12 — Introduce the problem

**Screen action:** Open TransitSplit and show the three stages.

**Narration:**

> “TransitSplit helps an overseas group organizer collect one booking as separate participant payments. The organizer can see every share, recover failed payments, and lock the booking only after all shares are confirmed.”

## 00:12–00:32 — Create an overseas split

**Screen action:** Click the **Tokyo / 3-way** sample scenario. Show the USD total, three participants, exact preview, Checkout Session mode, and hold window.

**Narration:**

> “I’ll use a three-person overseas rail and tour booking. The UI previews each share before contacting Stripe. The backend performs the authoritative integer minor-unit calculation, so the participant amounts add up exactly.”

## 00:32–00:48 — Generate payment surfaces

**Screen action:** Click **Generate participant links**. Show the loading state and Stage 02 with three pending shares.

**Narration:**

> “Submitting the brief creates one Stripe Checkout Session per participant. Each Stripe object receives booking, share, and attempt metadata so later events can be connected to the correct participant.”

## 00:48–01:08 — Complete a successful payment

**Screen action:** Open Alice’s payment link. Enter `4242 4242 4242 4242`, a future expiry, and valid test CVC/ZIP. Return to the app.

**Narration:**

> “Alice now pays with Stripe’s successful test card. The app does not treat the browser return as final settlement. It waits for the signed webhook, then updates Alice’s share to paid.”

## 01:08–01:30 — Trigger a decline

**Screen action:** Open Bob’s payment link. Enter `4000 0000 0000 0002`. Return to the tracker and wait for polling/webhook processing.

**Narration:**

> “Next I’ll simulate a participant failure. Stripe declines Bob’s payment. The webhook changes the share to failed and the tracker shows that action is required while the booking remains unlocked.”

## 01:30–01:50 — Re-issue the failed share

**Screen action:** Click **Retry / Re-issue** for Bob. Show the loading state, new pending state, incremented attempt count, and activity-log entry.

**Narration:**

> “The organizer can re-issue only the unpaid share. TransitSplit creates a new payment surface, increments the attempt number, and protects the new attempt from stale events from the failed payment.”

## 01:50–02:12 — Complete remaining payments

**Screen action:** Pay Bob’s reissued link with `4242 4242 4242 4242`. Pay Charlie’s link with the same successful card. Return to the tracker.

**Narration:**

> “I’ll complete Bob’s replacement payment and then Charlie’s share. The browser polls the booking endpoint every three seconds, and the manual refresh action can also reconcile unpaid shares directly with Stripe.”

## 02:12–02:30 — Show the booking lock

**Screen action:** Show the progress bar reach 100%, the `LOCKED — ALL SHARES PAID` banner, and the live event log.

**Narration:**

> “Now every share is paid. The backend derives the hard lock state only after all shares are confirmed. The final screen shows the completed settlement path, including the successful payment, decline, reissue, and final booking lock.”
