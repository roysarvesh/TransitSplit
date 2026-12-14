import csv
import hashlib
import html
import io
import json
import os
import re
import smtplib
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from email.message import EmailMessage
from urllib.parse import quote

import requests
import stripe
from dotenv import load_dotenv
from flask import Flask, Response, jsonify, redirect, render_template, request, session
from werkzeug.security import check_password_hash, generate_password_hash

load_dotenv()

app = Flask(__name__)
app.secret_key = os.environ.get("FLASK_SECRET_KEY", "dev-secret-change-me")

STRIPE_SECRET_KEY = os.getenv("STRIPE_SECRET_KEY", "").strip()
STRIPE_WEBHOOK_SECRET = os.getenv("STRIPE_WEBHOOK_SECRET", "").strip()
APP_BASE_URL = os.getenv("APP_BASE_URL", "http://localhost:5000").rstrip("/")

app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SECURE"] = APP_BASE_URL.startswith("https://")
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=7)


def _current_base_url() -> str:
    try:
        if request and request.url_root:
            return request.url_root.rstrip("/")
    except RuntimeError:
        pass
    return APP_BASE_URL
GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "").strip()
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
SMTP_HOST = os.getenv("SMTP_HOST", "").strip()
try:
    SMTP_PORT = int(os.getenv("SMTP_PORT", "587").strip() or "587")
except ValueError:
    SMTP_PORT = 587
SMTP_USER = os.getenv("SMTP_USER", "").strip()
SMTP_PASS = os.getenv("SMTP_PASS", "").strip()
SMTP_FROM = (os.getenv("SMTP_FROM", "") or SMTP_USER).strip()
TWILIO_ACCOUNT_SID = os.getenv("TWILIO_ACCOUNT_SID", "").strip()
TWILIO_AUTH_TOKEN = os.getenv("TWILIO_AUTH_TOKEN", "").strip()
TWILIO_FROM_NUMBER = os.getenv("TWILIO_FROM_NUMBER", "").strip()
SPLITWISE_CLIENT_ID = os.getenv("SPLITWISE_CLIENT_ID", "").strip()
SPLITWISE_CLIENT_SECRET = os.getenv("SPLITWISE_CLIENT_SECRET", "").strip()
SPLITWISE_REDIRECT_URI = os.getenv(
    "SPLITWISE_REDIRECT_URI", f"{APP_BASE_URL}/api/splitwise/auth/callback"
).strip()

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
DB_FILE = os.getenv(
    "TRANSITSPLIT_DB_FILE",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "transitsplit.db"),
)
_store_lock = threading.Lock()
BOOKINGS: dict[str, dict] = {}
PROCESSED_EVENT_IDS: set[str] = set()
ADMIN_AUDIT_LOGS: list[dict] = []


def _get_db_conn() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(DB_FILE), exist_ok=True)
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    return conn


def _admin_emails() -> set[str]:
    raw = os.getenv("ADMIN_EMAILS", "admin@example.com")
    return {e.strip().lower() for e in raw.split(",") if e.strip()}


