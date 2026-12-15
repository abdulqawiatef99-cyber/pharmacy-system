"""Review a-money item 9: a supplier return and a drawer payout sent twice quickly by a client that sends no
Idempotency-Key were posted twice. The same request within a few seconds now replays the first answer; after the
window an identical request is a new one. Synthetic data only."""
from decimal import Decimal
from unittest.mock import patch

from app.core import idempotency
from app.inventory import service as inv
from app.sales.cash import CashDrawer
from tests.test_api import APICase, H


def age_keys(db, seconds=idempotency.AUTO_KEY_SECONDS + 1):
    with db.transaction():
        db.execute("UPDATE idempotency_keys SET created_at=strftime('%Y-%m-%dT%H:%M:%fZ','now',?)",
                   (f"-{seconds} seconds",))


class TestSupplierReturnWithoutKey(APICase):
    def setUp(self):
        super().setUp()
        self.http_login()
        with self.db.transaction():
            self.b = inv.get_or_create_batch(self.db, self.ctx, self.pan, "Z1", "2030-01-31")
            inv.post_movement(self.db, self.ctx, item_id=self.pan, qty_delta=10, batch_id=self.b,
                              movement_type="purchase", unit_cost=Decimal("12"))
        self.sid = self.db.one("SELECT id FROM suppliers")["id"]
        self.body = {"supplier_id": self.sid, "lines": [{"item_id": self.pan, "batch_id": self.b, "qty_base": 2,
                                                         "reason": "damaged"}]}

    def post(self):
        return self.c.post("/api/supplier-returns", json=self.body, headers=H)

    def count(self):
        return self.db.one("SELECT count(*) FROM supplier_returns")[0]

    def test_two_quick_submits_make_one_return(self):
        first, second = self.post(), self.post()
        self.assertEqual((first.status_code, second.status_code), (200, 200), second.text)
        self.assertEqual(second.json()["id"], first.json()["id"])
        self.assertEqual(second.headers.get("Idempotent-Replay"), "true")
        self.assertEqual(self.count(), 1)
        self.assertEqual(inv.batch_qty(self.db, self.ctx.org_id, self.ctx.branch_id, self.pan, self.b), 8)
        self.assertEqual(self.db.one("SELECT count(*) FROM supplier_ledger WHERE kind='return'")[0], 1)

    def test_the_same_return_after_the_window_is_refused_not_recorded(self):
        # This test used to assert the defect Codex C1 names: the same return sent again after the ten-second
        # content-key window was recorded a SECOND time. It is refused now; a corrected return still posts
        # (test_a_different_return_is_not_held_back).
        self.assertEqual(self.post().status_code, 200)
        with self.db.transaction():
            self.db.execute("UPDATE idempotency_keys SET created_at=strftime('%Y-%m-%dT%H:%M:%fZ','now',?)",
                            (f"-{idempotency.AUTO_KEY_SECONDS + 1} seconds",))
        again = self.post()
        self.assertEqual((again.status_code, again.json()["error"]["code"]), (409, "duplicate_request"), again.text)
        self.assertNotIn("Idempotent-Replay", again.headers)
        self.assertEqual(self.count(), 1)

    def test_a_different_return_is_not_held_back(self):
        self.assertEqual(self.post().status_code, 200)
        self.body["lines"][0]["qty_base"] = 4                  # two boxes of 2, not the same body
        self.assertEqual(self.post().status_code, 200)
        self.assertEqual(self.count(), 2)

    def test_a_client_key_that_looks_automatic_keeps_its_full_life(self):
        keyed = {**H, "Idempotency-Key": "auto:" + "0" * 64}
        first = self.c.post("/api/supplier-returns", json=self.body, headers=keyed)
        self.assertEqual(first.status_code, 200, first.text)
        age_keys(self.db)
        again = self.c.post("/api/supplier-returns", json=self.body, headers=keyed)
        self.assertEqual(again.headers.get("Idempotent-Replay"), "true", again.text)
        self.assertEqual(self.count(), 1)

    def test_an_unconfirmed_return_is_never_forgotten(self):
        original = self.db.execute

        def fail(sql, params=()):
            if sql.startswith("UPDATE idempotency_keys SET status"):
                raise OSError("Synthetic persistence failure")
            return original(sql, params)

        with patch.object(self.db, "execute", side_effect=fail):
            self.assertEqual(self.post().status_code, 500)      # saved, but its answer was not stored
        self.assertEqual(self.count(), 1)
        age_keys(self.db)
        again = self.post()
        self.assertEqual((again.status_code, again.json()["error"]["code"]), (409, "idempotency_unconfirmed"))
        self.assertEqual(self.count(), 1)

    def test_a_refused_return_does_not_block_the_corrected_one(self):
        self.body["lines"][0]["qty_base"] = 98                 # whole boxes, more than the shelf
        self.assertEqual(self.post().status_code, 409)
        self.body["lines"][0]["qty_base"] = 2
        self.assertEqual(self.post().status_code, 200)
        self.assertEqual(self.count(), 1)


