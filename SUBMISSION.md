# TransitSplit — Hackathon Submission Copy

## Describe your project
TransitSplit is a cross-border group bill-splitting and settlement engine built with Python, Flask, SQLite, and Stripe Sandbox. When friends, families, or teams book shared international travel or subscriptions, one person usually fronts the entire cost and chases everyone else across currencies and messaging apps. TransitSplit eliminates that single-payer float: an organizer configures a split in an overseas currency (`USD`, `EUR`, `GBP`, `SGD`, `CAD`, or `AUD`), imports groups from Splitwise or uses our **Split Architect** AI agent to parse natural-language prompts, and generates isolated, exact minor-unit Stripe payment links for each participant. As participants pay, signed Stripe webhooks update the booking ledger in real time, trigger live customer notifications, and automatically lock the booking once 100% of shares are settled.

## How did you use Stripe?
Stripe powers the entire per-participant collection, reconciliation, and lifecycle guardrail layer in TransitSplit:
- **Exact Minor-Unit Splitting:** Totals are converted to integer cents and distributed deterministically so zero cents are lost, then passed directly in the selected lowercase overseas currency (`usd`, `eur`, `gbp`, `sgd`, `cad`, `aud`).
- **Dual Collection Surfaces:** Organizers can issue either **Stripe Checkout Sessions** (`mode="payment"`) or reusable **Stripe Payment Links** (`Price` + `PaymentLink`).
- **Metadata & Stale-Attempt Protection:** Every session and payment link carries `booking_id`, `share_id`, and `attempt_ref` in both `metadata` and `client_reference_id`, preventing late webhooks from superseded or re-issued links from corrupting state.
- **Lifecycle & Webhook Resilience:** Raw-body signature verification (`stripe.Webhook.construct_event`) and `event.id` deduplication handle `checkout.session.completed`, `checkout.session.async_payment_succeeded`, `checkout.session.async_payment_failed`, `payment_intent.succeeded`, `payment_intent.payment_failed`, and `charge.refunded`. Unpaid Payment Links are deactivated (`active=False`) when a share is re-issued or an unpaid split is edited/deleted.

## Which Stripe products or APIs did you use, and where do they fit in your product's flow?
1. **Stripe Customers API (`stripe.Customer.create`):** Creates/attaches a customer record per participant when issuing shares and supports negative balance credits (`Customer.create_balance_transaction`) for post-payment adjustments.
2. **Stripe Checkout Sessions API (`stripe.checkout.Session.create`):** Primary hosted payment surface for individual participant shares with `client_reference_id` and `payment_intent_data.metadata`.
3. **Stripe Prices & Payment Links APIs (`stripe.Price.create`, `stripe.PaymentLink.create`, `stripe.PaymentLink.modify`):** Alternative shareable link surface with automatic deactivation (`active=False`) on re-issue, edit, or deletion.
4. **Stripe Webhooks (`stripe.Webhook.construct_event`):** Verifies signed Sandbox events at `/webhooks/stripe`, drives real-time settlement state transitions, unlocks refunded bookings, and triggers customer payment notifications.
