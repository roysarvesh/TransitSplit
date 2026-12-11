# TransitSplit — Portal Submission Write-Up

## Originality

TransitSplit addresses a practical cross-border group-booking problem: one organizer often pays the full amount for a trip, tour, pass, or event and then has to chase every participant for reimbursement. The prototype turns one booking total into independently payable participant shares. Each share has its own payment surface, status, attempt count, and Stripe metadata. The product idea is not only “split the bill”; it is a recoverable settlement workflow that knows which participant has paid, which share failed, and whether the full booking is ready to lock.

The browser previews exact amounts before creation, including equal and weighted allocation. The backend repeats the calculation in integer minor units, including zero-decimal currencies such as JPY, so rounding does not silently lose or create money.

## Depth of Stripe Usage

TransitSplit uses Stripe Checkout Sessions and Payment Links as two distinct participant-facing flows. Checkout mode creates one-time hosted Checkout Sessions with locale auto-detection, optional expiry, metadata, success and cancel URLs, and payment-intent metadata. Payment Link mode creates a Stripe Price and a Payment Link for each share. Optional participant emails can create Stripe Customer records and associate those customers with the payment flow.

Stripe metadata carries `bookingid`, `shareid`, and `attempt`, allowing webhook events to map back to the correct share. The webhook endpoint verifies the signature against the raw request body, deduplicates `event.id`, handles synchronous and asynchronous success/failure events, handles Checkout expiration, and ignores events from an older attempt after a share has been re-issued. Stripe object creation uses deterministic idempotency keys for customer, Checkout, Price, and Payment Link creation.

## Working Demo

The prototype runs locally with Flask and Stripe CLI webhook forwarding. The UI supports sample scenarios, live share previews, currency guardrails, Checkout Session or Payment Link selection, hold windows, optional emails, dynamic participant rows, automatic polling, manual Stripe reconciliation, copy/open actions, reissue controls, and an activity log.

The live demo can show a successful payment with `4242 4242 4242 4242`, a declined share with `4000 0000 0000 0002`, a re-issued payment attempt, and the final `LOCKED — ALL SHARES PAID` state. The repository tests cover the splitting rules, minimum-share validation, webhook signatures, duplicate events, stale attempts, persistence, reissue, and final lock behavior.

## Real-World Applicability

The target users are overseas trip organizers, group-tour coordinators, retreat or event organizers, and friends or family sharing an international purchase. Individual Checkout Sessions reduce the need for the organizer to front the entire amount. Payment Links provide a convenient forwarding flow for group chats or email. Live status and targeted reissue reduce manual reconciliation when one participant fails to pay.

This is a focused working prototype, not a full booking platform. It currently uses local file-backed state, has no authentication, and does not reserve external inventory. It does not calculate Stripe fees, FX conversion, taxes, refunds, disputes, or automated email delivery. Those boundaries are explicit opportunities for a production version rather than claims about functionality already present.
