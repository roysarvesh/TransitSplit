import json
import os
import threading
import uuid
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

import stripe
from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request

load_dotenv()

app = Flask(__name__)

STRIPE_SECRET_KEY = os.getenv("STRIPE_SECRET_KEY", "").strip()
STRIPE_WEBHOOK_SECRET = os.getenv("STRIPE_WEBHOOK_SECRET", "").strip()
APP_BASE_URL = os.getenv("APP_BASE_URL", "http://localhost:5000").rstrip("/")

ZERO_DECIMAL_CURRENCIES = {
    "bif", "clp", "djf", "gnf", "jpy", "kmf", "krw",
    "mga", "pyg", "rwf", "ugx", "vnd", "vuv", "xaf", "xof", "xpf",
}

SUPPORTED_CURRENCIES = {"usd", "eur", "gbp", "sgd", "cad", "aud"}

CURRENCY_MIN_MINOR = {
    "usd": 50,
    "eur": 50,
    "gbp": 30,
    "sgd": 50,
    "aud": 50,
    "cad": 50,
}

# File-backed + in-memory storage guarded by a lock for thread-safe webhook/polling access.
STATE_FILE = os.getenv(
    "TRANSITSPLIT_STATE_FILE",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "state.json"),
)
_store_lock = threading.Lock()
BOOKINGS: dict[str, dict] = {}
PROCESSED_EVENT_IDS: set[str] = set()


def _attempt_refid(share_id: str, attempt: int) -> str:
    """Return a non-secret, deterministic identifier for one payment attempt."""
    return f"{share_id}:attempt:{attempt}"


def _append_activity(booking: dict, message: str, status: str = "info", event_id: str | None = None) -> None:
    """Append a UI-safe activity record without storing credentials or signatures."""
    activity = booking.setdefault("activity", [])
    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "status": status,
        "message": message,
    }
    if event_id:
        entry["eventid"] = event_id
    activity.append(entry)
    del activity[:-200]


def _ensure_booking_shape(booking: dict) -> None:
    """Backfill fields for bookings created by earlier versions."""
    booking.setdefault("status", "open")
    booking.setdefault("deleted", False)
    booking.setdefault("activity", [])
    for share in booking.get("shares", []):
        attempt = int(share.get("attempts", 1))
        share.setdefault("weight", 1)
        share.setdefault("attempt_records", [
            {
                "attempt": attempt,
                "refid": _attempt_refid(share["shareid"], attempt),
                "status": share.get("status", "pending"),
                "superseded": False,
            }
        ])


def _load_state() -> None:
    if not os.path.exists(STATE_FILE):
        return
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            BOOKINGS.update(data.get("bookings") or {})
            PROCESSED_EVENT_IDS.update(data.get("processed_event_ids") or [])
            for booking in BOOKINGS.values():
                _ensure_booking_shape(booking)
    except (OSError, ValueError):
        app.logger.warning("Could not load persisted state file; starting fresh.")


def _save_state() -> None:
    """Persist bookings and processed event IDs atomically (caller holds _store_lock)."""
    try:
        state_dir = os.path.dirname(STATE_FILE)
        if state_dir:
            os.makedirs(state_dir, exist_ok=True)
        tmp_path = f"{STATE_FILE}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump(
                {"bookings": BOOKINGS, "processed_event_ids": list(PROCESSED_EVENT_IDS)},
                fh,
            )
        os.replace(tmp_path, STATE_FILE)
    except OSError:
        app.logger.warning("Failed to persist state file.")


_load_state()


def _is_stripe_configured() -> bool:
    return bool(
        STRIPE_SECRET_KEY
        and (STRIPE_SECRET_KEY.startswith("sk_test_") or STRIPE_SECRET_KEY.startswith("rk_test_"))
        and STRIPE_SECRET_KEY not in {"sk_test_replace_me", "rk_test_replace_me"}
    )


def _is_webhook_configured() -> bool:
    return bool(STRIPE_WEBHOOK_SECRET and STRIPE_WEBHOOK_SECRET != "whsec_replace_me")


