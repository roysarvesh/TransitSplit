import hashlib
import hmac
import json
import os
import sys
import tempfile
import time
import unittest
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as ts_app


def _m(name: str, weight: float = 1, cc: str = "+1", phone: str = "5550101234") -> dict:
    return {
        "name": name,
        "email": f"{name.lower()}@example.com",
        "country_code": cc,
        "phone_number": phone,
        "weight": weight,
    }


def _signed_webhook(secret: str, evt_id: str, evt_type: str, obj: dict) -> tuple[bytes, dict]:
    payload = json.dumps({"id": evt_id, "type": evt_type, "data": {"object": obj}}).encode("utf-8")
    ts = int(time.time())
    sig = hmac.new(secret.encode("utf-8"), f"{ts}.".encode("utf-8") + payload, hashlib.sha256).hexdigest()
    return payload, {"Stripe-Signature": f"t={ts},v1={sig}", "Content-Type": "application/json"}


class TransitSplitTests(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        ts_app.STATE_FILE = os.path.join(self.tmp_dir.name, "state.json")
        ts_app.DB_FILE = os.path.join(self.tmp_dir.name, "transitsplit.db")
        ts_app._init_db()
        ts_app.BOOKINGS.clear()
        ts_app.PROCESSED_EVENT_IDS.clear()
        ts_app.ADMIN_AUDIT_LOGS.clear()
        self.client = ts_app.app.test_client()

    def tearDown(self):
        self.tmp_dir.cleanup()

    def _register_and_login(self, name="Demo User", email="demo@example.com", password="password123"):
        resp = self.client.post("/api/auth/register", json={
            "name": name,
            "email": email,
            "phone": "+15550100",
            "password": password,
        })
        self.assertIn(resp.status_code, (201, 409))
        if resp.status_code == 409:
            login_resp = self.client.post("/api/auth/login", json={"email": email, "password": password})
            self.assertEqual(login_resp.status_code, 200)
            return login_resp.get_json()["user"]
        return resp.get_json()["user"]

    def test_exact_integer_and_weighted_splits(self):
        self.assertEqual(ts_app.split_integer_cents(10000, 3), [3334, 3333, 3333])
        self.assertEqual(sum(ts_app.split_integer_cents(10000, 3)), 10000)
        weighted = ts_app.split_weighted_cents(30000, [Decimal("2"), Decimal("1"), Decimal("1")])
        self.assertEqual(weighted, [15000, 7500, 7500])

    def test_minimum_share_guardrail(self):
        self._register_and_login()
        resp = self.client.post("/api/splits", json={
            "title": "Too Small",
            "totalamount": "0.60",
            "currency": "usd",
            "mode": "checkout",
            "members": [_m("Alice"), _m("Bob")],
        })
        self.assertEqual(resp.status_code, 400)
        self.assertIn("minimum", resp.get_json()["error"].lower())

    def test_customer_creation_idempotency_reissue_stale_guard_and_lock(self):
        self._register_and_login()
        mock_stripe = MagicMock()
        mock_stripe.v1.customers.create.return_value = SimpleNamespace(id="cus_test")
        mock_stripe.v1.customers.create.return_value = SimpleNamespace(id="cus_alice_1")
        mock_stripe.v1.checkout.sessions.create.side_effect = [
            SimpleNamespace(id="cs_1", url="https://checkout.stripe.com/pay/cs_1"),
            SimpleNamespace(id="cs_2", url="https://checkout.stripe.com/pay/cs_2"),
            SimpleNamespace(id="cs_1_retry", url="https://checkout.stripe.com/pay/cs_1_retry"),
        ]

        with patch.object(ts_app, "_get_stripe_client", return_value=mock_stripe):
            create_resp = self.client.post("/api/splits", json={
                "title": "Tokyo Pass",
                "totalamount": "100.00",
                "currency": "usd",
                "mode": "checkout",
                "members": [
                    _m("Alice"),
                    _m("Bob"),
                ],
            })
            self.assertEqual(create_resp.status_code, 201)
            booking = create_resp.get_json()
            bid = booking["bookingid"]
            s1, s2 = booking["shares"][0]["shareid"], booking["shares"][1]["shareid"]

            # Stripe Customer created for Alice and Bob and attached to Checkout Session
            self.assertEqual(mock_stripe.v1.customers.create.call_count, 2)
            first_call_kwargs = mock_stripe.v1.checkout.sessions.create.call_args_list[0].kwargs
            self.assertEqual(first_call_kwargs["params"]["customer"], "cus_alice_1")
            checkout_params = first_call_kwargs["params"]
            self.assertEqual(checkout_params["line_items"][0]["price_data"]["currency"], "usd")
            self.assertEqual(checkout_params["adaptive_pricing"], {"enabled": False})
            self.assertNotIn("expires_at", checkout_params)
            self.assertIn("idempotency_key", first_call_kwargs["options"])

            secret = "whsec_unit_test_secret"
            with patch.object(ts_app, "STRIPE_WEBHOOK_SECRET", secret):
                # Invalid signature rejected
                bad_resp = self.client.post("/webhooks/stripe", data=b"{}", headers={"Stripe-Signature": "t=1,v1=bad"})
                self.assertEqual(bad_resp.status_code, 400)

                # Stripe Checkout expiry does not expire the split or block re-issuing a link.
                p_exp, h_exp = _signed_webhook(secret, "evt_exp_1", "checkout.session.expired", {
                    "metadata": {"bookingid": bid, "shareid": s1, "attempt": "1"}
                })
                self.assertEqual(self.client.post("/webhooks/stripe", data=p_exp, headers=h_exp).status_code, 200)
                mid = self.client.get(f"/api/bookings/{bid}").get_json()
                self.assertEqual(mid["shares"][0]["status"], "expired")
                self.assertEqual(mid["status"], "open")
                self.assertFalse(mid["locked"])

                # Re-issue Share 1 (Attempt #2)
                reissue_resp = self.client.post(f"/api/shares/{s1}/reissue")
                self.assertEqual(reissue_resp.status_code, 200)
                reissued = reissue_resp.get_json()
                self.assertEqual(reissued["shares"][0]["status"], "pending")
                self.assertEqual(reissued["shares"][0]["attempts"], 2)

                # Stale attempt #1 failure webhook must NOT overwrite pending attempt #2
                p_stale, h_stale = _signed_webhook(secret, "evt_stale_fail", "payment_intent.payment_failed", {
                    "metadata": {"bookingid": bid, "shareid": s1, "attempt": "1"}
                })
                self.assertEqual(self.client.post("/webhooks/stripe", data=p_stale, headers=h_stale).status_code, 200)
                after_stale = self.client.get(f"/api/bookings/{bid}").get_json()
                self.assertEqual(after_stale["shares"][0]["status"], "pending")

                # Both shares paid -> locked
                for idx, (sid, att) in enumerate([(s1, "2"), (s2, "1")], start=1):
                    p_ok, h_ok = _signed_webhook(secret, f"evt_ok_{idx}", "checkout.session.completed", {
                        "payment_status": "paid",
                        "metadata": {"bookingid": bid, "shareid": sid, "attempt": att},
                    })
                    self.assertEqual(self.client.post("/webhooks/stripe", data=p_ok, headers=h_ok).status_code, 200)
                    dup = self.client.post("/webhooks/stripe", data=p_ok, headers=h_ok)
                    self.assertTrue(dup.get_json().get("duplicate"))

                final_state = self.client.get(f"/api/bookings/{bid}").get_json()
                self.assertEqual(final_state["paidcount"], 2)
                self.assertTrue(final_state["locked"])
                self.assertEqual(final_state["status"], "settled")
                self.assertEqual(self.client.delete(f"/api/bookings/{bid}").status_code, 409)

            # Verify state persisted to disk and survives reload
            ts_app.BOOKINGS.clear()
            ts_app.PROCESSED_EVENT_IDS.clear()
            ts_app._load_state()
            reloaded = self.client.get(f"/api/bookings/{bid}").get_json()
            self.assertTrue(reloaded["locked"])

    def test_multiple_splits_currency_allowlist_and_safe_delete(self):
        self._register_and_login()
        mock_stripe = MagicMock()
        mock_stripe.v1.customers.create.return_value = SimpleNamespace(id="cus_test")
        mock_stripe.v1.checkout.sessions.create.side_effect = [
            SimpleNamespace(id="cs_unpaid", url="https://checkout.stripe.com/pay/cs_unpaid"),
            SimpleNamespace(id="cs_paid", url="https://checkout.stripe.com/pay/cs_paid"),
        ]
        with patch.object(ts_app, "_get_stripe_client", return_value=mock_stripe):
            for currency in ("INR", "JPY"):
                rejected = self.client.post("/api/splits", json={
                    "title": "Unsupported currency",
                    "totalamount": "100.00",
                    "currency": currency,
                    "members": [_m("Alex")],
                })
                self.assertEqual(rejected.status_code, 400)

            first = self.client.post("/api/splits", json={
                "title": "Unpaid split",
                "totalamount": "100.00",
                "currency": "USD",
                "members": [_m("Alex")],
            })
            second = self.client.post("/api/splits", json={
                "title": "Paid split",
                "totalamount": "100.00",
                "currency": "eur",
                "members": [_m("Sam")],
            })
            self.assertEqual(first.status_code, 201)
            self.assertEqual(second.status_code, 201)
            first_id = first.get_json()["bookingid"]
            second_booking = second.get_json()
            second_id = second_booking["bookingid"]

            saved = self.client.get("/api/bookings").get_json()["bookings"]
            self.assertEqual({booking["bookingid"] for booking in saved}, {first_id, second_id})
            first_checkout = mock_stripe.v1.checkout.sessions.create.call_args_list[0].kwargs["params"]
            self.assertEqual(first_checkout["line_items"][0]["price_data"]["currency"], "usd")

            self.assertEqual(self.client.delete(f"/api/bookings/{first_id}").status_code, 200)
            self.assertEqual(self.client.get(f"/api/bookings/{first_id}").status_code, 404)
            saved = self.client.get("/api/bookings").get_json()["bookings"]
            self.assertEqual([booking["bookingid"] for booking in saved], [second_id])

            secret = "whsec_delete_guard_test"
            with patch.object(ts_app, "STRIPE_WEBHOOK_SECRET", secret):
                share_id = second_booking["shares"][0]["shareid"]
                paid_payload, paid_headers = _signed_webhook(secret, "evt_paid_before_delete", "checkout.session.completed", {
                    "payment_status": "paid",
                    "metadata": {"bookingid": second_id, "shareid": share_id, "attempt": "1"},
                })
                self.assertEqual(self.client.post("/webhooks/stripe", data=paid_payload, headers=paid_headers).status_code, 200)
            self.assertEqual(self.client.delete(f"/api/bookings/{second_id}").status_code, 409)

    def test_payment_link_uses_selected_lowercase_currency(self):
        mock_stripe = MagicMock()
        mock_stripe.v1.customers.create.return_value = SimpleNamespace(id="cus_test")
        mock_stripe.v1.prices.create.return_value = SimpleNamespace(id="price_sgd")
        mock_stripe.v1.payment_links.create.return_value = SimpleNamespace(
            id="plink_sgd",
            url="https://buy.stripe.com/test_sgd",
        )
        ts_app._create_stripe_share_payment(
            client=mock_stripe,
            mode="link",
            title="Singapore rail",
            currency="SGD",
            share_cents=5000,
            member_name="Alex",
            booking_id="bk_test",
            share_id="sh_test",
        )
        price_params = mock_stripe.v1.prices.create.call_args.kwargs["params"]
        self.assertEqual(price_params["currency"], "sgd")

    def test_legacy_unsupported_currency_cannot_create_new_payment_link(self):
        user = self._register_and_login()
        ts_app.BOOKINGS["bk_legacy"] = {
            "bookingid": "bk_legacy",
            "userid": user["id"],
            "title": "Legacy rail split",
            "totalamount": "200 JPY",
            "totalcents": 200,
            "currency": "jpy",
            "mode": "checkout",
            "createdat": "2026-01-01T00:00:00+00:00",
            "shares": [{
                "shareid": "sh_legacy",
                "name": "Alex",
                "amountcents": 200,
                "amountformatted": "200 JPY",
                "status": "pending",
                "attempts": 1,
                "paymenturl": "https://checkout.stripe.com/pay/legacy",
                "stripeobjectid": "cs_legacy",
            }],
        }
        with patch.object(ts_app, "_get_stripe_client") as get_client:
            response = self.client.post(
                "/api/bookings/bk_legacy/shares/sh_legacy/reissue"
            )
        self.assertEqual(response.status_code, 409)
        get_client.assert_not_called()

    def test_health_and_no_frontend_secrets(self):
        h = self.client.get("/api/health")
        self.assertEqual(h.status_code, 200)
        self.assertTrue(h.get_json()["ok"])
        html_bytes = self.client.get("/").data
        self.assertNotIn(b"sk_test_", html_bytes)
        self.assertNotIn(b"rk_test_", html_bytes)
        self.assertNotIn(b"whsec_", html_bytes)
        self.assertNotIn(b"SANDBOX MODE", html_bytes)
        self.assertNotIn(b"Stripe &amp; Webhooks Ready", html_bytes)
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for rel in ["templates/index.html", "static/styles.css", "static/app.js"]:
            with open(os.path.join(root, rel), encoding="utf-8") as fh:
                txt = fh.read()
            self.assertNotIn("sk_test_", txt)
            self.assertNotIn("rk_test_", txt)
            self.assertNotIn("whsec_", txt)
            if rel == "templates/index.html":
                self.assertNotIn("sandbox", txt.lower())

    def test_bad_numeric_values_and_delete_guard(self):
        self._register_and_login()
        for amount in ("NaN", "Infinity", "0.001"):
            response = self.client.post("/api/splits", json={
                "title": "Invalid amount", "totalamount": amount,
                "currency": "usd", "members": ["Alex"],
            })
            self.assertEqual(response.status_code, 400)

        self.assertEqual(ts_app._to_minor_units("100", "usd"), 10000)
        with self.assertRaises(ValueError):
            ts_app._to_minor_units("1.5", "jpy")

    def test_api_does_not_return_internal_stripe_ids_or_customer_ids(self):
        self._register_and_login()
        mock_stripe = MagicMock()
        mock_stripe.v1.customers.create.return_value = SimpleNamespace(id="cus_test")
        mock_stripe.v1.customers.create.return_value = SimpleNamespace(id="cus_private")
        mock_stripe.v1.checkout.sessions.create.return_value = SimpleNamespace(
            id="cs_private", url="https://checkout.stripe.com/pay/session"
        )
        with patch.object(ts_app, "_get_stripe_client", return_value=mock_stripe):
            response = self.client.post("/api/splits", json={
                "title": "Public-safe response", "totalamount": "50.00",
                "currency": "usd", "members": [_m("Alex")],
            })
        self.assertEqual(response.status_code, 201)
        payload = json.dumps(response.get_json())
        self.assertNotIn("cus_private", payload)
        self.assertNotIn("cs_private", payload)

    def test_auth_register_login_me_logout_and_scoping(self):
        r_reg = self.client.post("/api/auth/register", json={
            "name": "Alice",
            "email": "alice@example.com",
            "phone": "+15550101",
            "password": "secret123",
        })
        self.assertEqual(r_reg.status_code, 201)
        self.assertEqual(r_reg.get_json()["user"]["email"], "alice@example.com")

        r_me = self.client.get("/api/auth/me")
        self.assertEqual(r_me.get_json()["user"]["name"], "Alice")

        mock_stripe = MagicMock()
        mock_stripe.v1.customers.create.return_value = SimpleNamespace(id="cus_test")
        mock_stripe.v1.checkout.sessions.create.return_value = SimpleNamespace(
            id="cs_scoped", url="https://checkout.stripe.com/pay/cs_scoped"
        )
        with patch.object(ts_app, "_get_stripe_client", return_value=mock_stripe):
            r_split = self.client.post("/api/splits", json={
                "title": "Alice Private Split",
                "totalamount": "40.00",
                "currency": "usd",
                "members": [_m("Alice")],
            })
        self.assertEqual(r_split.status_code, 201)
        bid = r_split.get_json()["bookingid"]

        # Logout -> guest gets 401 on protected routes
        self.assertEqual(self.client.post("/api/auth/logout").status_code, 200)
        self.assertIsNone(self.client.get("/api/auth/me").get_json()["user"])
        self.assertEqual(self.client.get(f"/api/bookings/{bid}").status_code, 401)
        self.assertEqual(self.client.get("/api/bookings").status_code, 401)
        self.assertEqual(self.client.post("/api/splits", json={}).status_code, 401)
        self.assertEqual(self.client.post("/api/agents/parse-split", json={"prompt": "x"}).status_code, 401)
        self.assertEqual(self.client.post("/api/agents/plan-settlement", json={}).status_code, 401)

        # Different user gets 403 on Alice's booking
        self._register_and_login(name="Bob", email="bob@example.com", password="secret123")
        self.assertEqual(self.client.get(f"/api/bookings/{bid}").status_code, 403)
        self.assertEqual(self.client.post("/api/auth/logout").status_code, 200)

        # Login as Alice restores access
        r_login = self.client.post("/api/auth/login", json={
            "email": "alice@example.com",
            "password": "secret123",
        })
        self.assertEqual(r_login.status_code, 200)
        self.assertEqual(self.client.get(f"/api/bookings/{bid}").status_code, 200)

    def test_agents_parse_split_and_nudge(self):
        self._register_and_login()
        with patch.object(ts_app, "OPENAI_API_KEY", ""), patch.object(ts_app, "GEMINI_API_KEY", ""):
            r_parse = self.client.post("/api/agents/parse-split", json={
                "prompt": "Split 240 USD family plan between Alice, Bob, and Charlie; Alice pays 50%"
            })
        self.assertEqual(r_parse.status_code, 200)
        parsed = r_parse.get_json()
        self.assertEqual(parsed["currency"], "usd")
        self.assertEqual(parsed["amount"], "240")
        self.assertEqual(len(parsed["participants"]), 3)
        self.assertEqual(parsed["participants"][0]["weight"], 50.0)

        # Agent 2: draft settlement guard
        r_guard_draft = self.client.post("/api/agents/plan-settlement", json={
            "title": parsed["title"],
            "totalamount": parsed["amount"],
            "currency": parsed["currency"],
            "mode": "checkout",
            "members": parsed["participants"],
        })
        self.assertEqual(r_guard_draft.status_code, 200)
        self.assertEqual(r_guard_draft.get_json()["recommended_mode"], "checkout")

        mock_stripe = MagicMock()
        mock_stripe.v1.customers.create.return_value = SimpleNamespace(id="cus_test")
        mock_stripe.v1.checkout.sessions.create.side_effect = [
            SimpleNamespace(id="cs_n1", url="https://checkout.stripe.com/pay/n1"),
            SimpleNamespace(id="cs_n2", url="https://checkout.stripe.com/pay/n2"),
        ]
        with patch.object(ts_app, "_get_stripe_client", return_value=mock_stripe):
            r_split = self.client.post("/api/splits", json={
                "title": "Nudge Trip",
                "totalamount": "100.00",
                "currency": "usd",
                "members": [_m("Alice"), _m("Bob")],
            })
        bid = r_split.get_json()["bookingid"]
        s2 = r_split.get_json()["shares"][1]["shareid"]

        secret = "whsec_nudge_test"
        with patch.object(ts_app, "STRIPE_WEBHOOK_SECRET", secret):
            p_fail, h_fail = _signed_webhook(secret, "evt_n_fail", "payment_intent.payment_failed", {
                "metadata": {"bookingid": bid, "shareid": s2, "attempt": "1"}
            })
            self.client.post("/webhooks/stripe", data=p_fail, headers=h_fail)

        # Agent 2 on active booking detects failed share & delete eligibility
        r_guard_active = self.client.post("/api/agents/plan-settlement", json={"bookingid": bid})
        self.assertEqual(r_guard_active.status_code, 200)
        guard_data = r_guard_active.get_json()
        self.assertTrue(guard_data["delete_eligible"])
        self.assertEqual(len(guard_data["reissue_candidates"]), 1)

        r_nudge = self.client.post(f"/api/agents/nudge/{bid}")
        self.assertEqual(r_nudge.status_code, 200)
        nudge_data = r_nudge.get_json()
        self.assertEqual(len(nudge_data["nudges"]), 2)
        self.assertTrue(any("Re-issue failed link for Bob" in rec for rec in nudge_data["recommendations"]))

    def test_edit_split_supersedes_old_links_and_refund_unlocks(self):
        self._register_and_login()
        mock_stripe = MagicMock()
        mock_stripe.v1.customers.create.return_value = SimpleNamespace(id="cus_test")
        mock_stripe.v1.checkout.sessions.create.side_effect = [
            SimpleNamespace(id="cs_e1", url="https://checkout.stripe.com/pay/e1"),
            SimpleNamespace(id="cs_e2", url="https://checkout.stripe.com/pay/e2"),
            SimpleNamespace(id="cs_e3", url="https://checkout.stripe.com/pay/e3"),
            SimpleNamespace(id="cs_e4", url="https://checkout.stripe.com/pay/e4"),
        ]
        with patch.object(ts_app, "_get_stripe_client", return_value=mock_stripe):
            r_create = self.client.post("/api/splits", json={
                "title": "Original Trip",
                "totalamount": "100.00",
                "currency": "usd",
                "members": [_m("Alice"), _m("Bob")],
            })
            self.assertEqual(r_create.status_code, 201)
            orig = r_create.get_json()
            bid = orig["bookingid"]
            old_s1 = orig["shares"][0]["shareid"]

            # Edit while paidcount == 0
            r_edit = self.client.patch(f"/api/bookings/{bid}", json={
                "title": "Edited Trip",
                "totalamount": "120.00",
                "currency": "eur",
                "mode": "checkout",
                "members": [_m("Alice"), _m("Charlie")],
            })
            self.assertEqual(r_edit.status_code, 200)
            edited = r_edit.get_json()
            self.assertEqual(edited["title"], "Edited Trip")
            self.assertEqual(edited["totalcents"], 12000)
            new_s1, new_s2 = edited["shares"][0]["shareid"], edited["shares"][1]["shareid"]

        secret = "whsec_edit_test"
        with patch.object(ts_app, "STRIPE_WEBHOOK_SECRET", secret):
            # Late webhook for superseded old_s1 is ignored
            p_old, h_old = _signed_webhook(secret, "evt_old_1", "checkout.session.completed", {
                "payment_status": "paid",
                "metadata": {"bookingid": bid, "shareid": old_s1, "attempt": "1"},
            })
            self.client.post("/webhooks/stripe", data=p_old, headers=h_old)
            self.assertEqual(self.client.get(f"/api/bookings/{bid}").get_json()["paidcount"], 0)

            # Pay both new shares -> locked
            for idx, sid in enumerate([new_s1, new_s2], start=1):
                p_ok, h_ok = _signed_webhook(secret, f"evt_new_{idx}", "checkout.session.completed", {
                    "payment_status": "paid",
                    "metadata": {"bookingid": bid, "shareid": sid, "attempt": "1"},
                })
                self.client.post("/webhooks/stripe", data=p_ok, headers=h_ok)

            self.assertTrue(self.client.get(f"/api/bookings/{bid}").get_json()["locked"])

            # Edit rejected with 409 once paidcount > 0
            r_edit_locked = self.client.patch(f"/api/bookings/{bid}", json={
                "title": "Blocked", "totalamount": "50.00", "currency": "usd", "members": ["Alice"],
            })
            self.assertEqual(r_edit_locked.status_code, 409)

            # Refund webhook unlocks booking
            p_ref, h_ref = _signed_webhook(secret, "evt_ref_1", "charge.refunded", {
                "metadata": {"bookingid": bid, "shareid": new_s1, "attempt": "1"},
            })
            self.client.post("/webhooks/stripe", data=p_ref, headers=h_ref)
            after_ref = self.client.get(f"/api/bookings/{bid}").get_json()
            self.assertFalse(after_ref["locked"])
            self.assertEqual(after_ref["shares"][0]["status"], "refunded")

    def test_payment_link_deactivation_on_reissue_edit_and_delete(self):
        self._register_and_login()
        mock_stripe = MagicMock()
        mock_stripe.v1.customers.create.return_value = SimpleNamespace(id="cus_test")
        mock_stripe.v1.prices.create.side_effect = [
            SimpleNamespace(id="price_1"),
            SimpleNamespace(id="price_2"),
            SimpleNamespace(id="price_3"),
        ]
        mock_stripe.v1.payment_links.create.side_effect = [
            SimpleNamespace(id="plink_1", url="https://buy.stripe.com/test_1"),
            SimpleNamespace(id="plink_2", url="https://buy.stripe.com/test_2"),
            SimpleNamespace(id="plink_3", url="https://buy.stripe.com/test_3"),
        ]
        with patch.object(ts_app, "_get_stripe_client", return_value=mock_stripe):
            r_create = self.client.post("/api/splits", json={
                "title": "Link Deactivation",
                "totalamount": "40.00",
                "currency": "usd",
                "mode": "link",
                "members": [_m("Alice")],
            })
            self.assertEqual(r_create.status_code, 201)
            created = r_create.get_json()
            bid = created["bookingid"]
            sid = created["shares"][0]["shareid"]
            self.assertIn("client_reference_id=", created["shares"][0]["paymenturl"])
            self.assertNotIn("plink_1", json.dumps(created))

            # Re-issue deactivates plink_1
            r_reissue = self.client.post(f"/api/shares/{sid}/reissue")
            self.assertEqual(r_reissue.status_code, 200)
            mock_stripe.v1.payment_links.update.assert_any_call("plink_1", params={"active": False})

            # Edit deactivates plink_2
            r_edit = self.client.patch(f"/api/bookings/{bid}", json={
                "title": "Edited Link",
                "totalamount": "50.00",
                "currency": "usd",
                "mode": "link",
                "members": [_m("Alice")],
            })
            self.assertEqual(r_edit.status_code, 200)
            mock_stripe.v1.payment_links.update.assert_any_call("plink_2", params={"active": False})

            # Delete deactivates plink_3
            r_del = self.client.delete(f"/api/bookings/{bid}")
            self.assertEqual(r_del.status_code, 200)
            mock_stripe.v1.payment_links.update.assert_any_call("plink_3", params={"active": False})

    def test_manual_capture_holds_capture_cancel_and_customer_credit(self):
        self._register_and_login()
        mock_stripe = MagicMock()
        mock_stripe.v1.customers.create.return_value = SimpleNamespace(id="cus_test")
        mock_stripe.v1.checkout.sessions.create.side_effect = [
            SimpleNamespace(id="cs_m1", url="https://checkout.stripe.com/pay/m1"),
            SimpleNamespace(id="cs_m2", url="https://checkout.stripe.com/pay/m2"),
        ]
        mock_stripe.v1.customers.create.return_value = SimpleNamespace(id="cus_credit_1")
        mock_stripe.v1.customers.balance_transactions.create.return_value = SimpleNamespace(id="cbtxn_private_1")

        with patch.object(ts_app, "_get_stripe_client", return_value=mock_stripe):
            r_create = self.client.post("/api/splits", json={
                "title": "Manual Hold Villa",
                "totalamount": "100.00",
                "currency": "usd",
                "mode": "checkout",
                "manual_capture": True,
                "members": [_m("Alice"), _m("Bob")],
            })
            self.assertEqual(r_create.status_code, 201)
            created = r_create.get_json()
            self.assertEqual(created["capture_method"], "manual")
            bid = created["bookingid"]
            s1, s2 = created["shares"][0]["shareid"], created["shares"][1]["shareid"]

            # Verify client_reference_id & manual capture_method passed to Checkout
            session_params = mock_stripe.v1.checkout.sessions.create.call_args_list[0].kwargs["params"]
            self.assertEqual(session_params["payment_intent_data"]["capture_method"], "manual")
            self.assertEqual(session_params["client_reference_id"], f"{bid}:{s1}:attempt:1")

            secret = "whsec_manual_test"
            with patch.object(ts_app, "STRIPE_WEBHOOK_SECRET", secret):
                # Authorize both shares via amount_capturable_updated + client_reference_id fallback
                for idx, (sid, pi_id) in enumerate([(s1, "pi_hold_1"), (s2, "pi_hold_2")], start=1):
                    p_auth, h_auth = _signed_webhook(secret, f"evt_auth_{idx}", "payment_intent.amount_capturable_updated", {
                        "id": pi_id,
                        "client_reference_id": f"{bid}:{sid}:attempt:1",
                        "metadata": {},
                    })
                    self.assertEqual(self.client.post("/webhooks/stripe", data=p_auth, headers=h_auth).status_code, 200)

                mid = self.client.get(f"/api/bookings/{bid}").get_json()
                self.assertEqual(mid["authorizedcount"], 2)
                self.assertFalse(mid["locked"])

                # Capture holds -> transitions to paid & locked
                r_cap = self.client.post(f"/api/bookings/{bid}/capture")
                self.assertEqual(r_cap.status_code, 200)
                captured = r_cap.get_json()
                self.assertTrue(captured["locked"])
                self.assertEqual(captured["paidcount"], 2)
                mock_stripe.v1.payment_intents.capture.assert_any_call(
                    "pi_hold_1", options={"idempotency_key": f"{bid}:{s1}:capture:1"}
                )

            # Customer balance credit on Share 1
            r_credit = self.client.post(f"/api/bookings/{bid}/shares/{s1}/credit", json={
                "amount": "10.00",
                "reason": "Group rate discount",
            })
            self.assertEqual(r_credit.status_code, 200)
            credited_json = r_credit.get_json()
            self.assertEqual(credited_json["shares"][0]["creditedcents"], 1000)
            self.assertEqual(credited_json["shares"][0]["creditedformatted"], "10.00 USD")
            self.assertNotIn("cbtxn_private_1", json.dumps(credited_json))
            self.assertNotIn("cus_credit_1", json.dumps(credited_json))
            mock_stripe.v1.customers.balance_transactions.create.assert_called_once()
            bal_params = mock_stripe.v1.customers.balance_transactions.create.call_args.kwargs["params"]
            self.assertEqual(bal_params["amount"], -1000)

    def test_manual_cancel_holds_and_async_webhooks(self):
        self._register_and_login()
        mock_stripe = MagicMock()
        mock_stripe.v1.customers.create.return_value = SimpleNamespace(id="cus_test")
        mock_stripe.v1.checkout.sessions.create.side_effect = [
            SimpleNamespace(id="cs_c1", url="https://checkout.stripe.com/pay/c1"),
            SimpleNamespace(id="cs_c2", url="https://checkout.stripe.com/pay/c2"),
        ]
        with patch.object(ts_app, "_get_stripe_client", return_value=mock_stripe):
            r_create = self.client.post("/api/splits", json={
                "title": "Cancel Holds Test",
                "totalamount": "80.00",
                "currency": "eur",
                "mode": "checkout",
                "manual_capture": True,
                "members": [_m("Alice"), _m("Bob")],
            })
            bid = r_create.get_json()["bookingid"]
            s1, s2 = r_create.get_json()["shares"][0]["shareid"], r_create.get_json()["shares"][1]["shareid"]

            secret = "whsec_async_test"
            with patch.object(ts_app, "STRIPE_WEBHOOK_SECRET", secret):
                p_auth, h_auth = _signed_webhook(secret, "evt_ca_1", "payment_intent.amount_capturable_updated", {
                    "id": "pi_cancel_1",
                    "metadata": {"booking_id": bid, "share_id": s1, "attempt_ref": f"{s1}:attempt:1"},
                })
                self.client.post("/webhooks/stripe", data=p_auth, headers=h_auth)

                r_cancel = self.client.post(f"/api/bookings/{bid}/cancel-holds")
                self.assertEqual(r_cancel.status_code, 200)
                self.assertEqual(r_cancel.get_json()["shares"][0]["status"], "canceled")
                mock_stripe.v1.payment_intents.cancel.assert_called_once()

                # Async payment failed & succeeded on Share 2
                p_af, h_af = _signed_webhook(secret, "evt_af_1", "checkout.session.async_payment_failed", {
                    "metadata": {"booking_id": bid, "share_id": s2, "attempt_ref": f"{s2}:attempt:1"},
                })
                self.client.post("/webhooks/stripe", data=p_af, headers=h_af)
                self.assertEqual(self.client.get(f"/api/bookings/{bid}").get_json()["shares"][1]["status"], "failed")

                p_as, h_as = _signed_webhook(secret, "evt_as_1", "checkout.session.async_payment_succeeded", {
                    "metadata": {"booking_id": bid, "share_id": s2, "attempt_ref": f"{s2}:attempt:1"},
                })
                self.client.post("/webhooks/stripe", data=p_as, headers=h_as)
                self.assertEqual(self.client.get(f"/api/bookings/{bid}").get_json()["shares"][1]["status"], "paid")

    def test_parse_split_extracts_emails(self):
        self._register_and_login()
        with patch.object(ts_app, "OPENAI_API_KEY", ""), patch.object(ts_app, "GEMINI_API_KEY", ""):
            resp = self.client.post("/api/agents/parse-split", json={
                "prompt": "Split 300 EUR villa between Alice (alice@example.com), Bob <bob@example.com> and Charlie"
            })
        self.assertEqual(resp.status_code, 200)
        parsed = resp.get_json()
        self.assertEqual(parsed["amount"], "300")
        self.assertEqual(parsed["currency"], "eur")
        self.assertEqual(len(parsed["participants"]), 3)
        by_name = {p["name"]: p for p in parsed["participants"]}
        self.assertEqual(by_name["Alice"]["email"], "alice@example.com")
        self.assertEqual(by_name["Bob"]["email"], "bob@example.com")
        self.assertEqual(by_name["Charlie"]["email"], "")

    def test_remind_share_fallback_and_remind_all(self):
        # Unauthenticated remind rejected with 401
        self.assertEqual(self.client.post("/api/shares/sh_x/remind").status_code, 401)

        self._register_and_login()
        mock_stripe = MagicMock()
        mock_stripe.v1.customers.create.return_value = SimpleNamespace(id="cus_test")
        mock_stripe.v1.customers.create.return_value = SimpleNamespace(id="cus_r1")
        mock_stripe.v1.checkout.sessions.create.side_effect = [
            SimpleNamespace(id="cs_r1", url="https://checkout.stripe.com/pay/r1"),
            SimpleNamespace(id="cs_r2", url="https://checkout.stripe.com/pay/r2"),
        ]
        with patch.object(ts_app, "_get_stripe_client", return_value=mock_stripe):
            r_split = self.client.post("/api/splits", json={
                "title": "Remind Villa",
                "totalamount": "100.00",
                "currency": "usd",
                "members": [_m("Alice", cc="+44", phone="7700900123"), _m("Bob", cc="+65", phone="81234567")],
            })
        self.assertEqual(r_split.status_code, 201)
        booking = r_split.get_json()
        bid = booking["bookingid"]
        s1, s2 = booking["shares"][0]["shareid"], booking["shares"][1]["shareid"]

        with patch.object(ts_app, "SMTP_HOST", ""), patch.object(ts_app, "SMTP_PASS", "supersecret"):
            r1 = self.client.post(f"/api/shares/{s1}/remind")
            self.assertEqual(r1.status_code, 200)
            d1 = r1.get_json()
            self.assertEqual(d1["status"], "fallback")
            self.assertTrue(d1["mailto_url"].startswith("mailto:alice@example.com?subject="))
            self.assertIn("50.00", d1["mailto_url"])
            self.assertIn("checkout.stripe.com", d1["mailto_url"])
            self.assertNotIn("supersecret", json.dumps(d1))

            # s2 has invalid email/phone -> 400
            self.assertEqual(self.client.post(f"/api/shares/{s2}/remind", json={"email": "bad"}).status_code, 400)
            # Inline contact edit updates Bob's email + phone
            r_contact = self.client.patch(f"/api/shares/{s2}/contact", json={
                "email": "bob.updated@example.com",
                "country_code": "+44",
                "phone_number": "7700900999",
            })
            self.assertEqual(r_contact.status_code, 200)
            updated_s2 = r_contact.get_json()["shares"][1]
            self.assertEqual(updated_s2["email"], "bob.updated@example.com")
            self.assertEqual(updated_s2["phone_e164"], "+447700900999")

            # Mandatory contact validation on create_split
            r_missing = self.client.post("/api/splits", json={
                "title": "Missing Contact",
                "totalamount": "50.00",
                "currency": "usd",
                "members": [{"name": "NoPhone", "email": "nophone@example.com"}],
            })
            self.assertEqual(r_missing.status_code, 400)

            # remind-all sends to both
            r_all = self.client.post(f"/api/bookings/{bid}/remind-all")
            self.assertEqual(r_all.status_code, 200)
            d_all = r_all.get_json()
            self.assertEqual(len(d_all["results"]), 2)
            self.assertTrue(any("Reminder" in a["message"] for a in d_all["booking"]["activity"]))
            self.assertNotIn("supersecret", json.dumps(d_all))

        # Paid share cannot be reminded -> 409
        secret = "whsec_rem_test"
        with patch.object(ts_app, "STRIPE_WEBHOOK_SECRET", secret):
            p_ok, h_ok = _signed_webhook(secret, "evt_rem_paid", "checkout.session.completed", {
                "payment_status": "paid",
                "metadata": {"bookingid": bid, "shareid": s1, "attempt": "1"},
            })
            self.client.post("/webhooks/stripe", data=p_ok, headers=h_ok)
        self.assertEqual(self.client.post(f"/api/shares/{s1}/remind").status_code, 409)

    def test_remind_sends_via_smtp_when_configured(self):
        self._register_and_login()
        mock_stripe = MagicMock()
        mock_stripe.v1.customers.create.return_value = SimpleNamespace(id="cus_test")
        mock_stripe.v1.customers.create.return_value = SimpleNamespace(id="cus_smtp")
        mock_stripe.v1.checkout.sessions.create.return_value = SimpleNamespace(
            id="cs_smtp", url="https://checkout.stripe.com/pay/smtp"
        )
        with patch.object(ts_app, "_get_stripe_client", return_value=mock_stripe):
            r_split = self.client.post("/api/splits", json={
                "title": "SMTP Test",
                "totalamount": "50.00",
                "currency": "usd",
                "members": [_m("Alice")],
            })
        s1 = r_split.get_json()["shares"][0]["shareid"]

        with patch.object(ts_app, "SMTP_HOST", "smtp.test"), \
             patch.object(ts_app, "SMTP_PORT", 587), \
             patch.object(ts_app, "SMTP_USER", "noreply@test"), \
             patch.object(ts_app, "SMTP_PASS", "pass"), \
             patch.object(ts_app, "SMTP_FROM", "noreply@test"), \
             patch("app.smtplib.SMTP") as mock_smtp:
            smtp_inst = mock_smtp.return_value.__enter__.return_value
            resp = self.client.post(f"/api/shares/{s1}/remind")
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.get_json()["status"], "sent")
            smtp_inst.send_message.assert_called_once()

    def test_notifications_and_admin_dashboard_endpoints(self):
        # Unauthenticated admin endpoints -> 401
        self.assertEqual(self.client.get("/api/admin/overview").status_code, 401)
        self.assertEqual(self.client.get("/api/notifications").status_code, 401)

        # Standard user -> 403 on admin endpoints
        self._register_and_login(name="Customer", email="cust@example.com", password="password123")
        self.assertEqual(self.client.get("/api/admin/overview").status_code, 403)
        self.assertEqual(self.client.get("/api/admin/users").status_code, 403)
        self.assertEqual(self.client.get("/api/admin/logs").status_code, 403)

        mock_stripe = MagicMock()
        mock_stripe.v1.customers.create.return_value = SimpleNamespace(id="cus_test")
        mock_stripe.v1.checkout.sessions.create.return_value = SimpleNamespace(
            id="cs_notif", url="https://checkout.stripe.com/pay/notif"
        )
        with patch.object(ts_app, "_get_stripe_client", return_value=mock_stripe):
            r_split = self.client.post("/api/splits", json={
                "title": "Notif Trip",
                "totalamount": "40.00",
                "currency": "usd",
                "members": [_m("Alice")],
            })
        bid = r_split.get_json()["bookingid"]
        sid = r_split.get_json()["shares"][0]["shareid"]

        secret = "whsec_notif_test"
        with patch.object(ts_app, "STRIPE_WEBHOOK_SECRET", secret):
            p_ok, h_ok = _signed_webhook(secret, "evt_notif_1", "checkout.session.completed", {
                "payment_status": "paid",
                "metadata": {"bookingid": bid, "shareid": sid, "attempt": "1"},
            })
            self.client.post("/webhooks/stripe", data=p_ok, headers=h_ok)

        r_notif = self.client.get("/api/notifications")
        self.assertEqual(r_notif.status_code, 200)
        notif_data = r_notif.get_json()
        self.assertEqual(notif_data["unread_count"], 2)
        self.assertTrue(any("Alice paid 40.00 USD" in n["message"] for n in notif_data["notifications"]))

        r_read = self.client.post("/api/notifications/read", json={})
        self.assertEqual(r_read.status_code, 200)
        self.assertEqual(self.client.get("/api/notifications").get_json()["unread_count"], 0)

        # Sign in as seeded admin (admin@example.com / 12345)
        self.client.post("/api/auth/logout")
        r_admin_login = self.client.post("/api/auth/login", json={
            "email": "admin@example.com",
            "password": "12345",
        })
        self.assertEqual(r_admin_login.status_code, 200)
        self.assertEqual(r_admin_login.get_json()["user"]["role"], "admin")
        self.assertNotIn("password_hash", json.dumps(r_admin_login.get_json()))

        ov = self.client.get("/api/admin/overview").get_json()
        self.assertGreaterEqual(ov["total_users"], 2)
        self.assertEqual(ov["total_splits"], 1)
        self.assertEqual(ov["paid_shares"], 1)

        users_resp = self.client.get("/api/admin/users").get_json()
        self.assertNotIn("password_hash", json.dumps(users_resp))
        cust = next(u for u in users_resp["users"] if u["email"] == "cust@example.com")
        detail = self.client.get(f"/api/admin/users/{cust['id']}").get_json()
        self.assertEqual(len(detail["splits"]), 1)

        logs_resp = self.client.get(f"/api/admin/logs?booking_id={bid}").get_json()
        self.assertGreaterEqual(len(logs_resp["logs"]), 1)

    def test_admin_delete_split_and_audit_log(self):
        # Unauthenticated -> 401
        self.assertEqual(self.client.delete("/api/admin/bookings/bk_x").status_code, 401)

        # Standard user creates a split with 1 paid share and 1 unpaid Payment Link
        self._register_and_login(name="Owner", email="owner@example.com", password="password123")
        self.assertEqual(self.client.delete("/api/admin/bookings/bk_x").status_code, 403)

        mock_stripe = MagicMock()
        mock_stripe.v1.customers.create.return_value = SimpleNamespace(id="cus_ad")
        mock_stripe.v1.prices.create.side_effect = [SimpleNamespace(id="pr_1"), SimpleNamespace(id="pr_2")]
        mock_stripe.v1.payment_links.create.side_effect = [
            SimpleNamespace(id="plink_paid", url="https://buy.stripe.com/p1"),
            SimpleNamespace(id="plink_unpaid", url="https://buy.stripe.com/p2"),
        ]
        with patch.object(ts_app, "_get_stripe_client", return_value=mock_stripe):
            r_split = self.client.post("/api/splits", json={
                "title": "Admin Delete Trip",
                "totalamount": "100.00",
                "currency": "usd",
                "mode": "link",
                "members": [_m("Alice"), _m("Bob")],
            })
        bid = r_split.get_json()["bookingid"]
        s1 = r_split.get_json()["shares"][0]["shareid"]

        secret = "whsec_ad_test"
        with patch.object(ts_app, "STRIPE_WEBHOOK_SECRET", secret):
            p_ok, h_ok = _signed_webhook(secret, "evt_ad_1", "checkout.session.completed", {
                "payment_status": "paid",
                "metadata": {"bookingid": bid, "shareid": s1, "attempt": "1"},
            })
            self.client.post("/webhooks/stripe", data=p_ok, headers=h_ok)

        # Regular user cannot delete paid split -> 409
        self.assertEqual(self.client.delete(f"/api/bookings/{bid}").status_code, 409)

        # Sign in as admin and delete split (override)
        self.client.post("/api/auth/logout")
        self.client.post("/api/auth/login", json={"email": "admin@example.com", "password": "12345"})
        with patch.object(ts_app, "_get_stripe_client", return_value=mock_stripe):
            r_del = self.client.delete(f"/api/admin/bookings/{bid}")
        self.assertEqual(r_del.status_code, 200)
        del_data = r_del.get_json()
        self.assertTrue(del_data["deleted"])
        self.assertEqual(del_data["prior_paidcount"], 1)
        self.assertTrue(del_data["paid_override"])
        mock_stripe.v1.payment_links.update.assert_called_once_with("plink_unpaid", params={"active": False})

        # Audit log appears in /api/admin/logs
        audit_logs = self.client.get("/api/admin/logs?status=admin_delete_split").get_json()["logs"]
        self.assertEqual(len(audit_logs), 1)
        self.assertEqual(audit_logs[0]["booking_id"], bid)
        self.assertEqual(audit_logs[0]["admin_email"], "admin@example.com")
        self.assertEqual(audit_logs[0]["prior_paidcount"], 1)

    def test_splitwise_status_groups_expenses_and_import(self):
        # Unauthenticated -> 401
        self.assertEqual(self.client.get("/api/splitwise/status").status_code, 401)
        self._register_and_login()

        st = self.client.get("/api/splitwise/status").get_json()
        self.assertFalse(st["connected"])
        self.assertTrue(st["mock_available"])

        groups = self.client.get("/api/splitwise/groups").get_json()["groups"]
        expenses = self.client.get("/api/splitwise/expenses").get_json()["expenses"]
        self.assertGreaterEqual(len(groups), 1)
        self.assertGreaterEqual(len(expenses), 1)

        # Import INR expense -> safely normalized to USD with currency_note
        imp = self.client.post("/api/splitwise/import", json={"kind": "expense", "id": "sw_exp_inr"})
        self.assertEqual(imp.status_code, 200)
        imp_data = imp.get_json()
        self.assertEqual(imp_data["currency"], "usd")
        self.assertIsNotNone(imp_data["currency_note"])
        self.assertEqual(len(imp_data["participants"]), 2)

    def test_splitwise_demo_login_idempotent_sync_and_admin_visibility(self):
        # Unauthenticated admin connections -> 401
        self.assertEqual(self.client.get("/api/admin/splitwise-connections").status_code, 401)

        # Demo login creates/links user and runs initial sync
        r_login = self.client.post("/api/splitwise/demo-login")
        self.assertEqual(r_login.status_code, 200)
        login_data = r_login.get_json()
        self.assertIn("user", login_data)
        self.assertGreater(login_data["sync"]["synced_new"], 0)

        # Second sync is idempotent (synced_new == 0)
        r_sync2 = self.client.post("/api/splitwise/sync")
        self.assertEqual(r_sync2.status_code, 200)
        self.assertEqual(r_sync2.get_json()["synced_new"], 0)

        # Non-admin -> 403 on admin splitwise connections
        self.assertEqual(self.client.get("/api/admin/splitwise-connections").status_code, 403)

        # Admin -> 200 and no access_token exposed
        self.client.post("/api/auth/logout")
        self.client.post("/api/auth/login", json={"email": "admin@example.com", "password": "12345"})
        r_admin = self.client.get("/api/admin/splitwise-connections")
        self.assertEqual(r_admin.status_code, 200)
        conns = r_admin.get_json()["connections"]
        self.assertGreaterEqual(len(conns), 1)
        for c in conns:
            self.assertNotIn("access_token", c)

    def test_group_templates_due_date_and_accounting_exports(self):
        self._register_and_login()

        # Reject INR currency on template
        bad_tpl = self.client.post("/api/templates", json={
            "name": "Bad INR Group",
            "default_currency": "inr",
            "members": [_m("Alice")],
        })
        self.assertEqual(bad_tpl.status_code, 400)

        # Create, list, and delete reusable group roster
        r_tpl = self.client.post("/api/templates", json={
            "name": "Tokyo Crew",
            "default_currency": "usd",
            "members": [_m("Alice"), _m("Bob")],
        })
        self.assertEqual(r_tpl.status_code, 201)
        tid = r_tpl.get_json()["id"]
        self.assertEqual(len(self.client.get("/api/templates").get_json()["templates"]), 1)

        # Create a split with a past due_at to verify overdue calculation & exports
        mock_stripe = MagicMock()
        mock_stripe.v1.customers.create.return_value = SimpleNamespace(id="cus_exp")
        mock_stripe.v1.checkout.sessions.create.side_effect = [
            SimpleNamespace(id="cs_exp1", url="https://checkout.stripe.com/pay/exp1"),
            SimpleNamespace(id="cs_exp2", url="https://checkout.stripe.com/pay/exp2"),
        ]
        with patch.object(ts_app, "_get_stripe_client", return_value=mock_stripe):
            r_split = self.client.post("/api/splits", json={
                "title": "=SUM(1,2) Offsite Hotel",
                "totalamount": "120.00",
                "currency": "usd",
                "due_at": "2020-01-01",
                "members": [_m("Alice"), _m("Bob")],
            })
        self.assertEqual(r_split.status_code, 201)
        split_data = r_split.get_json()
        self.assertEqual(split_data["due_at"], "2020-01-01")
        self.assertTrue(split_data["is_overdue"])
        bid = split_data["bookingid"]

        # CSV export neutralizes formula injection and hides internal Stripe IDs
        r_csv = self.client.get(f"/api/bookings/{bid}/export")
        self.assertEqual(r_csv.status_code, 200)
        csv_text = r_csv.get_data(as_text=True)
        self.assertIn("'=SUM(1,2) Offsite Hotel", csv_text)
        self.assertNotIn("cus_exp", csv_text)
        self.assertNotIn("cs_exp1", csv_text)

        # Printable receipt escapes HTML and returns 200
        r_rec = self.client.get(f"/api/bookings/{bid}/receipt")
        self.assertEqual(r_rec.status_code, 200)
        self.assertIn("TransitSplit Settlement Audit Pack", r_rec.get_data(as_text=True))

        # Delete template
        self.assertEqual(self.client.delete(f"/api/templates/{tid}").status_code, 200)
        self.assertEqual(len(self.client.get("/api/templates").get_json()["templates"]), 0)


if __name__ == "__main__":
    unittest.main()