def _init_db() -> None:
    db_dir = os.path.dirname(DB_FILE)
    if db_dir:
        os.makedirs(db_dir, exist_ok=True)
    with _get_db_conn() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE,
                phone TEXT DEFAULT '',
                password_hash TEXT NOT NULL,
                google_sub TEXT,
                role TEXT NOT NULL DEFAULT 'user',
                created_at TEXT NOT NULL
            )
            """
        )
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(users)").fetchall()}
        if "role" not in cols:
            conn.execute("ALTER TABLE users ADD COLUMN role TEXT NOT NULL DEFAULT 'user'")

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS notifications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                booking_id TEXT NOT NULL,
                share_id TEXT DEFAULT '',
                message TEXT NOT NULL,
                amount_minor INTEGER DEFAULT 0,
                currency TEXT DEFAULT 'usd',
                is_read INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            )
            """
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS splitwise_connections (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL UNIQUE,
                splitwise_user_id TEXT DEFAULT '',
                splitwise_name TEXT DEFAULT '',
                splitwise_email TEXT DEFAULT '',
                access_token TEXT DEFAULT '',
                oauth_state TEXT DEFAULT '',
                auto_sync_enabled INTEGER NOT NULL DEFAULT 1,
                last_synced_at TEXT DEFAULT '',
                sync_cursor TEXT DEFAULT '',
                connected_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        sw_cols = {row["name"] for row in conn.execute("PRAGMA table_info(splitwise_connections)").fetchall()}
        if "auto_sync_enabled" not in sw_cols:
            conn.execute("ALTER TABLE splitwise_connections ADD COLUMN auto_sync_enabled INTEGER NOT NULL DEFAULT 1")
        if "last_synced_at" not in sw_cols:
            conn.execute("ALTER TABLE splitwise_connections ADD COLUMN last_synced_at TEXT DEFAULT ''")
        if "sync_cursor" not in sw_cols:
            conn.execute("ALTER TABLE splitwise_connections ADD COLUMN sync_cursor TEXT DEFAULT ''")

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS external_sync_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                provider TEXT NOT NULL,
                external_id TEXT NOT NULL,
                external_hash TEXT NOT NULL,
                booking_id TEXT DEFAULT '',
                title TEXT DEFAULT '',
                currency TEXT DEFAULT 'usd',
                total_amount TEXT DEFAULT '0.00',
                payload_json TEXT DEFAULT '{}',
                synced_at TEXT NOT NULL,
                UNIQUE(user_id, provider, external_id)
            )
            """
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS group_templates (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                default_currency TEXT NOT NULL DEFAULT 'usd',
                members_json TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )

        # Idempotently seed or promote default admin account (admin@example.com / 12345)
        now_iso = datetime.now(timezone.utc).isoformat()
        admin_row = conn.execute("SELECT id FROM users WHERE email = ?", ("admin@example.com",)).fetchone()
        if admin_row:
            conn.execute("UPDATE users SET role = 'admin' WHERE id = ?", (admin_row["id"],))
        else:
            conn.execute(
                "INSERT INTO users (name, email, phone, password_hash, google_sub, role, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                ("Admin", "admin@example.com", "", generate_password_hash("12345"), None, "admin", now_iso),
            )
        conn.commit()


_init_db()


def _serialize_user(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "name": row["name"],
        "email": row["email"],
        "phone": row["phone"] or "",
        "role": row["role"] if "role" in row.keys() else "user",
        "has_google": bool(row["google_sub"]),
        "created_at": row["created_at"],
    }


def _current_user() -> dict | None:
    uid = session.get("user_id")
    if not uid:
        return None
    with _get_db_conn() as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
    return _serialize_user(row) if row else None


def _require_auth() -> tuple[dict | None, tuple | None]:
    user = _current_user()
    if not user:
        return None, (jsonify({"error": "Authentication required"}), 401)
    return user, None


def _require_admin() -> tuple[dict | None, tuple | None]:
    user, err = _require_auth()
    if err:
        return None, err
    if user.get("role") != "admin":
        return None, (jsonify({"error": "Admin access required"}), 403)
    return user, None


def _create_notification(
    user_id: int | None,
    booking_id: str,
    share_id: str,
    message: str,
    amount_minor: int = 0,
    currency: str = "usd",
) -> None:
    if not user_id:
        return
    now_iso = datetime.now(timezone.utc).isoformat()
    with _get_db_conn() as conn:
        conn.execute(
            """
            INSERT INTO notifications (user_id, booking_id, share_id, message, amount_minor, currency, is_read, created_at)
            VALUES (?, ?, ?, ?, ?, ?, 0, ?)
            """,
            (user_id, booking_id, share_id, message, amount_minor, currency, now_iso),
        )
        conn.commit()


def _notify_paid_share(booking: dict, share: dict) -> None:
    uid = booking.get("userid")
    if not uid:
        return
    _create_notification(
        user_id=uid,
        booking_id=booking["bookingid"],
        share_id=share["shareid"],
        message=f"{share['name']} paid {share['amountformatted']} for \"{booking['title']}\".",
        amount_minor=int(share.get("amountcents", 0)),
        currency=booking.get("currency", "usd"),
    )
    all_paid = booking.get("shares") and all(s.get("status") == "paid" for s in booking["shares"])
    if all_paid:
        _create_notification(
            user_id=uid,
            booking_id=booking["bookingid"],
            share_id="",
            message=f"All shares paid — \"{booking['title']}\" is now locked!",
            amount_minor=int(booking.get("totalcents", 0)),
            currency=booking.get("currency", "usd"),
        )


def _booking_accessible(booking: dict, user_id: int | None = None) -> bool:
    uid = user_id if user_id is not None else session.get("user_id")
    return bool(uid and booking.get("userid") == uid)


def _attempt_refid(share_id: str, attempt: int) -> str:
    """Return a non-secret, deterministic identifier for one payment attempt."""
    return f"{share_id}:attempt:{attempt}"


def _client_reference_id(booking_id: str, share_id: str, attempt: int) -> str:
    """Return a deterministic client_reference_id tying Stripe objects to a share attempt."""
    return f"{booking_id}:{share_id}:attempt:{attempt}"


def _parse_client_reference_id(client_ref: str | None) -> tuple[str | None, str | None, int | None]:
    """Parse '<booking_id>:<share_id>:attempt:<n>' safely."""
    if not isinstance(client_ref, str):
        return None, None, None
    match = re.match(r"^([^:]+):([^:]+):attempt:(\d+)$", client_ref.strip())
    if not match:
        return None, None, None
    return match.group(1), match.group(2), int(match.group(3))


def _deactivate_payment_link(client: stripe.StripeClient | None, plink_id: str | None) -> bool:
    """Deactivate a superseded or cancelled Stripe Payment Link safely."""
    if not client or not plink_id:
        return False
    try:
        client.v1.payment_links.update(plink_id, params={"active": False})
        return True
    except stripe.StripeError as exc:
        app.logger.warning("Could not deactivate payment link (%s)", type(exc).__name__)
        return False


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
    booking.setdefault("capture_method", "automatic")
    booking.setdefault("activity", [])
    currency = booking.get("currency", "usd")
    for share in booking.get("shares", []):
        attempt = int(share.get("attempts", 1))
        share.setdefault("weight", 1)
        share.setdefault("creditedcents", 0)
        share.setdefault("creditedformatted", _format_minor_units(int(share["creditedcents"]), currency))
        share.setdefault("attempt_records", [
            {
                "attempt": attempt,
                "refid": _attempt_refid(share["shareid"], attempt),
                "status": share.get("status", "pending"),
                "superseded": False,
                "payment_link_id": share.get("payment_link_id"),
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
            ADMIN_AUDIT_LOGS.clear()
            ADMIN_AUDIT_LOGS.extend(data.get("admin_audit_logs") or [])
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
                {
                    "bookings": BOOKINGS,
                    "processed_event_ids": list(PROCESSED_EVENT_IDS),
                    "admin_audit_logs": ADMIN_AUDIT_LOGS[-500:],
                },
                fh,
            )
        os.replace(tmp_path, STATE_FILE)
    except OSError:
        app.logger.warning("Failed to persist state file.")


def _is_stripe_configured() -> bool:
    return bool(
        STRIPE_SECRET_KEY
        and (STRIPE_SECRET_KEY.startswith("sk_test_") or STRIPE_SECRET_KEY.startswith("rk_test_"))
        and STRIPE_SECRET_KEY not in {"sk_test_replace_me", "rk_test_replace_me"}
    )


def _is_webhook_configured() -> bool:
    return bool(
        STRIPE_WEBHOOK_SECRET
        and STRIPE_WEBHOOK_SECRET.startswith("whsec_")
        and STRIPE_WEBHOOK_SECRET != "whsec_replace_me"
    )


def _is_smtp_configured() -> bool:
    return bool(SMTP_HOST and SMTP_FROM)


def _valid_email(addr: str) -> bool:
    return bool(re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", addr.strip()))


def _normalize_phone(country_code: str, phone_number: str) -> tuple[str, str, str]:
    """Validate and normalize (country_code, phone_number) into (cc, local_digits, e164)."""
    cc_digits = re.sub(r"\D", "", str(country_code or ""))
    if not (1 <= len(cc_digits) <= 4):
        raise ValueError("Valid country code (e.g. +1, +44, +65) is required")
    local_digits = re.sub(r"\D", "", str(phone_number or ""))
    if not (6 <= len(local_digits) <= 15):
        raise ValueError("Valid phone number (6–15 digits) is required")
    cc = f"+{cc_digits}"
    return cc, local_digits, f"{cc}{local_digits}"


def _is_sms_configured() -> bool:
    return bool(TWILIO_ACCOUNT_SID and TWILIO_AUTH_TOKEN and TWILIO_FROM_NUMBER)


def _sms_url(phone_e164: str, body: str) -> str:
    return f"sms:{quote(phone_e164, safe='+')}?body={quote(body, safe='')}"


def _send_reminder_sms(phone_e164: str, body: str) -> str:
    if not phone_e164 or not _is_sms_configured():
        return "fallback"
    try:
        resp = requests.post(
            f"https://api.twilio.com/2010-04-01/Accounts/{TWILIO_ACCOUNT_SID}/Messages.json",
            auth=(TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN),
            data={"From": TWILIO_FROM_NUMBER, "To": phone_e164, "Body": body},
            timeout=10,
        )
        return "sent" if resp.ok else "fallback"
    except requests.RequestException as exc:
        app.logger.warning("SMS reminder failed (%s); using sms: fallback.", type(exc).__name__)
        return "fallback"


def _build_reminder(booking: dict, share: dict) -> tuple[str, str]:
    title = booking["title"]
    amount = share["amountformatted"]
    name = share["name"]
    url = share["paymenturl"]
    subject = f"Payment reminder: {title} — {amount}"
    body = (
        f"Hi {name},\n\n"
        f"Friendly reminder to complete your {amount} share for \"{title}\".\n"
        f"Complete your payment via Stripe here:\n{url}\n\n"
        f"The group booking locks automatically once all participant shares are paid."
    )
    return subject, body


def _mailto_url(to_addr: str, subject: str, body: str) -> str:
    return f"mailto:{quote(to_addr, safe='@')}?subject={quote(subject, safe='')}&body={quote(body, safe='')}"


def _send_reminder_email(to_addr: str, subject: str, body: str) -> str:
    if not _is_smtp_configured():
        return "fallback"
    msg = EmailMessage()
    msg["From"] = SMTP_FROM
    msg["To"] = to_addr
    msg["Subject"] = subject
    msg.set_content(body)
    try:
        if SMTP_PORT == 465:
            with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=10) as server:
                if SMTP_USER and SMTP_PASS:
                    server.login(SMTP_USER, SMTP_PASS)
                server.send_message(msg)
        else:
            with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=10) as server:
                if SMTP_PORT != 25:
                    server.starttls()
                if SMTP_USER and SMTP_PASS:
                    server.login(SMTP_USER, SMTP_PASS)
                server.send_message(msg)
        return "sent"
    except (smtplib.SMTPException, OSError) as exc:
        app.logger.warning("SMTP reminder failed (%s); using mailto fallback.", type(exc).__name__)
        return "fallback"


def _dispatch_reminder(booking_id: str, share_id: str) -> dict | None:
    with _store_lock:
        booking = BOOKINGS.get(booking_id)
        share = next((s for s in booking["shares"] if s["shareid"] == share_id), None) if booking else None
        if not booking or not share:
            return None
        to_addr = str(share.get("email", "")).strip()
        phone_e164 = str(share.get("phone_e164", "")).strip()
        subject, body = _build_reminder(booking, share)
        share_name = share["name"]
        sms_body = (
            f"TransitSplit reminder: {share['amountformatted']} for \"{booking['title']}\". "
            f"Pay via Stripe: {share['paymenturl']}"
        )

    email_status = _send_reminder_email(to_addr, subject, body) if to_addr else "skipped"
    sms_status = _send_reminder_sms(phone_e164, sms_body) if phone_e164 else "skipped"
    mailto = _mailto_url(to_addr, subject, body) if to_addr else ""
    sms_link = _sms_url(phone_e164, sms_body) if phone_e164 else ""
    overall = "sent" if (email_status == "sent" or sms_status == "sent") else "fallback"
    now_iso = datetime.now(timezone.utc).isoformat()

    with _store_lock:
        current = BOOKINGS.get(booking_id)
        current_share = next((s for s in current["shares"] if s["shareid"] == share_id), None) if current else None
        if current and current_share:
            count = int(current_share.get("reminder_count", 0)) + 1
            current_share["reminder_count"] = count
            current_share["last_reminded_at"] = now_iso
            _append_activity(
                current,
                f"Reminder to {share_name} ({count}x): Email={email_status}, Phone={sms_status}.",
                "info",
            )
            _save_state()

    result: dict = {
        "shareid": share_id,
        "name": share_name,
        "status": overall,
        "email_status": email_status,
        "sms_status": sms_status,
        "phone_e164": phone_e164,
        "message_preview": sms_body,
    }
    if email_status == "fallback" and mailto:
        result["mailto_url"] = mailto
    if sms_status == "fallback" and sms_link:
        result["sms_url"] = sms_link
    return result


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


_load_state()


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


def _normalize_due_at(raw_due: object) -> str:
    val = str(raw_due or "").strip()
    if not val:
        return ""
    try:
        parsed = datetime.strptime(val[:10], "%Y-%m-%d").date()
        return parsed.isoformat()
    except ValueError as exc:
        raise ValueError("due_at must be a valid YYYY-MM-DD date") from exc


def _due_status(due_at: str, locked: bool) -> tuple[bool, int | None]:
    if not due_at:
        return False, None
    try:
        due_date = datetime.strptime(due_at[:10], "%Y-%m-%d").date()
        today = datetime.now(timezone.utc).date()
        delta = (due_date - today).days
        return (delta < 0 and not locked), delta
    except ValueError:
        return False, None


def _csv_safe_cell(val: object) -> str:
    s = str(val if val is not None else "")
    if s and s[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + s
    return s


def _serialize_booking(booking: dict) -> dict:
    _ensure_booking_shape(booking)
    shares = booking["shares"]
    paid_count = sum(1 for s in shares if s["status"] == "paid")
    authorized_count = sum(1 for s in shares if s["status"] == "authorized")
    failed_count = sum(1 for s in shares if s["status"] == "failed")
    total_shares = len(shares)
    locked = total_shares > 0 and paid_count == total_shares
    due_at = str(booking.get("due_at") or "")
    is_overdue, days_remaining = _due_status(due_at, locked)
    hidden_keys = {
        "customerid",
        "stripeobjectid",
        "attempt_records",
        "payment_link_id",
        "payment_intent_id",
        "credit_records",
    }

    return {
        "bookingid": booking["bookingid"],
        "title": booking["title"],
        "totalamount": booking["totalamount"],
        "totalcents": booking["totalcents"],
        "currency": booking["currency"],
        "mode": booking["mode"],
        "capture_method": booking.get("capture_method", "automatic"),
        "due_at": due_at,
        "is_overdue": is_overdue,
        "days_remaining": days_remaining,
        "createdat": booking["createdat"],
        "status": "settled" if locked else "open",
        "shares": [
            {key: value for key, value in share.items() if key not in hidden_keys}
            for share in shares
        ],
        "paidcount": paid_count,
        "authorizedcount": authorized_count,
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
    capture_method: str = "automatic",
) -> tuple[str, str, str | None]:
    currency = currency.lower()
    attempt_ref = _attempt_refid(share_id, attempt)
    client_ref = _client_reference_id(booking_id, share_id, attempt)
    metadata = {
        "booking_id": booking_id,
        "bookingid": booking_id,
        "share_id": share_id,
        "shareid": share_id,
        "attempt_ref": attempt_ref,
        "attempt": str(attempt),
    }
    pi_data: dict = {"metadata": metadata}
    if capture_method == "manual":
        pi_data["capture_method"] = "manual"
    item_name = f"{title} - {member_name}"
    idem_base = f"{booking_id}:{share_id}:attempt:{attempt}"

    if member_email and not customer_id:
        customer = client.v1.customers.create(
            params={
                "name": member_name,
                "email": member_email,
                "metadata": {"booking_id": booking_id, "bookingid": booking_id, "share_id": share_id, "shareid": share_id},
            },
            options={"idempotency_key": f"{booking_id}:{share_id}:customer"},
        )
        customer_id = customer.id

    if mode == "checkout":
        params: dict = {
            "mode": "payment",
            "locale": "auto",
            "adaptive_pricing": {"enabled": False},
            "client_reference_id": client_ref,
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
            "success_url": f"{_current_base_url()}/?payment=success&booking_id={booking_id}&share_id={share_id}&session_id={{CHECKOUT_SESSION_ID}}",
            "cancel_url": f"{_current_base_url()}/?payment=cancelled&booking_id={booking_id}&share_id={share_id}",
            "metadata": metadata,
            "payment_intent_data": pi_data,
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
        "payment_intent_data": pi_data,
        "after_completion": {
            "type": "redirect",
            "redirect": {"url": f"{_current_base_url()}/?payment=success&booking_id={booking_id}&share_id={share_id}"},
        },
        "customer_creation": "if_required",
    }
    payment_link = client.v1.payment_links.create(
        params=link_params,
        options={"idempotency_key": f"{idem_base}:link"},
    )
    sep = "&" if "?" in payment_link.url else "?"
    url_with_ref = f"{payment_link.url}{sep}client_reference_id={client_ref}"
    return url_with_ref, payment_link.id, customer_id


@app.get("/")
def index():
    return render_template("index.html", google_client_id=GOOGLE_CLIENT_ID)


@app.post("/api/auth/register")
def auth_register():
    data = request.get_json(silent=True) or {}
    name = str(data.get("name", "")).strip()
    email = str(data.get("email", "")).strip().lower()
    phone = str(data.get("phone", "")).strip()
    password = str(data.get("password", ""))

    if not name:
        return jsonify({"error": "Name is required"}), 400
    if not email or "@" not in email or "." not in email.split("@")[-1]:
        return jsonify({"error": "A valid email is required"}), 400
    if len(password) < 6:
        return jsonify({"error": "Password must be at least 6 characters"}), 400

    pw_hash = generate_password_hash(password)
    role = "admin" if email in _admin_emails() else "user"
    now_iso = datetime.now(timezone.utc).isoformat()
    try:
        with _get_db_conn() as conn:
            cur = conn.execute(
                "INSERT INTO users (name, email, phone, password_hash, google_sub, role, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (name, email, phone, pw_hash, None, role, now_iso),
            )
            conn.commit()
            user_row = conn.execute("SELECT * FROM users WHERE id = ?", (cur.lastrowid,)).fetchone()
    except sqlite3.IntegrityError:
        return jsonify({"error": "An account with that email already exists"}), 409

    session["user_id"] = user_row["id"]
    session.permanent = True
    return jsonify({"user": _serialize_user(user_row)}), 201


@app.post("/api/auth/login")
def auth_login():
    data = request.get_json(silent=True) or {}
    email = str(data.get("email", "")).strip().lower()
    password = str(data.get("password", ""))

    if not email or not password:
        return jsonify({"error": "Email and password are required"}), 400

    with _get_db_conn() as conn:
        user_row = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()

    if not user_row or not check_password_hash(user_row["password_hash"], password):
        return jsonify({"error": "Invalid email or password"}), 401

    session["user_id"] = user_row["id"]
    session.permanent = True
    return jsonify({"user": _serialize_user(user_row)}), 200


@app.post("/api/auth/google")
def auth_google():
    if not GOOGLE_CLIENT_ID:
        return jsonify({"error": "Google Sign-In is not configured on this server"}), 503

    data = request.get_json(silent=True) or {}
    id_token = str(data.get("id_token") or data.get("credential") or "").strip()
    if not id_token:
        return jsonify({"error": "id_token is required"}), 400

    try:
        resp = requests.get(
            "https://oauth2.googleapis.com/tokeninfo",
            params={"id_token": id_token},
            timeout=5,
        )
    except requests.RequestException:
        return jsonify({"error": "Unable to verify Google token"}), 502

    if not resp.ok:
        return jsonify({"error": "Invalid Google ID token"}), 401

    info = resp.json()
    if info.get("aud") != GOOGLE_CLIENT_ID:
        return jsonify({"error": "Google token audience mismatch"}), 401
    if str(info.get("email_verified", "")).lower() != "true":
        return jsonify({"error": "Google email is not verified"}), 401

    google_sub = str(info.get("sub", "")).strip()
    email = str(info.get("email", "")).strip().lower()
    name = str(info.get("name", "")).strip() or email.split("@")[0]
    if not google_sub or not email:
        return jsonify({"error": "Google token missing required profile claims"}), 400

    now_iso = datetime.now(timezone.utc).isoformat()
    with _get_db_conn() as conn:
        user_row = conn.execute(
            "SELECT * FROM users WHERE google_sub = ? OR email = ?",
            (google_sub, email),
        ).fetchone()
        if user_row:
            if not user_row["google_sub"]:
                conn.execute("UPDATE users SET google_sub = ? WHERE id = ?", (google_sub, user_row["id"]))
                conn.commit()
                user_row = conn.execute("SELECT * FROM users WHERE id = ?", (user_row["id"],)).fetchone()
        else:
            pw_hash = generate_password_hash(uuid.uuid4().hex)
            cur = conn.execute(
                "INSERT INTO users (name, email, phone, password_hash, google_sub, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (name, email, "", pw_hash, google_sub, now_iso),
            )
            conn.commit()
            user_row = conn.execute("SELECT * FROM users WHERE id = ?", (cur.lastrowid,)).fetchone()

    session["user_id"] = user_row["id"]
    session.permanent = True
    return jsonify({"user": _serialize_user(user_row)}), 200


@app.post("/api/auth/logout")
def auth_logout():
    session.pop("user_id", None)
    return jsonify({"ok": True}), 200


@app.get("/api/auth/me")
def auth_me():
    return jsonify({"user": _current_user(), "google_enabled": bool(GOOGLE_CLIENT_ID)}), 200


@app.get("/api/notifications")
def get_notifications():
    user, err = _require_auth()
    if err:
        return err
    with _get_db_conn() as conn:
        rows = conn.execute(
            "SELECT id, booking_id, share_id, message, amount_minor, currency, is_read, created_at "
            "FROM notifications WHERE user_id = ? ORDER BY id DESC LIMIT 50",
            (user["id"],),
        ).fetchall()
    items = [
        {
            "id": r["id"],
            "booking_id": r["booking_id"],
            "share_id": r["share_id"],
            "message": r["message"],
            "amount_minor": r["amount_minor"],
            "currency": r["currency"],
            "is_read": bool(r["is_read"]),
            "created_at": r["created_at"],
        }
        for r in rows
    ]
    unread_count = sum(1 for item in items if not item["is_read"])
    return jsonify({"notifications": items, "unread_count": unread_count}), 200


@app.post("/api/notifications/read")
def mark_notifications_read():
    user, err = _require_auth()
    if err:
        return err
    data = request.get_json(silent=True) or {}
    ids = data.get("ids")
    with _get_db_conn() as conn:
        if isinstance(ids, list) and ids:
            clean_ids = [int(i) for i in ids if str(i).isdigit()]
            if clean_ids:
                placeholders = ",".join("?" for _ in clean_ids)
                conn.execute(
                    f"UPDATE notifications SET is_read = 1 WHERE user_id = ? AND id IN ({placeholders})",
                    [user["id"], *clean_ids],
                )
        else:
            conn.execute("UPDATE notifications SET is_read = 1 WHERE user_id = ?", (user["id"],))
        conn.commit()
    return jsonify({"ok": True, "unread_count": 0}), 200


@app.get("/api/admin/overview")
def admin_overview():
    _, err = _require_admin()
    if err:
        return err
    with _get_db_conn() as conn:
        total_users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        sw_connections = conn.execute(
            "SELECT COUNT(*) FROM splitwise_connections WHERE access_token != ''"
        ).fetchone()[0]
    with _store_lock:
        active_bookings = [b for b in BOOKINGS.values() if not b.get("deleted", False)]
        total_splits = len(active_bookings)
        paid_shares = sum(1 for b in active_bookings for s in b.get("shares", []) if s.get("status") == "paid")
        pending_shares = sum(1 for b in active_bookings for s in b.get("shares", []) if s.get("status") != "paid")
        total_logs = sum(len(b.get("activity", [])) for b in active_bookings) + len(ADMIN_AUDIT_LOGS)
    return jsonify(
        {
            "total_users": total_users,
            "total_splits": total_splits,
            "paid_shares": paid_shares,
            "pending_shares": pending_shares,
            "total_logs": total_logs,
            "splitwise_connections": sw_connections,
        }
    ), 200


@app.get("/api/admin/logs")
def admin_logs():
    _, err = _require_admin()
    if err:
        return err
    filter_uid = request.args.get("user_id", "").strip()
    filter_bid = request.args.get("booking_id", "").strip().lower()
    filter_status = request.args.get("status", "").strip().lower()

    with _get_db_conn() as conn:
        user_rows = conn.execute("SELECT id, email, name FROM users").fetchall()
    user_map = {r["id"]: {"email": r["email"], "name": r["name"]} for r in user_rows}

    logs: list[dict] = []
    with _store_lock:
        for b in BOOKINGS.values():
            if b.get("deleted", False):
                continue
            uid = b.get("userid")
            if filter_uid and str(uid or "") != filter_uid:
                continue
            bid = b["bookingid"]
            if filter_bid and filter_bid not in bid.lower():
                continue
            uinfo = user_map.get(uid, {"email": "guest", "name": "Guest"})
            for entry in b.get("activity", []):
                st = str(entry.get("status", "info")).lower()
                if filter_status and st != filter_status:
                    continue
                logs.append(
                    {
                        "user_id": uid,
                        "user_email": uinfo["email"],
                        "user_name": uinfo["name"],
                        "booking_id": bid,
                        "booking_title": b["title"],
                        "timestamp": entry.get("timestamp", ""),
                        "status": st,
                        "message": entry.get("message", ""),
                        "eventid": entry.get("eventid", ""),
                    }
                )
        for audit in ADMIN_AUDIT_LOGS:
            uid = audit.get("owner_user_id")
            if filter_uid and str(uid or "") != filter_uid:
                continue
            bid = str(audit.get("booking_id", ""))
            if filter_bid and filter_bid not in bid.lower():
                continue
            st = str(audit.get("status", "admin_delete_split")).lower()
            if filter_status and st != filter_status:
                continue
            uinfo = user_map.get(uid, {"email": "guest", "name": "Guest"})
            logs.append(
                {
                    "user_id": uid,
                    "user_email": uinfo["email"],
                    "user_name": uinfo["name"],
                    "booking_id": bid,
                    "booking_title": audit.get("title", ""),
                    "timestamp": audit.get("timestamp", ""),
                    "status": st,
                    "message": audit.get("message", ""),
                    "eventid": "",
                    "admin_id": audit.get("admin_id"),
                    "admin_email": audit.get("admin_email", ""),
                    "prior_paidcount": audit.get("prior_paidcount", 0),
                    "paid_override": audit.get("paid_override", False),
                }
            )
    logs.sort(key=lambda item: item["timestamp"], reverse=True)
    return jsonify({"logs": logs[:300]}), 200


@app.delete("/api/admin/bookings/<booking_id>")
def admin_delete_booking(booking_id: str):
    admin_user, err = _require_admin()
    if err:
        return err

    plink_ids: set[str] = set()
    hold_pi_ids: set[str] = set()
    with _store_lock:
        booking = BOOKINGS.get(booking_id)
        if not booking or booking.get("deleted", False):
            return jsonify({"error": "Booking not found"}), 404

        prior_paidcount = sum(1 for s in booking["shares"] if s.get("status") == "paid")
        paid_override = prior_paidcount > 0
        owner_uid = booking.get("userid")
        title = booking.get("title", "")
        totalamount = booking.get("totalamount", "")
        currency = booking.get("currency", "usd")

        for share in booking["shares"]:
            if share.get("status") != "paid":
                if share.get("payment_link_id"):
                    plink_ids.add(share["payment_link_id"])
                for rec in share.get("attempt_records", []):
                    if rec.get("payment_link_id"):
                        plink_ids.add(rec["payment_link_id"])
            if share.get("status") == "authorized" and share.get("payment_intent_id"):
                hold_pi_ids.add(share["payment_intent_id"])

        booking["deleted"] = True
        now_iso = datetime.now(timezone.utc).isoformat()
        override_note = f" [ADMIN OVERRIDE: {prior_paidcount} paid share(s)]" if paid_override else ""
        audit_entry = {
            "status": "admin_delete_split",
            "admin_id": admin_user["id"],
            "admin_email": admin_user["email"],
            "booking_id": booking_id,
            "title": title,
            "totalamount": totalamount,
            "currency": currency,
            "prior_paidcount": prior_paidcount,
            "paid_override": paid_override,
            "owner_user_id": owner_uid,
            "timestamp": now_iso,
            "message": (
                f"Admin {admin_user['email']} deleted split '{title}' ({totalamount}, "
                f"owner user_id={owner_uid}, prior_paidcount={prior_paidcount}){override_note}."
            ),
        }
        ADMIN_AUDIT_LOGS.append(audit_entry)
        _save_state()

    try:
        client = _get_stripe_client()
    except RuntimeError:
        client = None

    if client:
        for plink_id in plink_ids:
            _deactivate_payment_link(client, plink_id)
        for pi_id in hold_pi_ids:
            try:
                client.v1.payment_intents.cancel(pi_id)
            except stripe.StripeError as exc:
                app.logger.warning("Could not cancel uncaptured hold (%s)", type(exc).__name__)

    return jsonify(
        {
            "bookingid": booking_id,
            "deleted": True,
            "prior_paidcount": prior_paidcount,
            "paid_override": paid_override,
        }
    ), 200


@app.get("/api/admin/users")
def admin_list_users():
    _, err = _require_admin()
    if err:
        return err
    q = request.args.get("q", "").strip().lower()
    with _get_db_conn() as conn:
        rows = conn.execute("SELECT * FROM users ORDER BY id DESC").fetchall()

    with _store_lock:
        split_counts: dict[int, int] = {}
        for b in BOOKINGS.values():
            if not b.get("deleted", False) and b.get("userid"):
                uid = int(b["userid"])
                split_counts[uid] = split_counts.get(uid, 0) + 1

    users_out = []
    for r in rows:
        u = _serialize_user(r)
        if q and q not in u["name"].lower() and q not in u["email"].lower():
            continue
        u["auth_type"] = "google" if u["has_google"] else "password"
        u["split_count"] = split_counts.get(u["id"], 0)
        users_out.append(u)
    return jsonify({"users": users_out}), 200


@app.get("/api/admin/users/<int:user_id>")
def admin_get_user(user_id: int):
    _, err = _require_admin()
    if err:
        return err
    with _get_db_conn() as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    if not row:
        return jsonify({"error": "User not found"}), 404
    user_info = _serialize_user(row)
    user_info["auth_type"] = "google" if user_info["has_google"] else "password"

    splits = []
    logs = []
    with _store_lock:
        for b in BOOKINGS.values():
            if not b.get("deleted", False) and b.get("userid") == user_id:
                s = _serialize_booking(b)
                splits.append(
                    {
                        "bookingid": s["bookingid"],
                        "title": s["title"],
                        "totalamount": s["totalamount"],
                        "currency": s["currency"],
                        "status": s["status"],
                        "paidcount": s["paidcount"],
                        "totalshares": s["totalshares"],
                        "locked": s["locked"],
                        "createdat": s["createdat"],
                    }
                )
                for entry in b.get("activity", []):
                    logs.append(
                        {
                            "booking_id": s["bookingid"],
                            "booking_title": s["title"],
                            "timestamp": entry.get("timestamp", ""),
                            "status": entry.get("status", "info"),
                            "message": entry.get("message", ""),
                        }
                    )
    splits.sort(key=lambda x: x["createdat"], reverse=True)
    logs.sort(key=lambda x: x["timestamp"], reverse=True)
    sw_conn = _get_splitwise_connection(user_id)
    with _get_db_conn() as conn:
        synced_count = conn.execute(
            "SELECT COUNT(*) FROM external_sync_items WHERE user_id = ? AND provider = 'splitwise'",
            (user_id,),
        ).fetchone()[0]
    sw_summary = (
        {
            "connected": bool(sw_conn["access_token"]),
            "splitwise_user_id": sw_conn["splitwise_user_id"],
            "splitwise_name": sw_conn["splitwise_name"],
            "splitwise_email": sw_conn["splitwise_email"],
            "auto_sync_enabled": bool(sw_conn["auto_sync_enabled"]),
            "connected_at": sw_conn["connected_at"],
            "last_synced_at": sw_conn["last_synced_at"],
            "synced_items_count": synced_count,
        }
        if sw_conn
        else None
    )
    return jsonify({"user": user_info, "splits": splits, "logs": logs[:100], "splitwise_connection": sw_summary}), 200


@app.get("/api/admin/splitwise-connections")
def admin_splitwise_connections():
    _, err = _require_admin()
    if err:
        return err
    with _get_db_conn() as conn:
        rows = conn.execute(
            """
            SELECT sc.user_id, u.email AS user_email, u.name AS user_name,
                   sc.splitwise_user_id, sc.splitwise_name, sc.splitwise_email,
                   sc.auto_sync_enabled, sc.connected_at, sc.last_synced_at,
                   (SELECT COUNT(*) FROM external_sync_items esi WHERE esi.user_id = sc.user_id AND esi.provider = 'splitwise') AS synced_items_count
            FROM splitwise_connections sc
            JOIN users u ON u.id = sc.user_id
            ORDER BY sc.updated_at DESC
            """
        ).fetchall()
    connections = [
        {
            "user_id": r["user_id"],
            "user_email": r["user_email"],
            "user_name": r["user_name"],
            "splitwise_user_id": r["splitwise_user_id"],
            "splitwise_name": r["splitwise_name"],
            "splitwise_email": r["splitwise_email"],
            "auto_sync_enabled": bool(r["auto_sync_enabled"]),
            "connected_at": r["connected_at"],
            "last_synced_at": r["last_synced_at"],
            "synced_items_count": r["synced_items_count"],
        }
        for r in rows
    ]
    return jsonify({"connections": connections}), 200


class ExternalLedgerProvider:
    """Pluggable interface for external group-expense ledgers (e.g., Splitwise)."""
    provider_name = "external"

    def get_current_user(self) -> dict | None:
        raise NotImplementedError

    def list_groups(self) -> list[dict]:
        raise NotImplementedError

    def list_expenses(self) -> list[dict]:
        raise NotImplementedError


class SplitwiseAdapter(ExternalLedgerProvider):
    """Splitwise v3.0 API adapter with deterministic sandbox_demo fallback."""
    provider_name = "splitwise"

    def __init__(self, access_token: str = ""):
        self.access_token = access_token.strip()

    def get_current_user(self) -> dict | None:
        if self.access_token and self.access_token != "demo_token":
            data = _splitwise_api_get(self.access_token, "get_current_user")
            if data and isinstance(data.get("user"), dict):
                return data["user"]
        return {"id": "sw_demo_user", "first_name": "Splitwise", "last_name": "Demo", "email": "splitwise.demo@example.com"}

    def list_groups(self) -> list[dict]:
        if self.access_token and self.access_token != "demo_token":
            data = _splitwise_api_get(self.access_token, "get_groups")
            if data and isinstance(data.get("groups"), list):
                return data["groups"]
        return _splitwise_demo_groups()

    def list_expenses(self) -> list[dict]:
        if self.access_token and self.access_token != "demo_token":
            data = _splitwise_api_get(self.access_token, "get_expenses", params={"limit": 20})
            if data and isinstance(data.get("expenses"), list):
                return data["expenses"]
        return _splitwise_demo_expenses()


def _sync_splitwise_for_user(user_id: int) -> dict:
    """Idempotently sync Splitwise groups & expenses into external_sync_items."""
    conn_row = _get_splitwise_connection(user_id)
    token = conn_row["access_token"] if conn_row else "demo_token"
    adapter = SplitwiseAdapter(token)
    groups = adapter.list_groups()
    expenses = adapter.list_expenses()
    now_iso = datetime.now(timezone.utc).isoformat()
    synced_new = 0
    skipped_unchanged = 0

    with _get_db_conn() as conn:
        for kind, items in (("group", groups), ("expense", expenses)):
            for item in items:
                ext_id = f"{kind}:{item.get('id')}"
                title = str(item.get("name") if kind == "group" else item.get("description") or "Splitwise Item").strip()[:120]
                cur, _ = _normalize_splitwise_currency(item.get("currency_code", "usd"))
                amt = str(item.get("total_amount") if kind == "group" else item.get("cost") or "0.00")
                payload_str = json.dumps(item, sort_keys=True)
                ext_hash = hashlib.sha256(payload_str.encode("utf-8")).hexdigest()

                existing = conn.execute(
                    "SELECT external_hash FROM external_sync_items WHERE user_id = ? AND provider = 'splitwise' AND external_id = ?",
                    (user_id, ext_id),
                ).fetchone()
                if existing and existing["external_hash"] == ext_hash:
                    skipped_unchanged += 1
                    continue

                conn.execute(
                    """
                    INSERT INTO external_sync_items (user_id, provider, external_id, external_hash, title, currency, total_amount, payload_json, synced_at)
                    VALUES (?, 'splitwise', ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(user_id, provider, external_id) DO UPDATE SET
                        external_hash = excluded.external_hash,
                        title = excluded.title,
                        currency = excluded.currency,
                        total_amount = excluded.total_amount,
                        payload_json = excluded.payload_json,
                        synced_at = excluded.synced_at
                    """,
                    (user_id, ext_id, ext_hash, title, cur, amt, payload_str, now_iso),
                )
                synced_new += 1

        conn.execute(
            "UPDATE splitwise_connections SET last_synced_at = ?, sync_cursor = ?, updated_at = ? WHERE user_id = ?",
            (now_iso, now_iso, now_iso, user_id),
        )
        conn.commit()

    with _store_lock:
        ADMIN_AUDIT_LOGS.append(
            {
                "status": "splitwise_sync",
                "admin_id": None,
                "admin_email": "",
                "booking_id": "",
                "title": "Splitwise Auto-Sync",
                "totalamount": "",
                "currency": "",
                "prior_paidcount": 0,
                "paid_override": False,
                "owner_user_id": user_id,
                "timestamp": now_iso,
                "message": f"Splitwise sync for user_id={user_id}: {synced_new} updated, {skipped_unchanged} unchanged.",
            }
        )
        _save_state()

    return {"synced_new": synced_new, "skipped_unchanged": skipped_unchanged, "last_synced_at": now_iso}


def _is_splitwise_oauth_configured() -> bool:
    return bool(SPLITWISE_CLIENT_ID and SPLITWISE_CLIENT_SECRET and SPLITWISE_REDIRECT_URI)


def _get_splitwise_connection(user_id: int) -> sqlite3.Row | None:
    with _get_db_conn() as conn:
        return conn.execute(
            "SELECT * FROM splitwise_connections WHERE user_id = ?", (user_id,)
        ).fetchone()


def _splitwise_api_get(access_token: str, endpoint: str, params: dict | None = None) -> dict | None:
    if not access_token:
        return None
    try:
        resp = requests.get(
            f"https://secure.splitwise.com/api/v3.0/{endpoint}",
            headers={"Authorization": f"Bearer {access_token}"},
            params=params or {},
            timeout=10,
        )
        return resp.json() if resp.ok else None
    except (requests.RequestException, ValueError):
        return None


def _splitwise_demo_groups() -> list[dict]:
    return [
        {
            "id": "sw_grp_tokyo",
            "name": "Tokyo Autumn Retreat",
            "currency_code": "USD",
            "members": [
                {"id": "1", "first_name": "Alice", "last_name": "Rivera", "email": "alice@example.com", "weight": 1},
                {"id": "2", "first_name": "Bob", "last_name": "Chen", "email": "bob@example.com", "weight": 1},
                {"id": "3", "first_name": "Charlie", "last_name": "Patel", "email": "", "weight": 1},
            ],
            "total_amount": "180.00",
        },
        {
            "id": "sw_grp_mumbai",
            "name": "Goa Villa Group (INR Converted)",
            "currency_code": "INR",
            "members": [
                {"id": "1", "first_name": "Maya", "last_name": "", "email": "maya@example.com", "weight": 1},
                {"id": "2", "first_name": "Liam", "last_name": "", "email": "liam@example.com", "weight": 1},
            ],
            "total_amount": "240.00",
        },
    ]


def _splitwise_demo_expenses() -> list[dict]:
    return [
        {
            "id": "sw_exp_rail",
            "description": "Eurostar Group Pass",
            "cost": "260.00",
            "currency_code": "GBP",
            "users": [
                {"user": {"first_name": "Alice", "last_name": "", "email": "alice@example.com"}, "owed_share": "130.00"},
                {"user": {"first_name": "Bob", "last_name": "", "email": "bob@example.com"}, "owed_share": "130.00"},
            ],
        },
        {
            "id": "sw_exp_inr",
            "description": "Mumbai Airport Transfer (INR -> USD)",
            "cost": "90.00",
            "currency_code": "INR",
            "users": [
                {"user": {"first_name": "Alice", "last_name": "", "email": "alice@example.com"}, "owed_share": "45.00"},
                {"user": {"first_name": "Charlie", "last_name": "", "email": ""}, "owed_share": "45.00"},
            ],
        },
    ]


def _normalize_splitwise_currency(raw_currency: str) -> tuple[str, str | None]:
    cur = str(raw_currency or "usd").strip().lower()
    if cur in SUPPORTED_CURRENCIES:
        return cur, None
    return "usd", f"Splitwise currency '{cur.upper()}' is not supported for overseas settlement; normalized to USD. Confirm currency before submitting."


@app.get("/api/splitwise/status")
def splitwise_status():
    user, err = _require_auth()
    if err:
        return err
    conn_row = _get_splitwise_connection(user["id"])
    connected = bool(conn_row and conn_row["access_token"])
    with _get_db_conn() as conn:
        synced_rows = conn.execute(
            "SELECT external_id, title, currency, total_amount, synced_at "
            "FROM external_sync_items WHERE user_id = ? AND provider = 'splitwise' ORDER BY id DESC",
            (user["id"],),
        ).fetchall()
    return jsonify(
        {
            "connected": connected,
            "oauth_configured": _is_splitwise_oauth_configured(),
            "sandbox_demo": not _is_splitwise_oauth_configured(),
            "mock_available": True,
            "auto_sync_enabled": bool(conn_row["auto_sync_enabled"]) if conn_row else True,
            "last_synced_at": conn_row["last_synced_at"] if conn_row else "",
            "synced_items_count": len(synced_rows),
            "synced_items": [dict(r) for r in synced_rows],
            "profile": {
                "splitwise_user_id": conn_row["splitwise_user_id"] if connected else "",
                "name": conn_row["splitwise_name"] if connected else "",
                "email": conn_row["splitwise_email"] if connected else "",
            } if connected else None,
        }
    ), 200


@app.post("/api/splitwise/demo-login")
def splitwise_demo_login():
    """Direct Splitwise portal login & auto-sync when Splitwise OAuth is in demo mode."""
    now_iso = datetime.now(timezone.utc).isoformat()
    demo_email = "splitwise.demo@example.com"
    with _get_db_conn() as conn:
        user_row = conn.execute("SELECT * FROM users WHERE email = ?", (demo_email,)).fetchone()
        if not user_row:
            cur = conn.execute(
                "INSERT INTO users (name, email, phone, password_hash, google_sub, role, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                ("Splitwise Demo", demo_email, "", generate_password_hash(uuid.uuid4().hex), None, "user", now_iso),
            )
            conn.commit()
            user_row = conn.execute("SELECT * FROM users WHERE id = ?", (cur.lastrowid,)).fetchone()
        uid = user_row["id"]
        conn.execute(
            """
            INSERT INTO splitwise_connections (user_id, splitwise_user_id, splitwise_name, splitwise_email, access_token, oauth_state, auto_sync_enabled, connected_at, updated_at)
            VALUES (?, 'sw_demo_user', 'Splitwise Demo', ?, 'demo_token', '', 1, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                access_token = 'demo_token',
                splitwise_user_id = 'sw_demo_user',
                splitwise_name = 'Splitwise Demo',
                splitwise_email = excluded.splitwise_email,
                updated_at = excluded.updated_at
            """,
            (uid, demo_email, now_iso, now_iso),
        )
        conn.commit()
    session["user_id"] = uid
    session.permanent = True
    sync_summary = _sync_splitwise_for_user(uid)
    return jsonify({"user": _serialize_user(user_row), "sync": sync_summary}), 200


@app.post("/api/splitwise/sync")
def splitwise_sync():
    user, err = _require_auth()
    if err:
        return err
    data = request.get_json(silent=True) or {}
    if "auto_sync_enabled" in data:
        enabled = 1 if data["auto_sync_enabled"] else 0
        now_iso = datetime.now(timezone.utc).isoformat()
        with _get_db_conn() as conn:
            conn.execute(
                "UPDATE splitwise_connections SET auto_sync_enabled = ?, updated_at = ? WHERE user_id = ?",
                (enabled, now_iso, user["id"]),
            )
            conn.commit()
    summary = _sync_splitwise_for_user(user["id"])
    return jsonify({"ok": True, **summary}), 200


@app.get("/api/splitwise/auth/start")
def splitwise_auth_start():
    user, err = _require_auth()
    if err:
        return err
    if not _is_splitwise_oauth_configured():
        return jsonify(
            {
                "sandbox_demo": True,
                "mock_available": True,
                "message": "Splitwise OAuth is not configured; demo groups and expenses are ready to import.",
            }
        ), 200

    state_token = uuid.uuid4().hex
    now_iso = datetime.now(timezone.utc).isoformat()
    with _get_db_conn() as conn:
        conn.execute(
            """
            INSERT INTO splitwise_connections (user_id, oauth_state, connected_at, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET oauth_state = excluded.oauth_state, updated_at = excluded.updated_at
            """,
            (user["id"], state_token, now_iso, now_iso),
        )
        conn.commit()

    auth_url = (
        "https://secure.splitwise.com/oauth/authorize"
        f"?response_type=code&client_id={quote(SPLITWISE_CLIENT_ID, safe='')}"
        f"&redirect_uri={quote(SPLITWISE_REDIRECT_URI, safe='')}&state={quote(state_token, safe='')}"
    )
    return jsonify({"auth_url": auth_url}), 200


@app.get("/api/splitwise/auth/callback")
def splitwise_auth_callback():
    user, err = _require_auth()
    if err:
        return err
    if not _is_splitwise_oauth_configured():
        return redirect("/?splitwise=demo")

    code = request.args.get("code", "").strip()
    state = request.args.get("state", "").strip()
    conn_row = _get_splitwise_connection(user["id"])
    if not code or not state or not conn_row or conn_row["oauth_state"] != state:
        return jsonify({"error": "Invalid Splitwise OAuth state or code"}), 400

    try:
        token_resp = requests.post(
            "https://secure.splitwise.com/oauth/token",
            data={
                "grant_type": "authorization_code",
                "client_id": SPLITWISE_CLIENT_ID,
                "client_secret": SPLITWISE_CLIENT_SECRET,
                "redirect_uri": SPLITWISE_REDIRECT_URI,
                "code": code,
            },
            timeout=10,
        )
        token_data = token_resp.json() if token_resp.ok else {}
    except (requests.RequestException, ValueError):
        return jsonify({"error": "Splitwise token exchange failed"}), 502

    access_token = str(token_data.get("access_token", "")).strip()
    if not access_token:
        return jsonify({"error": "Splitwise did not return an access token"}), 502

    me_data = _splitwise_api_get(access_token, "get_current_user") or {}
    sw_user = me_data.get("user") or {}
    sw_id = str(sw_user.get("id", ""))
    sw_name = f"{sw_user.get('first_name', '')} {sw_user.get('last_name', '')}".strip() or "Splitwise User"
    sw_email = str(sw_user.get("email", "")).strip().lower()
    now_iso = datetime.now(timezone.utc).isoformat()

    with _get_db_conn() as conn:
        conn.execute(
            """
            UPDATE splitwise_connections
            SET splitwise_user_id = ?, splitwise_name = ?, splitwise_email = ?,
                access_token = ?, oauth_state = '', updated_at = ?
            WHERE user_id = ?
            """,
            (sw_id, sw_name, sw_email, access_token, now_iso, user["id"]),
        )
        conn.commit()
    return redirect("/?splitwise=connected")


@app.post("/api/splitwise/disconnect")
def splitwise_disconnect():
    user, err = _require_auth()
    if err:
        return err
    with _get_db_conn() as conn:
        conn.execute("DELETE FROM splitwise_connections WHERE user_id = ?", (user["id"],))
        conn.commit()
    return jsonify({"ok": True, "connected": False}), 200


@app.get("/api/splitwise/groups")
def splitwise_groups():
    user, err = _require_auth()
    if err:
        return err
    conn_row = _get_splitwise_connection(user["id"])
    if conn_row and conn_row["access_token"]:
        data = _splitwise_api_get(conn_row["access_token"], "get_groups")
        if data and isinstance(data.get("groups"), list):
            return jsonify({"groups": data["groups"], "source": "splitwise"}), 200
    return jsonify({"groups": _splitwise_demo_groups(), "source": "demo"}), 200


@app.get("/api/splitwise/expenses")
def splitwise_expenses():
    user, err = _require_auth()
    if err:
        return err
    conn_row = _get_splitwise_connection(user["id"])
    if conn_row and conn_row["access_token"]:
        data = _splitwise_api_get(conn_row["access_token"], "get_expenses", params={"limit": 20})
        if data and isinstance(data.get("expenses"), list):
            return jsonify({"expenses": data["expenses"], "source": "splitwise"}), 200
    return jsonify({"expenses": _splitwise_demo_expenses(), "source": "demo"}), 200


@app.post("/api/splitwise/import")
def splitwise_import():
    user, err = _require_auth()
    if err:
        return err
    data = request.get_json(silent=True) or {}
    kind = str(data.get("kind", "expense")).strip().lower()
    item_id = str(data.get("id", "")).strip()
    if not item_id:
        return jsonify({"error": "id is required"}), 400

    conn_row = _get_splitwise_connection(user["id"])
    token = conn_row["access_token"] if conn_row else ""

    if kind == "group":
        groups = (_splitwise_api_get(token, "get_groups") or {}).get("groups") if token else None
        if not isinstance(groups, list):
            groups = _splitwise_demo_groups()
        target = next((g for g in groups if str(g.get("id")) == item_id), None)
        if not target:
            return jsonify({"error": "Splitwise group not found"}), 404
        title = str(target.get("name", "Splitwise Group")).strip()[:120]
        currency, note = _normalize_splitwise_currency(target.get("currency_code", "usd"))
        total_amount = str(target.get("total_amount", "100.00"))
        participants = []
        for m in target.get("members") or []:
            full_name = f"{m.get('first_name', '')} {m.get('last_name', '')}".strip() or "Member"
            email = str(m.get("email", "")).strip().lower()
            participants.append(
                {
                    "name": full_name,
                    "email": email if _valid_email(email) else "",
                    "country_code": "+1",
                    "phone_number": "",
                    "weight": float(m.get("weight", 1) or 1),
                }
            )
    else:
        expenses = (_splitwise_api_get(token, "get_expenses", params={"limit": 20}) or {}).get("expenses") if token else None
        if not isinstance(expenses, list):
            expenses = _splitwise_demo_expenses()
        target = next((e for e in expenses if str(e.get("id")) == item_id), None)
        if not target:
            return jsonify({"error": "Splitwise expense not found"}), 404
        title = str(target.get("description", "Splitwise Expense")).strip()[:120]
        currency, note = _normalize_splitwise_currency(target.get("currency_code", "usd"))
        total_amount = str(target.get("cost", "100.00"))
        participants = []
        for u in target.get("users") or []:
            uinfo = u.get("user") or {}
            full_name = f"{uinfo.get('first_name', '')} {uinfo.get('last_name', '')}".strip() or "Member"
            email = str(uinfo.get("email", "")).strip().lower()
            owed = float(u.get("owed_share", 1) or 1)
            participants.append(
                {
                    "name": full_name,
                    "email": email if _valid_email(email) else "",
                    "country_code": "+1",
                    "phone_number": "",
                    "weight": owed if owed > 0 else 1,
                }
            )

    return jsonify(
        {
            "title": title,
            "currency": currency,
            "total_amount": total_amount,
            "participants": participants,
            "currency_note": note,
        }
    ), 200


@app.get("/api/health")
def health():
    with _store_lock:
        booking_count = len(BOOKINGS)
        event_count = len(PROCESSED_EVENT_IDS)
    return jsonify(
        {
            "ok": True,
            "sandbox_mode": True,
            "stripe_configured": _is_stripe_configured(),
            "webhook_secret_configured": _is_webhook_configured(),
            "active_bookings": booking_count,
            "processed_events": event_count,
        }
    ), 200


@app.post("/api/splits")
def create_split():
    user, err = _require_auth()
    if err:
        return err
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

    manual_capture = bool(data.get("manual_capture", False)) or str(data.get("capture_method", "")).strip().lower() == "manual"
    capture_method = "manual" if manual_capture else "automatic"

    try:
        due_at = _normalize_due_at(data.get("due_at", ""))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    raw_members = data.get("members")
    if not isinstance(raw_members, list) or not raw_members:
        return jsonify({"error": "members must be a non-empty list"}), 400

    members: list[str] = []
    emails: list[str] = []
    country_codes: list[str] = []
    phone_numbers: list[str] = []
    phone_e164s: list[str] = []
    weights: list[Decimal] = []
    for item in raw_members:
        if isinstance(item, dict):
            name = str(item.get("name", "")).strip()
            email = str(item.get("email", "")).strip().lower()
            raw_cc = str(item.get("country_code", "")).strip()
            raw_phone = str(item.get("phone_number", item.get("phone", ""))).strip()
            raw_weight = item.get("weight", 1)
        else:
            name = str(item).strip()
            email = ""
            raw_cc = ""
            raw_phone = ""
            raw_weight = 1
        if name:
            if len(name) > 80:
                return jsonify({"error": "Participant names must be 80 characters or fewer"}), 400
            if not email or not _valid_email(email):
                return jsonify({"error": f"A valid email address is required for '{name}'"}), 400
            try:
                cc, local_digits, e164 = _normalize_phone(raw_cc, raw_phone)
            except ValueError as exc:
                return jsonify({"error": f"{exc} (for '{name}')"}), 400
            try:
                weight = Decimal(str(raw_weight))
            except (InvalidOperation, ValueError, TypeError):
                return jsonify({"error": f"Invalid weight for member '{name}'"}), 400
            if not weight.is_finite() or weight <= 0:
                return jsonify({"error": f"Weight for member '{name}' must be positive"}), 400
            members.append(name)
            emails.append(email)
            country_codes.append(cc)
            phone_numbers.append(local_digits)
            phone_e164s.append(e164)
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
        for idx, (member_name, member_email, cc, local_num, e164, member_weight, share_cents) in enumerate(
            zip(members, emails, country_codes, phone_numbers, phone_e164s, weights, share_amounts), start=1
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
                capture_method=capture_method,
            )
            plink_id = stripe_object_id if mode == "link" else None
            shares.append(
                {
                    "shareid": share_id,
                    "name": member_name,
                    "email": member_email,
                    "country_code": cc,
                    "phone_number": local_num,
                    "phone_e164": e164,
                    "customerid": customer_id,
                    "weight": float(member_weight),
                    "amountcents": share_cents,
                    "amountformatted": _format_minor_units(share_cents, currency),
                    "creditedcents": 0,
                    "creditedformatted": _format_minor_units(0, currency),
                    "status": "pending",
                    "attempts": 1,
                    "paymenturl": payment_url,
                    "stripeobjectid": stripe_object_id,
                    "payment_link_id": plink_id,
                }
            )
    except stripe.StripeError as exc:
        app.logger.error("Stripe API error creating split (%s)", type(exc).__name__)
        return jsonify({"error": "Stripe could not create the payment surfaces. Check server configuration and try again."}), 502

    booking = {
        "bookingid": booking_id,
        "userid": session.get("user_id"),
        "title": title,
        "totalamount": _format_minor_units(total_cents, currency),
        "totalcents": total_cents,
        "currency": currency,
        "mode": mode,
        "capture_method": capture_method,
        "due_at": due_at,
        "createdat": created_at.isoformat(),
        "shares": shares,
    }

    with _store_lock:
        for share in shares:
            share["attempt_records"] = [
                {
                    "attempt": 1,
                    "refid": _attempt_refid(share["shareid"], 1),
                    "status": "pending",
                    "superseded": False,
                    "payment_link_id": share.get("payment_link_id"),
                }
            ]
        BOOKINGS[booking_id] = booking
        _save_state()
        payload = _serialize_booking(booking)

    return jsonify(payload), 201


@app.get("/api/bookings")
def list_bookings():
    user, err = _require_auth()
    if err:
        return err
    uid = user["id"]
    with _store_lock:
        bookings = [
            _serialize_booking(booking)
            for booking in BOOKINGS.values()
            if not booking.get("deleted", False) and booking.get("userid") == uid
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
    user, err = _require_auth()
    if err:
        return err
    plink_ids: set[str] = set()
    hold_pi_ids: set[str] = set()
    with _store_lock:
        booking = BOOKINGS.get(bookingid)
        if not booking or booking.get("deleted", False):
            return jsonify({"error": "Booking not found"}), 404
        if not _booking_accessible(booking, user["id"]):
            return jsonify({"error": "Forbidden: booking belongs to another user"}), 403
        paid_count = sum(1 for share in booking["shares"] if share["status"] == "paid")
        if paid_count > 0:
            return jsonify({"error": "Cannot delete a split after any share has been paid"}), 409
        for share in booking["shares"]:
            if share.get("payment_link_id"):
                plink_ids.add(share["payment_link_id"])
            for rec in share.get("attempt_records", []):
                if rec.get("payment_link_id"):
                    plink_ids.add(rec["payment_link_id"])
            if share.get("status") == "authorized" and share.get("payment_intent_id"):
                hold_pi_ids.add(share["payment_intent_id"])
        booking["deleted"] = True
        _save_state()

    try:
        client = _get_stripe_client()
    except RuntimeError:
        client = None

    if client:
        for plink_id in plink_ids:
            _deactivate_payment_link(client, plink_id)
        for pi_id in hold_pi_ids:
            try:
                client.v1.payment_intents.cancel(pi_id)
            except stripe.StripeError as exc:
                app.logger.warning("Could not cancel uncaptured hold (%s)", type(exc).__name__)

    return jsonify({"bookingid": bookingid, "deleted": True}), 200


@app.patch("/api/bookings/<bookingid>")
def update_booking(bookingid: str):
    """Edit an unpaid split (paidcount == 0), superseding prior share links."""
    user, err = _require_auth()
    if err:
        return err

    data = request.get_json(silent=True) or {}
    with _store_lock:
        booking = BOOKINGS.get(bookingid)
        if not booking or booking.get("deleted", False):
            return jsonify({"error": "Booking not found"}), 404
        if not _booking_accessible(booking, user["id"]):
            return jsonify({"error": "Forbidden: booking belongs to another user"}), 403
        paid_count = sum(1 for share in booking["shares"] if share["status"] == "paid")
        if paid_count > 0:
            return jsonify({"error": "Cannot edit a split after any share has been paid"}), 409

        title = str(data.get("title", booking["title"])).strip()
        if not title:
            return jsonify({"error": "title is required"}), 400
        if len(title) > 120:
            return jsonify({"error": "title must be 120 characters or fewer"}), 400

        currency = str(data.get("currency", booking["currency"])).strip().lower()
        if currency not in SUPPORTED_CURRENCIES:
            return jsonify({"error": "currency must be one of USD, EUR, GBP, SGD, CAD, or AUD"}), 400

        mode = str(data.get("mode", booking["mode"])).strip().lower()
        if mode not in {"checkout", "link"}:
            return jsonify({"error": "mode must be 'checkout' or 'link'"}), 400

        if "manual_capture" in data or "capture_method" in data:
            manual_capture = bool(data.get("manual_capture", False)) or str(data.get("capture_method", "")).strip().lower() == "manual"
            capture_method = "manual" if manual_capture else "automatic"
        else:
            capture_method = booking.get("capture_method", "automatic")

        old_plink_ids: set[str] = set()
        for old_share in booking["shares"]:
            if old_share.get("payment_link_id"):
                old_plink_ids.add(old_share["payment_link_id"])
            for rec in old_share.get("attempt_records", []):
                if rec.get("payment_link_id"):
                    old_plink_ids.add(rec["payment_link_id"])

        raw_members = data.get("members")
        if not isinstance(raw_members, list) or not raw_members:
            return jsonify({"error": "members must be a non-empty list"}), 400

        members: list[str] = []
        emails: list[str] = []
        country_codes: list[str] = []
        phone_numbers: list[str] = []
        phone_e164s: list[str] = []
        weights: list[Decimal] = []
        for item in raw_members:
            if isinstance(item, dict):
                name = str(item.get("name", "")).strip()
                email = str(item.get("email", "")).strip().lower()
                raw_cc = str(item.get("country_code", "")).strip()
                raw_phone = str(item.get("phone_number", item.get("phone", ""))).strip()
                raw_weight = item.get("weight", 1)
            else:
                name = str(item).strip()
                email = ""
                raw_cc = ""
                raw_phone = ""
                raw_weight = 1
            if name:
                if not email or not _valid_email(email):
                    return jsonify({"error": f"A valid email address is required for '{name}'"}), 400
                try:
                    cc, local_digits, e164 = _normalize_phone(raw_cc, raw_phone)
                except ValueError as exc:
                    return jsonify({"error": f"{exc} (for '{name}')"}), 400
                try:
                    weight = Decimal(str(raw_weight))
                except (InvalidOperation, ValueError, TypeError):
                    return jsonify({"error": f"Invalid weight for member '{name}'"}), 400
                if weight <= 0:
                    return jsonify({"error": f"Weight for member '{name}' must be positive"}), 400
                members.append(name)
                emails.append(email)
                country_codes.append(cc)
                phone_numbers.append(local_digits)
                phone_e164s.append(e164)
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
        except RuntimeError:
            return jsonify({"error": "Stripe is not configured. Set valid server-side credentials."}), 503

        edit_rev = int(booking.get("edit_rev", 0)) + 1

    # Create fresh Stripe payment surfaces for the edited shares
    new_shares: list[dict] = []
    try:
        for idx, (member_name, member_email, cc, local_num, e164, member_weight, share_cents) in enumerate(
            zip(members, emails, country_codes, phone_numbers, phone_e164s, weights, share_amounts), start=1
        ):
            share_id = f"sh_{idx}_r{edit_rev}_{uuid.uuid4().hex[:6]}"
            payment_url, stripe_object_id, customer_id = _create_stripe_share_payment(
                client=client,
                mode=mode,
                title=title,
                currency=currency,
                share_cents=share_cents,
                member_name=member_name,
                booking_id=bookingid,
                share_id=share_id,
                attempt=1,
                member_email=member_email,
                capture_method=capture_method,
            )
            plink_id = stripe_object_id if mode == "link" else None
            new_shares.append(
                {
                    "shareid": share_id,
                    "name": member_name,
                    "email": member_email,
                    "country_code": cc,
                    "phone_number": local_num,
                    "phone_e164": e164,
                    "customerid": customer_id,
                    "weight": float(member_weight),
                    "amountcents": share_cents,
                    "amountformatted": _format_minor_units(share_cents, currency),
                    "creditedcents": 0,
                    "creditedformatted": _format_minor_units(0, currency),
                    "status": "pending",
                    "attempts": 1,
                    "paymenturl": payment_url,
                    "stripeobjectid": stripe_object_id,
                    "payment_link_id": plink_id,
                    "attempt_records": [
                        {
                            "attempt": 1,
                            "refid": _attempt_refid(share_id, 1),
                            "status": "pending",
                            "superseded": False,
                            "payment_link_id": plink_id,
                        }
                    ],
                }
            )
    except stripe.StripeError as exc:
        app.logger.error("Stripe API error editing split (%s)", type(exc).__name__)
        return jsonify({"error": "Stripe could not create updated payment links. Try again."}), 502

    for old_plink in old_plink_ids:
        _deactivate_payment_link(client, old_plink)

    with _store_lock:
        current = BOOKINGS.get(bookingid)
        if not current or current.get("deleted", False):
            return jsonify({"error": "Booking not found"}), 404
        if sum(1 for s in current["shares"] if s["status"] == "paid") > 0:
            return jsonify({"error": "Cannot edit a split after any share has been paid"}), 409

        superseded_ids = current.setdefault("superseded_share_ids", [])
        for old_share in current["shares"]:
            superseded_ids.append(old_share["shareid"])
            for rec in old_share.get("attempt_records", []):
                rec["superseded"] = True
                if rec.get("payment_link_id"):
                    rec["deactivated"] = True

        current["edit_rev"] = edit_rev
        current["title"] = title
        current["totalamount"] = _format_minor_units(total_cents, currency)
        current["totalcents"] = total_cents
        current["currency"] = currency
        current["mode"] = mode
        current["capture_method"] = capture_method
        if "due_at" in data:
            try:
                current["due_at"] = _normalize_due_at(data.get("due_at", ""))
            except ValueError as exc:
                return jsonify({"error": str(exc)}), 400
        current["shares"] = new_shares
        _append_activity(current, f"Split edited (rev {edit_rev}); prior unpaid links superseded.", "info")
        _save_state()
        payload = _serialize_booking(current)

    return jsonify(payload), 200


@app.post("/api/shares/<shareid>/reissue")
def reissue_share_link_by_share(shareid: str):
    """Reissue a share using its globally unique share id."""
    user, err = _require_auth()
    if err:
        return err
    with _store_lock:
        booking_id = next(
            (
                booking["bookingid"]
                for booking in BOOKINGS.values()
                if not booking.get("deleted", False)
                and _booking_accessible(booking, user["id"])
                and any(share["shareid"] == shareid for share in booking["shares"])
            ),
            None,
        )
    if not booking_id:
        return jsonify({"error": "Share not found"}), 404
    return reissue_share_link(booking_id, shareid)


@app.post("/api/bookings/<bookingid>/shares/<shareid>/reissue")
def reissue_share_link(bookingid: str, shareid: str):
    user, err = _require_auth()
    if err:
        return err
    # Keep this lock through the Stripe request so concurrent reissues cannot
    # create multiple live surfaces with the same attempt number.
    with _store_lock:
        booking = BOOKINGS.get(bookingid)
        if not booking or booking.get("deleted", False):
            return jsonify({"error": "Booking not found"}), 404
        if not _booking_accessible(booking, user["id"]):
            return jsonify({"error": "Forbidden: booking belongs to another user"}), 403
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
        capture_method = booking.get("capture_method", "automatic")
        prev_plink_id = target_share.get("payment_link_id") if mode == "link" else None
        if currency not in SUPPORTED_CURRENCIES:
            return jsonify({"error": "Cannot reissue a split created with an unsupported currency"}), 409

        records = target_share.setdefault("attempt_records", [])
        for record in records:
            if record.get("attempt") == target_share.get("attempts", 1):
                record["superseded"] = True
        target_share["attempts"] = next_attempt
        target_share["status"] = "pending"
        records.append({"attempt": next_attempt, "refid": _attempt_refid(shareid, next_attempt), "status": "creating", "superseded": False, "payment_link_id": None})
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
            capture_method=capture_method,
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

    deactivated_prev = _deactivate_payment_link(client, prev_plink_id) if prev_plink_id else False
    new_plink_id = stripe_object_id if mode == "link" else None

    with _store_lock:
        current_booking = BOOKINGS.get(bookingid)
        current_share = next((s for s in current_booking["shares"] if s["shareid"] == shareid), None) if current_booking else None
        if not current_share or current_share.get("attempts") != next_attempt or current_booking.get("deleted", False):
            return jsonify({"error": "The payment attempt was superseded before it could be saved"}), 409
        current_share["paymenturl"] = payment_url
        current_share["stripeobjectid"] = stripe_object_id
        current_share["payment_link_id"] = new_plink_id
        if customer_id:
            current_share["customerid"] = customer_id
        for record in current_share.get("attempt_records", []):
            if record.get("attempt") == next_attempt:
                record["status"] = "pending"
                record["payment_link_id"] = new_plink_id
            elif deactivated_prev and record.get("payment_link_id") == prev_plink_id:
                record["deactivated"] = True
        _append_activity(current_booking, f"Replacement payment surface created for share {shareid}.", "info")
        _save_state()
        payload = _serialize_booking(current_booking)

    return jsonify(payload), 200


@app.post("/api/bookings/<bookingid>/capture")
def capture_booking_holds(bookingid: str):
    """Capture all authorized PaymentIntents for a manual-capture booking."""
    user, err = _require_auth()
    if err:
        return err

    with _store_lock:
        booking = BOOKINGS.get(bookingid)
        if not booking or booking.get("deleted", False):
            return jsonify({"error": "Booking not found"}), 404
        if not _booking_accessible(booking, user["id"]):
            return jsonify({"error": "Forbidden: booking belongs to another user"}), 403
        if booking.get("capture_method") != "manual":
            return jsonify({"error": "Booking does not use manual capture"}), 400
        authorized_shares = [
            (s["shareid"], s["name"], s.get("attempts", 1), s.get("payment_intent_id"), s.get("stripeobjectid"))
            for s in booking["shares"]
            if s["status"] == "authorized"
        ]
        mode = booking["mode"]

    if not authorized_shares:
        return jsonify({"error": "No authorized holds are ready to capture"}), 400

    try:
        client = _get_stripe_client()
    except RuntimeError:
        return jsonify({"error": "Stripe is not configured. Set valid server-side credentials."}), 503

    captured_ids: dict[str, str] = {}
    for share_id, member_name, attempt, pi_id, obj_id in authorized_shares:
        try:
            resolved_pi = pi_id
            if not resolved_pi and mode == "checkout" and obj_id:
                sess = client.v1.checkout.sessions.retrieve(obj_id)
                raw_pi = getattr(sess, "payment_intent", None)
                resolved_pi = raw_pi.id if hasattr(raw_pi, "id") else raw_pi
            if not resolved_pi:
                return jsonify({"error": f"Missing PaymentIntent for authorized share {member_name}"}), 409
            client.v1.payment_intents.capture(
                resolved_pi,
                options={"idempotency_key": f"{bookingid}:{share_id}:capture:{attempt}"},
            )
            captured_ids[share_id] = resolved_pi
        except stripe.StripeError as exc:
            app.logger.error("Stripe capture error (%s)", type(exc).__name__)
            return jsonify({"error": f"Stripe could not capture hold for {member_name}."}), 502

    with _store_lock:
        current = BOOKINGS.get(bookingid)
        if not current or current.get("deleted", False):
            return jsonify({"error": "Booking not found"}), 404
        for share in current["shares"]:
            sid = share["shareid"]
            if sid in captured_ids:
                share["status"] = "paid"
                share["payment_intent_id"] = captured_ids[sid]
                _append_activity(current, f"Captured authorized hold for {share['name']}.", "paid")
                _notify_paid_share(current, share)
        _save_state()
        payload = _serialize_booking(current)

    return jsonify(payload), 200


@app.post("/api/bookings/<bookingid>/cancel-holds")
def cancel_booking_holds(bookingid: str):
    """Cancel uncaptured authorized holds for a manual-capture booking."""
    user, err = _require_auth()
    if err:
        return err

    with _store_lock:
        booking = BOOKINGS.get(bookingid)
        if not booking or booking.get("deleted", False):
            return jsonify({"error": "Booking not found"}), 404
        if not _booking_accessible(booking, user["id"]):
            return jsonify({"error": "Forbidden: booking belongs to another user"}), 403
        if booking.get("capture_method") != "manual":
            return jsonify({"error": "Booking does not use manual capture"}), 400
        if any(s["status"] == "paid" for s in booking["shares"]):
            return jsonify({"error": "Cannot cancel holds after shares have been captured"}), 409
        authorized_shares = [
            (s["shareid"], s["name"], s.get("attempts", 1), s.get("payment_intent_id"), s.get("stripeobjectid"))
            for s in booking["shares"]
            if s["status"] == "authorized"
        ]
        mode = booking["mode"]

    if not authorized_shares:
        return jsonify({"error": "No authorized holds to release"}), 400

    try:
        client = _get_stripe_client()
    except RuntimeError:
        return jsonify({"error": "Stripe is not configured. Set valid server-side credentials."}), 503

    canceled_ids: set[str] = set()
    for share_id, member_name, attempt, pi_id, obj_id in authorized_shares:
        try:
            resolved_pi = pi_id
            if not resolved_pi and mode == "checkout" and obj_id:
                sess = client.v1.checkout.sessions.retrieve(obj_id)
                raw_pi = getattr(sess, "payment_intent", None)
                resolved_pi = raw_pi.id if hasattr(raw_pi, "id") else raw_pi
            if resolved_pi:
                client.v1.payment_intents.cancel(
                    resolved_pi,
                    options={"idempotency_key": f"{bookingid}:{share_id}:cancel:{attempt}"},
                )
            canceled_ids.add(share_id)
        except stripe.StripeError as exc:
            app.logger.error("Stripe cancel hold error (%s)", type(exc).__name__)
            return jsonify({"error": f"Stripe could not release hold for {member_name}."}), 502

    with _store_lock:
        current = BOOKINGS.get(bookingid)
        if not current or current.get("deleted", False):
            return jsonify({"error": "Booking not found"}), 404
        for share in current["shares"]:
            if share["shareid"] in canceled_ids:
                share["status"] = "canceled"
                _append_activity(current, f"Released uncaptured hold for {share['name']}.", "info")
        _save_state()
        payload = _serialize_booking(current)

    return jsonify(payload), 200


@app.post("/api/bookings/<bookingid>/shares/<shareid>/credit")
def credit_share_customer_balance(bookingid: str, shareid: str):
    """Apply a negative Customer balance transaction credit for overpayments or adjustments."""
    user, err = _require_auth()
    if err:
        return err
    data = request.get_json(silent=True) or {}

    with _store_lock:
        booking = BOOKINGS.get(bookingid)
        if not booking or booking.get("deleted", False):
            return jsonify({"error": "Booking not found"}), 404
        if not _booking_accessible(booking, user["id"]):
            return jsonify({"error": "Forbidden: booking belongs to another user"}), 403
        target_share = next((s for s in booking["shares"] if s["shareid"] == shareid), None)
        if not target_share:
            return jsonify({"error": "Share not found"}), 404

        currency = booking["currency"]
        try:
            credit_cents = _to_minor_units(data.get("amount"), currency)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        if credit_cents > booking["totalcents"]:
            return jsonify({"error": "Credit amount cannot exceed total booking amount"}), 400

        share_name = target_share["name"]
        share_email = target_share.get("email", "")
        customer_id = target_share.get("customerid")
        credit_idx = len(target_share.get("credit_records", [])) + 1
        title = booking["title"]

    reason = str(data.get("reason", "")).strip()[:200] or f"Adjustment credit for {title} ({share_name})"

    try:
        client = _get_stripe_client()
        if not customer_id:
            cust_params: dict = {
                "name": share_name,
                "metadata": {
                    "booking_id": bookingid,
                    "bookingid": bookingid,
                    "share_id": shareid,
                    "shareid": shareid,
                },
            }
            if share_email:
                cust_params["email"] = share_email
            customer = client.v1.customers.create(
                params=cust_params,
                options={"idempotency_key": f"{bookingid}:{shareid}:credit-customer"},
            )
            customer_id = customer.id

        txn = client.v1.customers.balance_transactions.create(
            customer_id,
            params={
                "amount": -credit_cents,
                "currency": currency,
                "description": reason,
                "metadata": {
                    "booking_id": bookingid,
                    "bookingid": bookingid,
                    "share_id": shareid,
                    "shareid": shareid,
                },
            },
            options={"idempotency_key": f"{bookingid}:{shareid}:credit:{credit_idx}"},
        )
    except RuntimeError:
        return jsonify({"error": "Stripe is not configured. Set valid server-side credentials."}), 503
    except stripe.StripeError as exc:
        app.logger.error("Stripe customer credit error (%s)", type(exc).__name__)
        return jsonify({"error": "Stripe could not record customer balance credit."}), 502

    with _store_lock:
        current = BOOKINGS.get(bookingid)
        current_share = next((s for s in current["shares"] if s["shareid"] == shareid), None) if current else None
        if not current_share:
            return jsonify({"error": "Share not found"}), 404
        current_share["customerid"] = customer_id
        current_share.setdefault("credit_records", []).append(
            {
                "txn_id": getattr(txn, "id", None),
                "amountcents": credit_cents,
                "reason": reason,
                "createdat": datetime.now(timezone.utc).isoformat(),
            }
        )
        new_credited = int(current_share.get("creditedcents", 0)) + credit_cents
        current_share["creditedcents"] = new_credited
        current_share["creditedformatted"] = _format_minor_units(new_credited, currency)
        _append_activity(
            current,
            f"Applied {_format_minor_units(credit_cents, currency)} customer balance credit for {share_name}.",
            "info",
        )
        _save_state()
        payload = _serialize_booking(current)

    return jsonify(payload), 200


@app.get("/api/bookings/<bookingid>")
def get_booking(bookingid: str):
    user, err = _require_auth()
    if err:
        return err
    with _store_lock:
        booking = BOOKINGS.get(bookingid)
        if not booking or booking.get("deleted", False):
            return jsonify({"error": "Booking not found"}), 404
        if not _booking_accessible(booking, user["id"]):
            return jsonify({"error": "Forbidden: booking belongs to another user"}), 403
        payload = _serialize_booking(booking)
    return jsonify(payload), 200


@app.patch("/api/shares/<share_id>/contact")
def update_share_contact(share_id: str):
    """Inline edit for participant email and international phone on any share."""
    user, err = _require_auth()
    if err:
        return err
    data = request.get_json(silent=True) or {}
    email = str(data.get("email", "")).strip().lower()
    raw_cc = str(data.get("country_code", "")).strip()
    raw_phone = str(data.get("phone_number", data.get("phone", ""))).strip()

    if not email or not _valid_email(email):
        return jsonify({"error": "A valid email address is required"}), 400
    try:
        cc, local_digits, e164 = _normalize_phone(raw_cc, raw_phone)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    with _store_lock:
        booking = next(
            (
                b for b in BOOKINGS.values()
                if not b.get("deleted", False)
                and _booking_accessible(b, user["id"])
                and any(s["shareid"] == share_id for s in b["shares"])
            ),
            None,
        )
        if not booking:
            return jsonify({"error": "Share not found"}), 404
        target_share = next(s for s in booking["shares"] if s["shareid"] == share_id)
        target_share["email"] = email
        target_share["country_code"] = cc
        target_share["phone_number"] = local_digits
        target_share["phone_e164"] = e164
        _append_activity(booking, f"Updated contact details for {target_share['name']} ({share_id}).", "info")
        _save_state()
        payload = _serialize_booking(booking)

    return jsonify(payload), 200


@app.post("/api/shares/<share_id>/remind")
def remind_share(share_id: str):
    user, err = _require_auth()
    if err:
        return err
    data = request.get_json(silent=True) or {}
    provided_email = str(data.get("email", "")).strip().lower() if "email" in data else None

    with _store_lock:
        booking = next(
            (
                b for b in BOOKINGS.values()
                if not b.get("deleted", False)
                and _booking_accessible(b, user["id"])
                and any(s["shareid"] == share_id for s in b["shares"])
            ),
            None,
        )
        if not booking:
            return jsonify({"error": "Share not found"}), 404
        target_share = next(s for s in booking["shares"] if s["shareid"] == share_id)
        if target_share["status"] == "paid":
            return jsonify({"error": "Share is already paid"}), 409
        if provided_email is not None:
            if not provided_email or not _valid_email(provided_email):
                return jsonify({"error": "A valid email address is required"}), 400
            target_share["email"] = provided_email
            _save_state()
        effective_email = str(target_share.get("email", "")).strip()
        if not effective_email or not _valid_email(effective_email):
            return jsonify({"error": "Participant has no email address"}), 400
        booking_id = booking["bookingid"]

    res = _dispatch_reminder(booking_id, share_id)
    if not res:
        return jsonify({"error": "Share not found"}), 404

    with _store_lock:
        serialized = _serialize_booking(BOOKINGS[booking_id])

    resp_payload: dict = {
        "status": res["status"],
        "email_status": res["email_status"],
        "sms_status": res["sms_status"],
        "phone_e164": res["phone_e164"],
        "message_preview": res["message_preview"],
        "shareid": share_id,
        "booking": serialized,
    }
    if "mailto_url" in res:
        resp_payload["mailto_url"] = res["mailto_url"]
    if "sms_url" in res:
        resp_payload["sms_url"] = res["sms_url"]
    return jsonify(resp_payload), 200


@app.post("/api/bookings/<booking_id>/remind-all")
def remind_all_shares(booking_id: str):
    user, err = _require_auth()
    if err:
        return err

    with _store_lock:
        booking = BOOKINGS.get(booking_id)
        if not booking or booking.get("deleted", False):
            return jsonify({"error": "Booking not found"}), 404
        if not _booking_accessible(booking, user["id"]):
            return jsonify({"error": "Forbidden: booking belongs to another user"}), 403
        eligible_ids: list[str] = []
        skipped: list[str] = []
        for share in booking["shares"]:
            if share["status"] == "paid":
                continue
            email_addr = str(share.get("email", "")).strip()
            if email_addr and _valid_email(email_addr):
                eligible_ids.append(share["shareid"])
            else:
                skipped.append(share["name"])

    if not eligible_ids:
        return jsonify({"error": "No unpaid shares with email addresses"}), 400

    results = []
    for sid in eligible_ids:
        res = _dispatch_reminder(booking_id, sid)
        if res:
            results.append(res)

    with _store_lock:
        serialized = _serialize_booking(BOOKINGS[booking_id])

    overall_status = "sent" if results and all(r["status"] == "sent" for r in results) else "fallback"
    return jsonify(
        {
            "status": overall_status,
            "results": results,
            "skipped": skipped,
            "booking": serialized,
        }
    ), 200


def _deterministic_parse_split(prompt: str) -> dict:
    """Deterministic fallback parser for natural-language split prompts."""
    text = prompt.strip()
    email_map: dict[str, str] = {}
    email_pattern = r"([A-Za-z][A-Za-z'-]*)\s*[\(<:\[]?\s*([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})\s*[\)>\]]?"
    for m in re.finditer(email_pattern, text):
        email_map[m.group(1).strip().title()] = m.group(2).strip().lower()

    text_wo = re.sub(
        r"\s*[\(<\[]?\s*[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\s*[\)>\]]?",
        "",
        text,
    )

    currency = "usd"
    symbol_map = {"$": "usd", "€": "eur", "£": "gbp", "S$": "sgd", "C$": "cad", "A$": "aud"}
    for sym, cur in symbol_map.items():
        if sym in text_wo:
            currency = cur
            break

    cur_match = re.search(r"\b(usd|eur|gbp|sgd|cad|aud)\b", text_wo, re.IGNORECASE)
    if cur_match:
        currency = cur_match.group(1).lower()

    amt_match = re.search(
        r"(?:[$€£]|(?:usd|eur|gbp|sgd|cad|aud)\s*)?(\d+(?:\.\d{1,2})?)\s*(?:usd|eur|gbp|sgd|cad|aud)?",
        text_wo,
        re.IGNORECASE,
    )
    amount = amt_match.group(1) if amt_match else "100.00"

    names: list[str] = []
    people_match = re.search(
        r"\b(?:between|among|for|with)\s+([A-Za-z0-9_ ,'-]+?)(?:[.;]|$|\b(?:where|and\s+\w+\s+pays|\w+\s+pays))",
        text_wo,
        re.IGNORECASE,
    )
    if people_match:
        raw_people = people_match.group(1)
        parts = re.split(r"\s*,\s*|\s+and\s+", raw_people)
        names = [p.strip().title() for p in parts if p.strip() and p.strip().lower() != "and"]

    if not names:
        names = ["Alice", "Bob", "Charlie"]

    pct_overrides: dict[str, float] = {}
    for m in re.finditer(r"\b([A-Za-z0-9_]+)\s+(?:pays|gets|takes|covers)\s+(\d+(?:\.\d+)?)\s*%", text_wo, re.IGNORECASE):
        who = m.group(1).strip().title()
        pct = float(m.group(2))
        if who in names and 0 < pct < 100:
            pct_overrides[who] = pct

    participants: list[dict] = []
    each_other = 1.0
    if pct_overrides and len(pct_overrides) < len(names):
        used_pct = sum(pct_overrides.values())
        remaining_pct = max(1.0, 100.0 - used_pct)
        other_count = len(names) - len(pct_overrides)
        each_other = round(remaining_pct / other_count, 2)

    for name in names:
        if pct_overrides and len(pct_overrides) < len(names):
            w = pct_overrides.get(name, each_other)
        else:
            w = 1
        participants.append({
            "name": name,
            "email": email_map.get(name, ""),
            "country_code": "+1",
            "phone_number": "",
            "weight": w,
        })

    title = "Group Split"
    title_match = re.search(
        r"split\s+(?:[$€£]?\d+(?:\.\d{1,2})?\s*(?:usd|eur|gbp|sgd|cad|aud)?\s+)?(.+?)\s+\b(?:between|among|for|with)\b",
        text_wo,
        re.IGNORECASE,
    )
    if title_match:
        candidate = title_match.group(1).strip(" -:;,.")
        if candidate:
            title = candidate[:80].title()

    return {
        "title": title,
        "amount": amount,
        "currency": currency if currency in SUPPORTED_CURRENCIES else "usd",
        "participants": participants,
        "source": "deterministic",
    }


def _normalize_parsed_split(parsed: dict, source: str) -> dict | None:
    try:
        title = str(parsed.get("title", "")).strip() or "Group Split"
        currency = str(parsed.get("currency", "usd")).strip().lower()
        if currency not in SUPPORTED_CURRENCIES:
            currency = "usd"
        amount = str(parsed.get("amount", "100.00")).strip()
        Decimal(amount)
        raw_parts = parsed.get("participants") or []
        participants = []
        for p in raw_parts:
            if isinstance(p, dict) and str(p.get("name", "")).strip():
                w = float(p.get("weight", 1))
                raw_email = str(p.get("email", "")).strip().lower()
                raw_cc = str(p.get("country_code", "+1")).strip() or "+1"
                raw_phone = re.sub(r"\D", "", str(p.get("phone_number", "")).strip())
                participants.append({
                    "name": str(p["name"]).strip(),
                    "email": raw_email if _valid_email(raw_email) else "",
                    "country_code": raw_cc if raw_cc.startswith("+") else f"+{re.sub(r'[^0-9]', '', raw_cc) or '1'}",
                    "phone_number": raw_phone,
                    "weight": w if w > 0 else 1,
                })
        if not participants:
            return None
        return {
            "title": title[:80],
            "amount": amount,
            "currency": currency,
            "participants": participants,
            "source": source,
        }
    except (InvalidOperation, ValueError, TypeError):
        return None


@app.post("/api/agents/parse-split")
def agent_parse_split():
    user, err = _require_auth()
    if err:
        return err
    data = request.get_json(silent=True) or {}
    prompt = str(data.get("prompt", "")).strip()
    if not prompt:
        return jsonify({"error": "prompt is required"}), 400

    system_instruction = (
        "Extract a structured group payment split from the user prompt. "
        "Return ONLY valid JSON with keys: title (string), amount (string number), "
        "currency (lowercase 3-letter code from usd, eur, gbp, sgd, cad, aud), "
        "and participants (array of {name: string, email: optional string, weight: positive number})."
    )

    if OPENAI_API_KEY:
        try:
            resp = requests.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {OPENAI_API_KEY}", "Content-Type": "application/json"},
                json={
                    "model": "gpt-4o-mini",
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {"role": "system", "content": system_instruction},
                        {"role": "user", "content": prompt},
                    ],
                    "temperature": 0.1,
                },
                timeout=10,
            )
            if resp.ok:
                content = resp.json()["choices"][0]["message"]["content"]
                normalized = _normalize_parsed_split(json.loads(content), "openai")
                if normalized:
                    return jsonify(normalized), 200
        except (requests.RequestException, KeyError, ValueError, TypeError):
            pass

    if GEMINI_API_KEY:
        try:
            resp = requests.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.0-flash:generateContent?key={GEMINI_API_KEY}",
                json={
                    "contents": [{"parts": [{"text": f"{system_instruction}\n\nPrompt: {prompt}"}]}],
                    "generationConfig": {"responseMimeType": "application/json", "temperature": 0.1},
                },
                timeout=10,
            )
            if resp.ok:
                raw_text = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
                normalized = _normalize_parsed_split(json.loads(raw_text), "gemini")
                if normalized:
                    return jsonify(normalized), 200
        except (requests.RequestException, KeyError, ValueError, TypeError):
            pass

    return jsonify(_deterministic_parse_split(prompt)), 200


@app.post("/api/agents/plan-settlement")
def agent_plan_settlement():
    """Agent 2 — Settlement Guard: evaluates draft or active booking state."""
    user, err = _require_auth()
    if err:
        return err
    data = request.get_json(silent=True) or {}
    booking_id = str(data.get("bookingid", "")).strip()

    if booking_id:
        with _store_lock:
            booking = BOOKINGS.get(booking_id)
            if not booking or booking.get("deleted", False):
                return jsonify({"error": "Booking not found"}), 404
            if not _booking_accessible(booking, user["id"]):
                return jsonify({"error": "Forbidden: booking belongs to another user"}), 403
            serialized = _serialize_booking(booking)

        reissue_candidates = [
            {"shareid": s["shareid"], "name": s["name"], "status": s["status"]}
            for s in serialized["shares"]
            if s["status"] in {"failed", "expired"}
        ]
        delete_eligible = serialized["paidcount"] == 0
        recommendations: list[str] = []
        if serialized["locked"]:
            recommendations.append("Booking is locked and fully settled. No further action needed.")
        else:
            for cand in reissue_candidates:
                recommendations.append(
                    f"Re-issue {cand['status']} share for {cand['name']} via POST /api/shares/{cand['shareid']}/reissue."
                )
            pending_count = sum(1 for s in serialized["shares"] if s["status"] == "pending")
            if pending_count > 0:
                recommendations.append(
                    f"{pending_count} pending share(s) remaining; use Settlement Concierge to send reminders."
                )
            if delete_eligible:
                recommendations.append("Zero shares paid — split is eligible for safe deletion.")
            else:
                recommendations.append("At least one share is paid — deletion is locked to protect settlement.")

        return jsonify(
            {
                "bookingid": booking_id,
                "recommended_mode": serialized["mode"],
                "delete_eligible": delete_eligible,
                "reissue_candidates": reissue_candidates,
                "recommendations": recommendations,
                "source": "deterministic",
            }
        ), 200

    # Evaluate draft configurator state
    members = data.get("members") or []
    member_count = len(members) if isinstance(members, list) else 0
    currency = str(data.get("currency", "usd")).strip().lower()
    mode = str(data.get("mode", "checkout")).strip().lower()
    recommended_mode = "link" if member_count >= 4 else "checkout"
    mode_reason = (
        "Payment Links work well for 4+ participants forwarding links in group chat."
        if recommended_mode == "link"
        else "Checkout Sessions provide a focused one-time hosted payment flow per participant."
    )
    recommendations = [
        f"Recommended surface: {'Payment Link' if recommended_mode == 'link' else 'Checkout Session'} ({mode_reason})",
        f"Currency {currency.upper()} will be passed directly to Stripe Sandbox with no INR conversion.",
        "Booking remains OPEN until all shares clear via signed Stripe webhooks; deletable while paidcount == 0.",
    ]
    if mode in {"checkout", "link"} and mode != recommended_mode:
        recommendations.append(f"Currently selected '{mode}' is also supported.")

    return jsonify(
        {
            "bookingid": None,
            "recommended_mode": recommended_mode,
            "delete_eligible": True,
            "reissue_candidates": [],
            "recommendations": recommendations,
            "source": "deterministic",
        }
    ), 200


@app.post("/api/agents/nudge/<bookingid>")
def agent_nudge_booking(bookingid: str):
    user, err = _require_auth()
    if err:
        return err
    with _store_lock:
        booking = BOOKINGS.get(bookingid)
        if not booking or booking.get("deleted", False):
            return jsonify({"error": "Booking not found"}), 404
        if not _booking_accessible(booking, user["id"]):
            return jsonify({"error": "Forbidden: booking belongs to another user"}), 403
        serialized = _serialize_booking(booking)

    if serialized["locked"]:
        return jsonify(
            {
                "bookingid": bookingid,
                "status": "settled",
                "summary": f"All {serialized['totalshares']} shares for '{serialized['title']}' are paid and locked.",
                "recommendations": [],
                "nudges": [],
            }
        ), 200

    recommendations: list[str] = []
    nudges: list[dict] = []
    pending_count = 0

    for share in serialized["shares"]:
        if share["status"] == "paid":
            continue
        if share["status"] in {"failed", "expired"}:
            recommendations.append(f"Re-issue {share['status']} link for {share['name']}")
            message = (
                f"Hi {share['name']}, your previous payment link for '{serialized['title']}' "
                f"({share['amountformatted']}) {share['status']}. Please complete your share using "
                f"the updated Stripe link: {share['paymenturl']}"
            )
        else:
            pending_count += 1
            message = (
                f"Hi {share['name']}, friendly reminder to complete your {share['amountformatted']} "
                f"share for '{serialized['title']}' so we can lock the group booking: {share['paymenturl']}"
            )
        nudges.append(
            {
                "shareid": share["shareid"],
                "name": share["name"],
                "email": share.get("email", ""),
                "has_email": bool(str(share.get("email", "")).strip()),
                "status": share["status"],
                "amountformatted": share["amountformatted"],
                "paymenturl": share["paymenturl"],
                "message": message,
            }
        )

    if pending_count > 0:
        recommendations.append(f"Send reminders to {pending_count} pending participant(s) to lock the booking.")

    return jsonify(
        {
            "bookingid": bookingid,
            "status": serialized["status"],
            "summary": f"{len(nudges)} unpaid share(s) remaining for '{serialized['title']}'.",
            "recommendations": recommendations,
            "nudges": nudges,
        }
    ), 200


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
    event_type = event_dict.get("type") or ""
    data_object = (event_dict.get("data") or {}).get("object") or {}
    metadata = data_object.get("metadata") or {}
    parsed_bid, parsed_sid, parsed_attempt = _parse_client_reference_id(
        data_object.get("client_reference_id")
    )
    booking_id = metadata.get("booking_id") or metadata.get("bookingid") or parsed_bid
    share_id = metadata.get("share_id") or metadata.get("shareid") or parsed_sid
    attempt_ref = metadata.get("attempt_ref")

    pi_id: str | None = None
    if event_type.startswith("payment_intent."):
        raw_pi = data_object.get("id")
        pi_id = raw_pi if isinstance(raw_pi, str) else None
    else:
        raw_pi = data_object.get("payment_intent")
        pi_id = raw_pi.get("id") if isinstance(raw_pi, dict) else (raw_pi if isinstance(raw_pi, str) else None)

    event_attempt: int | None = None
    if metadata.get("attempt") is not None:
        try:
            event_attempt = int(metadata["attempt"])
        except (ValueError, TypeError):
            event_attempt = None
    if event_attempt is None and isinstance(attempt_ref, str):
        ref_match = re.search(r":attempt:(\d+)$", attempt_ref)
        if ref_match:
            event_attempt = int(ref_match.group(1))
    if event_attempt is None:
        event_attempt = parsed_attempt

    new_status: str | None = None
    if event_type == "checkout.session.completed":
        if data_object.get("payment_status") == "paid":
            new_status = "paid"
    elif event_type in {"checkout.session.async_payment_succeeded", "payment_intent.succeeded"}:
        new_status = "paid"
    elif event_type == "payment_intent.amount_capturable_updated":
        new_status = "authorized"
    elif event_type in {"payment_intent.payment_failed", "checkout.session.async_payment_failed"}:
        new_status = "failed"
    elif event_type == "checkout.session.expired":
        new_status = "expired"
    elif event_type == "charge.refunded":
        new_status = "refunded"
    elif event_type == "payment_intent.canceled":
        new_status = "canceled"

    with _store_lock:
        if event_id in PROCESSED_EVENT_IDS:
            return jsonify({"received": True, "duplicate": True}), 200
        if booking_id and share_id:
            booking = BOOKINGS.get(booking_id)
            if booking and share_id not in booking.get("superseded_share_ids", []):
                effective_status = new_status
                if (
                    effective_status is None
                    and event_type == "checkout.session.completed"
                    and booking.get("capture_method") == "manual"
                    and pi_id
                ):
                    effective_status = "authorized"

                if effective_status:
                    for share in booking["shares"]:
                        if share["shareid"] == share_id:
                            current_attempt = share.get("attempts", 1)
                            current_refid = _attempt_refid(share_id, current_attempt)
                            event_refid = (
                                attempt_ref
                                if isinstance(attempt_ref, str) and attempt_ref
                                else (_attempt_refid(share_id, event_attempt) if event_attempt is not None else None)
                            )
                            if event_refid != current_refid:
                                break
                            if pi_id:
                                share["payment_intent_id"] = pi_id
                            if effective_status == "refunded":
                                share["status"] = "refunded"
                            elif effective_status == "paid":
                                was_paid = share["status"] == "paid"
                                share["status"] = "paid"
                                booking["deleted"] = False
                                if not was_paid:
                                    _notify_paid_share(booking, share)
                            elif share["status"] != "paid":
                                share["status"] = effective_status

                            records = share.setdefault("attempt_records", [])
                            record = next((item for item in records if item.get("refid") == event_refid), None)
                            if record:
                                record["status"] = share["status"]
                            _append_activity(
                                booking,
                                f"Stripe confirmed {share['status']} for {share['name']} ({share_id}).",
                                share["status"],
                                event_id=event_id,
                            )
                            break
        PROCESSED_EVENT_IDS.add(event_id)
        _save_state()

    return jsonify({"received": True}), 200


@app.get("/api/templates")
def list_group_templates():
    user, err = _require_auth()
    if err:
        return err
    with _get_db_conn() as conn:
        rows = conn.execute(
            "SELECT id, name, default_currency, members_json, created_at, updated_at FROM group_templates WHERE user_id = ? ORDER BY updated_at DESC",
            (user["id"],),
        ).fetchall()
    templates = []
    for r in rows:
        try:
            members = json.loads(r["members_json"] or "[]")
        except json.JSONDecodeError:
            members = []
        templates.append(
            {
                "id": r["id"],
                "name": r["name"],
                "default_currency": r["default_currency"],
                "members": members,
                "created_at": r["created_at"],
                "updated_at": r["updated_at"],
            }
        )
    return jsonify({"templates": templates}), 200


@app.post("/api/templates")
def create_group_template():
    user, err = _require_auth()
    if err:
        return err
    data = request.get_json(silent=True) or {}
    name = str(data.get("name", "")).strip()
    if not name or len(name) > 80:
        return jsonify({"error": "Template name is required (max 80 chars)"}), 400
    currency = str(data.get("default_currency", "usd")).strip().lower()
    if currency not in SUPPORTED_CURRENCIES:
        return jsonify({"error": "default_currency must be one of USD, EUR, GBP, SGD, CAD, or AUD"}), 400
    raw_members = data.get("members")
    if not isinstance(raw_members, list) or not raw_members:
        return jsonify({"error": "members must be a non-empty list"}), 400

    cleaned_members = []
    for item in raw_members:
        if not isinstance(item, dict):
            continue
        m_name = str(item.get("name", "")).strip()
        m_email = str(item.get("email", "")).strip().lower()
        m_cc = str(item.get("country_code", "+1")).strip()
        m_phone = str(item.get("phone_number", item.get("phone", ""))).strip()
        if not m_name:
            continue
        if not m_email or not _valid_email(m_email):
            return jsonify({"error": f"Valid email required for '{m_name}'"}), 400
        try:
            cc, digits, e164 = _normalize_phone(m_cc, m_phone)
        except ValueError as exc:
            return jsonify({"error": f"{exc} (for '{m_name}')"}), 400
        try:
            weight = float(item.get("weight", 1) or 1)
            if weight <= 0:
                weight = 1.0
        except (ValueError, TypeError):
            weight = 1.0
        cleaned_members.append(
            {
                "name": m_name,
                "email": m_email,
                "country_code": cc,
                "phone_number": digits,
                "phone_e164": e164,
                "weight": weight,
            }
        )
    if not cleaned_members:
        return jsonify({"error": "At least one valid participant is required"}), 400

    now_iso = datetime.now(timezone.utc).isoformat()
    with _get_db_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO group_templates (user_id, name, default_currency, members_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (user["id"], name, currency, json.dumps(cleaned_members), now_iso, now_iso),
        )
        tid = cur.lastrowid
    return jsonify(
        {
            "id": tid,
            "name": name,
            "default_currency": currency,
            "members": cleaned_members,
            "created_at": now_iso,
            "updated_at": now_iso,
        }
    ), 201


@app.delete("/api/templates/<int:template_id>")
def delete_group_template(template_id: int):
    user, err = _require_auth()
    if err:
        return err
    with _get_db_conn() as conn:
        cur = conn.execute(
            "DELETE FROM group_templates WHERE id = ? AND user_id = ?",
            (template_id, user["id"]),
        )
    if cur.rowcount == 0:
        return jsonify({"error": "Template not found"}), 404
    return jsonify({"deleted": True, "id": template_id}), 200


@app.get("/api/bookings/<bookingid>/export")
def export_booking_csv(bookingid: str):
    user, err = _require_auth()
    if err:
        return err
    with _store_lock:
        booking = BOOKINGS.get(bookingid)
        if not booking or booking.get("deleted", False):
            return jsonify({"error": "Booking not found"}), 404
        if user.get("role") != "admin" and booking.get("userid") != user["id"]:
            return jsonify({"error": "Forbidden"}), 403
        serialized = _serialize_booking(booking)

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "booking_id",
            "title",
            "currency",
            "booking_status",
            "due_at",
            "share_id",
            "participant_name",
            "email",
            "phone_e164",
            "amount_minor",
            "amount_formatted",
            "share_status",
            "attempts",
            "created_at",
        ]
    )
    for share in serialized["shares"]:
        writer.writerow(
            [
                _csv_safe_cell(serialized["bookingid"]),
                _csv_safe_cell(serialized["title"]),
                _csv_safe_cell(serialized["currency"].upper()),
                _csv_safe_cell(serialized["status"]),
                _csv_safe_cell(serialized.get("due_at", "")),
                _csv_safe_cell(share["shareid"]),
                _csv_safe_cell(share["name"]),
                _csv_safe_cell(share.get("email", "")),
                _csv_safe_cell(share.get("phone_e164", "")),
                share["amountcents"],
                _csv_safe_cell(share["amountformatted"]),
                _csv_safe_cell(share["status"]),
                share.get("attempts", 1),
                _csv_safe_cell(serialized["createdat"]),
            ]
        )
    csv_body = buf.getvalue()
    safe_filename = re.sub(r"[^a-zA-Z0-9_-]", "_", bookingid)
    return Response(
        csv_body,
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="transitsplit-{safe_filename}.csv"'},
    )


@app.get("/api/bookings/<bookingid>/receipt")
def booking_printable_receipt(bookingid: str):
    user, err = _require_auth()
    if err:
        return err
    with _store_lock:
        booking = BOOKINGS.get(bookingid)
        if not booking or booking.get("deleted", False):
            return jsonify({"error": "Booking not found"}), 404
        if user.get("role") != "admin" and booking.get("userid") != user["id"]:
            return jsonify({"error": "Forbidden"}), 403
        b = _serialize_booking(booking)

    rows_html = []
    for s in b["shares"]:
        rows_html.append(
            f"<tr>"
            f"<td>{html.escape(str(s['name']))}</td>"
            f"<td>{html.escape(str(s.get('email', '')))}</td>"
            f"<td>{html.escape(str(s.get('phone_e164', '')))}</td>"
            f"<td style='font-family:monospace;'>{html.escape(str(s['shareid']))}</td>"
            f"<td style='text-align:right;font-family:monospace;'>{html.escape(str(s['amountformatted']))}</td>"
            f"<td style='text-transform:uppercase;font-weight:700;'>{html.escape(str(s['status']))}</td>"
            f"</tr>"
        )
    due_line = f"<p><strong>Target Settlement Date:</strong> {html.escape(b['due_at'])}</p>" if b.get("due_at") else ""
    doc = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8" />
<title>TransitSplit Settlement Receipt — {html.escape(b['bookingid'])}</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; color: #111; max-width: 820px; margin: 32px auto; padding: 0 20px; }}
  .head {{ display: flex; justify-content: space-between; align-items: flex-start; border-bottom: 2px solid #111; padding-bottom: 14px; margin-bottom: 20px; }}
  table {{ width: 100%; border-collapse: collapse; margin-top: 16px; }}
  th, td {{ border-bottom: 1px solid #ddd; padding: 10px 8px; text-align: left; font-size: 13px; }}
  th {{ text-transform: uppercase; font-size: 11px; letter-spacing: .06em; color: #555; }}
  .pill {{ display: inline-block; padding: 4px 10px; border: 1px solid #111; font-size: 12px; font-weight: 700; text-transform: uppercase; }}
  @media print {{ .no-print {{ display: none; }} }}
</style></head><body>
<div class="head">
  <div><div style="font-size:11px;letter-spacing:.1em;text-transform:uppercase;color:#555;">TransitSplit Settlement Audit Pack</div>
  <h1 style="margin:6px 0 4px;">{html.escape(b['title'])}</h1>
  <div style="font-family:monospace;font-size:12px;">Booking ID: {html.escape(b['bookingid'])} · Created: {html.escape(b['createdat'][:19])} UTC</div></div>
  <div><span class="pill">{'LOCKED — SETTLED' if b['locked'] else 'OPEN — AWAITING SHARES'}</span><br/><button class="no-print" onclick="window.print()" style="margin-top:10px;padding:6px 12px;cursor:pointer;">Print / Save PDF</button></div>
</div>
<p><strong>Total:</strong> {html.escape(b['totalamount'])} ({b['totalcents']} minor units · {html.escape(b['currency'].upper())}) &nbsp;|&nbsp; <strong>Settled:</strong> {b['paidcount']} / {b['totalshares']} shares</p>
{due_line}
<table><thead><tr><th>Participant</th><th>Email</th><th>Phone</th><th>Share ID</th><th style="text-align:right;">Amount</th><th>Status</th></tr></thead>
<tbody>{''.join(rows_html)}</tbody></table>
</body></html>"""
    return Response(doc, mimetype="text/html; charset=utf-8")


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=False)