def _get_stripe_client() -> stripe.StripeClient:
    if not _is_stripe_configured():
        raise RuntimeError(
            "STRIPE_SECRET_KEY is not configured. Set a valid test key in .env."
        )
    return stripe.StripeClient(STRIPE_SECRET_KEY)


def _to_minor_units(amount_value, currency: str) -> int:
    try:
        dec = Decimal(str(amount_value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError("Invalid totalamount") from exc

    if not dec.is_finite() or dec <= 0:
        raise ValueError("totalamount must be greater than zero")

    multiplier = Decimal("1") if currency.lower() in ZERO_DECIMAL_CURRENCIES else Decimal("100")
    if multiplier == 1 and dec != dec.to_integral_value():
        raise ValueError("totalamount must be a whole number for the selected currency")
    minor = int((dec * multiplier).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    if minor <= 0:
        raise ValueError("totalamount is too small for the selected currency")
    return minor


def _format_minor_units(amount_minor: int, currency: str) -> str:
    cur = currency.upper()
    if currency.lower() in ZERO_DECIMAL_CURRENCIES:
        return f"{amount_minor} {cur}"
    major = Decimal(amount_minor) / Decimal("100")
    return f"{major:.2f} {cur}"


def split_integer_cents(total_cents: int, member_count: int) -> list[int]:
    """Split total_cents across member_count with zero lost cents."""
    if member_count <= 0:
        raise ValueError("At least one member is required")
    base, remainder = divmod(total_cents, member_count)
    return [base + (1 if idx < remainder else 0) for idx in range(member_count)]


def split_weighted_cents(total_cents: int, weights: list[Decimal]) -> list[int]:
    """Split total_cents proportionally by positive weights with zero lost cents."""
    if not weights:
        raise ValueError("At least one member is required")
    total_weight = sum(weights)
    if total_weight <= 0:
        raise ValueError("Member weights must sum to a positive value")
    if all(w == weights[0] for w in weights):
        return split_integer_cents(total_cents, len(weights))

    exact_shares = [(Decimal(total_cents) * w) / total_weight for w in weights]
    floors = [int(val) for val in exact_shares]
    remainder = total_cents - sum(floors)
    ranked = sorted(
        range(len(weights)),
        key=lambda i: (exact_shares[i] - floors[i], -i),
        reverse=True,
    )
    for idx in ranked[:remainder]:
        floors[idx] += 1
    return floors


def _serialize_booking(booking: dict) -> dict:
    _ensure_booking_shape(booking)
    shares = booking["shares"]
    paid_count = sum(1 for s in shares if s["status"] == "paid")
    failed_count = sum(1 for s in shares if s["status"] == "failed")
    total_shares = len(shares)
    locked = total_shares > 0 and paid_count == total_shares

    return {
        "bookingid": booking["bookingid"],
        "title": booking["title"],
        "totalamount": booking["totalamount"],
        "totalcents": booking["totalcents"],
        "currency": booking["currency"],
        "mode": booking["mode"],
        "createdat": booking["createdat"],
        "status": "settled" if locked else "open",
        "shares": [
            {key: value for key, value in share.items() if key not in {"customerid", "stripeobjectid", "attempt_records"}}
            for share in shares
        ],
        "paidcount": paid_count,
        "failedcount": failed_count,
        "totalshares": total_shares,
        "locked": locked,
        "activity": booking.get("activity", []),
    }


def _create_stripe_share_payment(
    client: stripe.StripeClient,
    mode: str,
    title: str,
    currency: str,
    share_cents: int,
    member_name: str,
    booking_id: str,
    share_id: str,
    attempt: int = 1,
    member_email: str = "",
    customer_id: str | None = None,
) -> tuple[str, str, str | None]:
    currency = currency.lower()
    metadata = {"bookingid": booking_id, "shareid": share_id, "attempt": str(attempt)}
    item_name = f"{title} - {member_name}"
    idem_base = f"{booking_id}:{share_id}:attempt:{attempt}"

    if member_email and not customer_id:
        customer = client.v1.customers.create(
            params={
                "name": member_name,
                "email": member_email,
                "metadata": {"bookingid": booking_id, "shareid": share_id},
            },
            options={"idempotency_key": f"{booking_id}:{share_id}:customer"},
        )
        customer_id = customer.id

    if mode == "checkout":
        params: dict = {
            "mode": "payment",
            "locale": "auto",
            "adaptive_pricing": {"enabled": False},
            "line_items": [
                {
                    "price_data": {
                        "currency": currency,
                        "unit_amount": share_cents,
                        "product_data": {"name": item_name},
                    },
                    "quantity": 1,
                }
            ],
            "success_url": f"{APP_BASE_URL}/?booking_id={booking_id}&session_id={{CHECKOUT_SESSION_ID}}",
            "cancel_url": f"{APP_BASE_URL}/?booking_id={booking_id}&canceled=1",
            "metadata": metadata,
            "payment_intent_data": {"metadata": metadata},
        }
        if customer_id:
            params["customer"] = customer_id
        else:
            params["customer_creation"] = "if_required"

        session = client.v1.checkout.sessions.create(
            params=params,
            options={"idempotency_key": f"{idem_base}:checkout"},
        )
        return session.url, session.id, customer_id

    price = client.v1.prices.create(
        params={
            "currency": currency,
            "unit_amount": share_cents,
            "product_data": {"name": item_name},
        },
        options={"idempotency_key": f"{idem_base}:price"},
    )
    link_params: dict = {
        "line_items": [{"price": price.id, "quantity": 1}],
        "metadata": metadata,
        "payment_intent_data": {"metadata": metadata},
        "after_completion": {
            "type": "redirect",
            "redirect": {"url": f"{APP_BASE_URL}/?booking_id={booking_id}"},
        },
    }
    link_params["customer_creation"] = "if_required"
    payment_link = client.v1.payment_links.create(
        params=link_params,
        options={"idempotency_key": f"{idem_base}:link"},
    )
    return payment_link.url, payment_link.id, customer_id


@app.get("/")
def index():
    return render_template("index.html")


@app.get("/api/health")
def health():
    with _store_lock:
        booking_count = len(BOOKINGS)
        event_count = len(PROCESSED_EVENT_IDS)
    return jsonify(
        {
            "ok": True,
            "stripe_configured": _is_stripe_configured(),
            "webhook_secret_configured": _is_webhook_configured(),
            "active_bookings": booking_count,
            "processed_events": event_count,
        }
    ), 200


@app.post("/api/splits")
def create_split():
    data = request.get_json(silent=True) or {}

    title = str(data.get("title", "")).strip()
    if not title:
        return jsonify({"error": "title is required"}), 400
    if len(title) > 120:
        return jsonify({"error": "title must be 120 characters or fewer"}), 400

    currency = str(data.get("currency", "usd")).strip().lower()
    if currency not in SUPPORTED_CURRENCIES:
        return jsonify({"error": "currency must be one of USD, EUR, GBP, SGD, CAD, or AUD"}), 400

    mode = str(data.get("mode", "checkout")).strip().lower()
    if mode not in {"checkout", "link"}:
        return jsonify({"error": "mode must be 'checkout' or 'link'"}), 400

    raw_members = data.get("members")
    if not isinstance(raw_members, list) or not raw_members:
        return jsonify({"error": "members must be a non-empty list"}), 400

    members: list[str] = []
    emails: list[str] = []
    weights: list[Decimal] = []
    for item in raw_members:
        if isinstance(item, dict):
            name = str(item.get("name", "")).strip()
            email = str(item.get("email", "")).strip()
            raw_weight = item.get("weight", 1)
        else:
            name = str(item).strip()
            email = ""
            raw_weight = 1
        if name:
            if len(name) > 80:
                return jsonify({"error": "Participant names must be 80 characters or fewer"}), 400
            if email and ("@" not in email or "." not in email.split("@")[-1]):
                return jsonify({"error": f"Invalid email for member '{name}'"}), 400
            try:
                weight = Decimal(str(raw_weight))
            except (InvalidOperation, ValueError, TypeError):
                return jsonify({"error": f"Invalid weight for member '{name}'"}), 400
            if not weight.is_finite() or weight <= 0:
                return jsonify({"error": f"Weight for member '{name}' must be positive"}), 400
            members.append(name)
            emails.append(email)
            weights.append(weight)
    if not members:
        return jsonify({"error": "At least one non-empty member name is required"}), 400

    raw_total = data.get("totalamount", data.get("total_amount"))
    try:
        total_cents = _to_minor_units(raw_total, currency)
        share_amounts = split_weighted_cents(total_cents, weights)
        min_minor = CURRENCY_MIN_MINOR.get(currency, 50)
        if any(amt < min_minor for amt in share_amounts):
            raise ValueError(
                f"Each share must be at least {_format_minor_units(min_minor, currency)} to meet Stripe minimum charge rules."
            )
        client = _get_stripe_client()
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except RuntimeError as exc:
        return jsonify({"error": str(exc)}), 503

    booking_id = f"bk_{uuid.uuid4().hex[:12]}"
    created_at = datetime.now(timezone.utc)
    shares: list[dict] = []

    try:
        for idx, (member_name, member_email, share_cents) in enumerate(
            zip(members, emails, share_amounts), start=1
        ):
            share_id = f"sh_{idx}_{uuid.uuid4().hex[:8]}"
            payment_url, stripe_object_id, customer_id = _create_stripe_share_payment(
                client=client,
                mode=mode,
                title=title,
                currency=currency,
                share_cents=share_cents,
                member_name=member_name,
                booking_id=booking_id,
                share_id=share_id,
                attempt=1,
                member_email=member_email,
            )
            shares.append(
                {
                    "shareid": share_id,
                    "name": member_name,
                    "email": member_email,
                    "customerid": customer_id,
                    "amountcents": share_cents,
                    "amountformatted": _format_minor_units(share_cents, currency),
                    "status": "pending",
                    "attempts": 1,
                    "paymenturl": payment_url,
                    "stripeobjectid": stripe_object_id,
                }
            )
    except stripe.StripeError as exc:
        app.logger.error("Stripe API error creating split (%s)", type(exc).__name__)
        return jsonify({"error": "Stripe could not create the payment surfaces. Check server configuration and try again."}), 502

    booking = {
        "bookingid": booking_id,
        "title": title,
        "totalamount": _format_minor_units(total_cents, currency),
        "totalcents": total_cents,
        "currency": currency,
        "mode": mode,
        "createdat": created_at.isoformat(),
        "shares": shares,
    }

    with _store_lock:
        for share in shares:
            share["attempt_records"] = [{"attempt": 1, "refid": _attempt_refid(share["shareid"], 1), "status": "pending", "superseded": False}]
        BOOKINGS[booking_id] = booking
        _save_state()
        payload = _serialize_booking(booking)

    return jsonify(payload), 201


@app.get("/api/bookings")
def list_bookings():
    with _store_lock:
        bookings = [
            _serialize_booking(booking)
            for booking in BOOKINGS.values()
            if not booking.get("deleted", False)
        ]
    bookings.sort(key=lambda booking: booking["createdat"], reverse=True)
    return jsonify(
        {
            "bookings": [
                {
                    "bookingid": booking["bookingid"],
                    "title": booking["title"],
                    "totalamount": booking["totalamount"],
                    "currency": booking["currency"],
                    "status": booking["status"],
                    "paidcount": booking["paidcount"],
                    "totalshares": booking["totalshares"],
                    "locked": booking["locked"],
                }
                for booking in bookings
            ]
        }
    ), 200


@app.delete("/api/bookings/<bookingid>")
def delete_booking(bookingid: str):
    with _store_lock:
        booking = BOOKINGS.get(bookingid)
        if not booking or booking.get("deleted", False):
            return jsonify({"error": "Booking not found"}), 404
        paid_count = sum(1 for share in booking["shares"] if share["status"] == "paid")
        if paid_count > 0:
            return jsonify({"error": "Cannot delete a split after any share has been paid"}), 409
        booking["deleted"] = True
        _save_state()
    return jsonify({"bookingid": bookingid, "deleted": True}), 200


@app.post("/api/shares/<shareid>/reissue")
def reissue_share_link_by_share(shareid: str):
    """Reissue a share using its globally unique share id."""
    with _store_lock:
        booking_id = next(
            (
                booking["bookingid"]
                for booking in BOOKINGS.values()
                if any(share["shareid"] == shareid for share in booking["shares"])
            ),
            None,
        )
    if not booking_id:
        return jsonify({"error": "Share not found"}), 404
    return reissue_share_link(booking_id, shareid)


@app.post("/api/bookings/<bookingid>/shares/<shareid>/reissue")
def reissue_share_link(bookingid: str, shareid: str):
    # Keep this lock through the Stripe request so concurrent reissues cannot
    # create multiple live surfaces with the same attempt number.
    with _store_lock:
        booking = BOOKINGS.get(bookingid)
        if not booking or booking.get("deleted", False):
            return jsonify({"error": "Booking not found"}), 404
        serialized = _serialize_booking(booking)
        if serialized["locked"]:
            return jsonify({"error": "Booking is already locked"}), 400

        target_share = next((s for s in booking["shares"] if s["shareid"] == shareid), None)
        if not target_share:
            return jsonify({"error": "Share not found"}), 404
        if target_share["status"] == "paid":
            return jsonify({"error": "Share is already paid"}), 400
        if target_share.get("reissuing"):
            return jsonify({"error": "A replacement payment link is already being created"}), 409

        next_attempt = int(target_share.get("attempts", 1)) + 1
        share_name = target_share["name"]
        share_email = target_share.get("email", "")
        customer_id = target_share.get("customerid")
        share_cents = target_share["amountcents"]
        mode = booking["mode"]
        title = booking["title"]
        currency = booking["currency"]
        if currency not in SUPPORTED_CURRENCIES:
            return jsonify({"error": "Cannot reissue a split created with an unsupported currency"}), 409

        records = target_share.setdefault("attempt_records", [])
        for record in records:
            if record.get("attempt") == target_share.get("attempts", 1):
                record["superseded"] = True
        target_share["attempts"] = next_attempt
        target_share["status"] = "pending"
        records.append({"attempt": next_attempt, "refid": _attempt_refid(shareid, next_attempt), "status": "creating", "superseded": False})
        _save_state()

    try:
        client = _get_stripe_client()
        payment_url, stripe_object_id, customer_id = _create_stripe_share_payment(
            client=client,
            mode=mode,
            title=title,
            currency=currency,
            share_cents=share_cents,
            member_name=share_name,
            booking_id=bookingid,
            share_id=shareid,
            attempt=next_attempt,
            member_email=share_email,
            customer_id=customer_id,
        )
    except RuntimeError:
        with _store_lock:
            record = next((r for r in target_share.get("attempt_records", []) if r.get("attempt") == next_attempt), None)
            if record:
                record["status"] = "failed_to_create"
            _save_state()
        return jsonify({"error": "Stripe is not configured. Set valid server-side credentials."}), 503
    except stripe.StripeError as exc:
        with _store_lock:
            record = next((r for r in target_share.get("attempt_records", []) if r.get("attempt") == next_attempt), None)
            if record:
                record["status"] = "failed_to_create"
            _save_state()
        app.logger.error("Stripe API error reissuing share (%s)", type(exc).__name__)
        return jsonify({"error": "Stripe could not create a replacement payment surface. Try again."}), 502

    with _store_lock:
        current_booking = BOOKINGS.get(bookingid)
        current_share = next((s for s in current_booking["shares"] if s["shareid"] == shareid), None) if current_booking else None
        if not current_share or current_share.get("attempts") != next_attempt or current_booking.get("deleted", False):
            return jsonify({"error": "The payment attempt was superseded before it could be saved"}), 409
        current_share["paymenturl"] = payment_url
        current_share["stripeobjectid"] = stripe_object_id
        if customer_id:
            current_share["customerid"] = customer_id
        record = next((r for r in current_share.get("attempt_records", []) if r.get("attempt") == next_attempt), None)
        if record:
            record["status"] = "pending"
        _append_activity(current_booking, f"Replacement payment surface created for share {shareid}.", "info")
        _save_state()
        payload = _serialize_booking(current_booking)

    return jsonify(payload), 200


@app.get("/api/bookings/<bookingid>")
def get_booking(bookingid: str):
    with _store_lock:
        booking = BOOKINGS.get(bookingid)
        if not booking or booking.get("deleted", False):
            return jsonify({"error": "Booking not found"}), 404
        payload = _serialize_booking(booking)
    return jsonify(payload), 200


@app.post("/webhooks/stripe")
def stripe_webhook():
    if not _is_webhook_configured():
        return jsonify({"error": "STRIPE_WEBHOOK_SECRET is not configured"}), 503

    payload = request.get_data()
    sig_header = request.headers.get("Stripe-Signature")
    if not sig_header:
        return jsonify({"error": "Missing Stripe-Signature header"}), 400

    try:
        event = stripe.Webhook.construct_event(
            payload=payload,
            sig_header=sig_header,
            secret=STRIPE_WEBHOOK_SECRET,
        )
    except ValueError:
        return jsonify({"error": "Invalid payload"}), 400
    except stripe.SignatureVerificationError:
        return jsonify({"error": "Invalid signature"}), 400

    event_dict = event.to_dict()
    event_id = event_dict.get("id")
    if not isinstance(event_id, str) or not event_id:
        return jsonify({"error": "Invalid event"}), 400
    event_type = event_dict.get("type")
    data_object = (event_dict.get("data") or {}).get("object") or {}
    metadata = data_object.get("metadata") or {}
    booking_id = metadata.get("bookingid")
    share_id = metadata.get("shareid")

    new_status: str | None = None
    if event_type == "checkout.session.completed":
        if data_object.get("payment_status") == "paid":
            new_status = "paid"
    elif event_type in {"checkout.session.async_payment_succeeded", "payment_intent.succeeded"}:
        new_status = "paid"
    elif event_type in {"payment_intent.payment_failed", "checkout.session.async_payment_failed"}:
        new_status = "failed"

    event_attempt: int | None = None
    if metadata.get("attempt") is not None:
        try:
            event_attempt = int(metadata["attempt"])
        except (ValueError, TypeError):
            event_attempt = None

    with _store_lock:
        if event_id in PROCESSED_EVENT_IDS:
            return jsonify({"received": True, "duplicate": True}), 200
        if new_status and booking_id and share_id:
            booking = BOOKINGS.get(booking_id)
            if booking:
                for share in booking["shares"]:
                    if share["shareid"] == share_id:
                        current_attempt = share.get("attempts", 1)
                        current_refid = _attempt_refid(share_id, current_attempt)
                        event_refid = _attempt_refid(share_id, event_attempt) if event_attempt is not None else None
                        if event_attempt is None or event_refid != current_refid:
                            break
                        # A paid state is terminal; delayed failure events cannot undo it.
                        if share["status"] != "paid" or new_status == "paid":
                            share["status"] = new_status
                        records = share.setdefault("attempt_records", [])
                        record = next((item for item in records if item.get("refid") == event_refid), None)
                        if record:
                            record["status"] = new_status
                        if new_status == "paid":
                            booking["deleted"] = False
                        _append_activity(booking, f"Stripe confirmed {new_status} for share {share_id}.", new_status, event_id)
                        break
        PROCESSED_EVENT_IDS.add(event_id)
        _save_state()

    return jsonify({"received": True}), 200


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=False)