class TestPayoutWithoutKey(APICase):
    def setUp(self):
        super().setUp()
        CashDrawer(self.db).open(self.ctx, 10000)
        self.http_login()
        self.payload = {"amount": 1000, "kind": "payout", "note": "Synthetic payout"}

    def post(self):
        return self.c.post("/api/cash/movements", json=self.payload, headers=H)

    def payouts(self):
        return self.db.one("SELECT count(*) FROM cash_movements WHERE kind='payout'")[0]

    def test_two_quick_payouts_post_once(self):
        first, second = self.post(), self.post()
        self.assertEqual((first.status_code, second.status_code), (200, 200), second.text)
        self.assertEqual(second.headers.get("Idempotent-Replay"), "true")
        self.assertEqual(self.payouts(), 1)
        self.assertEqual(CashDrawer(self.db).summary(self.ctx)["expected_cash"], 9000)

    def test_the_same_payout_after_the_window_is_refused_not_posted_again(self):
        # This test used to assert the defect Codex C1 names: the same payout sent again after the ten-second
        # content-key window posted the money a second time (8,000.00 expected instead of 9,000.00).
        self.assertEqual(self.post().status_code, 200)
        with self.db.transaction():
            self.db.execute("UPDATE idempotency_keys SET created_at=strftime('%Y-%m-%dT%H:%M:%fZ','now',?)",
                            (f"-{idempotency.AUTO_KEY_SECONDS + 1} seconds",))
        again = self.post()
        self.assertEqual((again.status_code, again.json()["error"]["code"]), (409, "duplicate_request"), again.text)
        self.assertNotIn("Idempotent-Replay", again.headers)
        self.assertEqual(self.payouts(), 1)
        self.assertEqual(CashDrawer(self.db).summary(self.ctx)["expected_cash"], 9000)

    def test_a_client_key_that_looks_automatic_keeps_its_full_life(self):
        keyed = {**H, "Idempotency-Key": "auto:" + "0" * 64}
        self.assertEqual(self.c.post("/api/cash/movements", json=self.payload, headers=keyed).status_code, 200)
        age_keys(self.db)
        again = self.c.post("/api/cash/movements", json=self.payload, headers=keyed)
        self.assertEqual(again.headers.get("Idempotent-Replay"), "true", again.text)
        self.assertEqual(self.payouts(), 1)

    def test_a_keyed_request_keeps_its_own_key(self):
        self.assertEqual(self.c.post("/api/cash/movements", json=self.payload,
                                     headers={**H, "Idempotency-Key": "k1"}).status_code, 200)
        self.assertEqual(self.c.post("/api/cash/movements", json=self.payload,
                                     headers={**H, "Idempotency-Key": "k2"}).status_code, 200)
        self.assertEqual(self.payouts(), 2)                   # two keys from the screen: two deliberate payouts
