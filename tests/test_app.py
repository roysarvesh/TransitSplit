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


def _signed_webhook(secret: str, evt_id: str, evt_type: str, obj: dict) -> tuple[bytes, dict]:
    payload = json.dumps({"id": evt_id, "type": evt_type, "data": {"object": obj}}).encode("utf-8")
    ts = int(time.time())
    sig = hmac.new(secret.encode("utf-8"), f"{ts}.".encode("utf-8") + payload, hashlib.sha256).hexdigest()
    return payload, {"Stripe-Signature": f"t={ts},v1={sig}", "Content-Type": "application/json"}


class TransitSplitTests(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        ts_app.STATE_FILE = os.path.join(self.tmp_dir.name, "state.json")
        ts_app.BOOKINGS.clear()
        ts_app.PROCESSED_EVENT_IDS.clear()
        self.client = ts_app.app.test_client()

    def tearDown(self):
        self.tmp_dir.cleanup()

    def test_exact_integer_and_weighted_splits(self):
        self.assertEqual(ts_app.split_integer_cents(10000, 3), [3334, 3333, 3333])
        self.assertEqual(sum(ts_app.split_integer_cents(10000, 3)), 10000)
        weighted = ts_app.split_weighted_cents(30000, [Decimal("2"), Decimal("1"), Decimal("1")])
        self.assertEqual(weighted, [15000, 7500, 7500])

    def test_minimum_share_guardrail(self):
        resp = self.client.post("/api/splits", json={
            "title": "Too Small",
            "totalamount": "0.60",
            "currency": "usd",
            "mode": "checkout",
            "members": ["Alice", "Bob"],
        })
        self.assertEqual(resp.status_code, 400)
        self.assertIn("minimum", resp.get_json()["error"].lower())

    def test_customer_creation_idempotency_reissue_stale_guard_and_lock(self):
        mock_stripe = MagicMock()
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
                "deadline_minutes": 60,
                "members": [
                    {"name": "Alice", "email": "alice@example.com", "weight": 1},
                    {"name": "Bob", "weight": 1},
                ],
            })
            self.assertEqual(create_resp.status_code, 201)
            booking = create_resp.get_json()
            bid = booking["bookingid"]
            s1, s2 = booking["shares"][0]["shareid"], booking["shares"][1]["shareid"]

            # Stripe Customer created for Alice and attached to Checkout Session
            mock_stripe.v1.customers.create.assert_called_once()
            first_call_kwargs = mock_stripe.v1.checkout.sessions.create.call_args_list[0].kwargs
            self.assertEqual(first_call_kwargs["params"]["customer"], "cus_alice_1")
            self.assertIn("idempotency_key", first_call_kwargs["options"])

            secret = "whsec_unit_test_secret"
            with patch.object(ts_app, "STRIPE_WEBHOOK_SECRET", secret):
                # Invalid signature rejected
                bad_resp = self.client.post("/webhooks/stripe", data=b"{}", headers={"Stripe-Signature": "t=1,v1=bad"})
                self.assertEqual(bad_resp.status_code, 400)

                # Share 1 expires via checkout.session.expired
                p_exp, h_exp = _signed_webhook(secret, "evt_exp_1", "checkout.session.expired", {
                    "metadata": {"bookingid": bid, "shareid": s1, "attempt": "1"}
                })
                self.assertEqual(self.client.post("/webhooks/stripe", data=p_exp, headers=h_exp).status_code, 200)
                mid = self.client.get(f"/api/bookings/{bid}").get_json()
                self.assertEqual(mid["shares"][0]["status"], "expired")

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

            # Verify state persisted to disk and survives reload
            ts_app.BOOKINGS.clear()
            ts_app.PROCESSED_EVENT_IDS.clear()
            ts_app._load_state()
            reloaded = self.client.get(f"/api/bookings/{bid}").get_json()
            self.assertTrue(reloaded["locked"])

    def test_health_and_no_frontend_secrets(self):
        h = self.client.get("/api/health")
        self.assertEqual(h.status_code, 200)
        self.assertTrue(h.get_json()["ok"])
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for rel in ["templates/index.html", "static/styles.css", "static/app.js"]:
            with open(os.path.join(root, rel), encoding="utf-8") as fh:
                txt = fh.read()
            self.assertNotIn("sk_test_", txt)
            self.assertNotIn("rk_test_", txt)
            self.assertNotIn("whsec_", txt)


if __name__ == "__main__":
    unittest.main()
