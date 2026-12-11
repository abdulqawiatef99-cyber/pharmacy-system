"""Codex C1 (reviews/codex-audits-2026-12-10.md, section 2; app/api/app.py:3689, app/core/idempotency.py:38):
a payout or a deposit sent by a client that sends no Idempotency-Key was held back from a double submit only for
ten seconds, then its own record was deleted. A client that retried the same request after that window (a lost
answer, a timeout, a retrying script) posted the money a second time, and the drawer was short by it.

The content of an unkeyed money request is its key for the whole replay period now: the same content sent again
inside the window replays the first answer, and after the window it is refused, never posted a second time.
Synthetic data only."""
from app.core import idempotency
from app.sales.cash import CashDrawer
from tests.test_api import APICase, H


def age_auto_keys(db, seconds=idempotency.AUTO_KEY_SECONDS + 1):
    """Move the stored answers past the content-key window, as ten seconds of a lost answer would."""
    with db.transaction():
        db.execute("UPDATE idempotency_keys SET created_at=strftime('%Y-%m-%dT%H:%M:%fZ','now',?)",
                   (f"-{seconds} seconds",))


class TestUnkeyedRetryAfterTheWindow(APICase):
    def setUp(self):
        super().setUp()
        CashDrawer(self.db).open(self.ctx, 10000)
        self.http_login()
        self.payout = {"amount": 1000, "kind": "payout", "note": "Synthetic payout"}

    def post(self, **body):
        return self.c.post("/api/cash/movements", json={**self.payout, **body}, headers=H)

    def movements(self):
        return self.db.one("SELECT count(*) FROM cash_movements")[0]

    def test_a_payout_retried_after_the_window_is_not_posted_twice(self):
        self.assertEqual(self.post().status_code, 200)
        age_auto_keys(self.db)
        retry = self.post()
        self.assertEqual(retry.status_code, 409, retry.text)
        self.assertEqual(retry.json()["error"]["code"], "duplicate_request")
        self.assertEqual(self.movements(), 1)
        self.assertEqual(CashDrawer(self.db).summary(self.ctx)["expected_cash"], 9000)
        self.assertEqual(self.db.one("SELECT count(*) FROM audit_log WHERE action='cash.payout'")[0], 1)

    def test_a_deposit_retried_after_the_window_is_not_posted_twice(self):
        body = {"amount": 1000, "kind": "deposit", "note": "Synthetic deposit"}
        self.assertEqual(self.c.post("/api/cash/movements", json=body, headers=H).status_code, 200)
        age_auto_keys(self.db)
        retry = self.c.post("/api/cash/movements", json=body, headers=H)
        self.assertEqual((retry.status_code, retry.json()["error"]["code"]), (409, "duplicate_request"), retry.text)
        self.assertEqual(self.movements(), 1)
        self.assertEqual(CashDrawer(self.db).summary(self.ctx)["expected_cash"], 11000)

    def test_a_payout_with_another_reason_after_the_window_still_posts(self):
        self.assertEqual(self.post().status_code, 200)
        age_auto_keys(self.db)
        self.assertEqual(self.post(note="Second synthetic payout").status_code, 200)
        self.assertEqual(self.movements(), 2)

    def test_a_payout_the_client_keyed_is_untouched(self):
        keyed = {**H, "Idempotency-Key": "c1-keyed"}
        self.assertEqual(self.c.post("/api/cash/movements", json=self.payout, headers=keyed).status_code, 200)
        age_auto_keys(self.db)
        again = self.c.post("/api/cash/movements", json=self.payout, headers=keyed)
        self.assertEqual(again.headers.get("Idempotent-Replay"), "true", again.text)
        self.assertEqual(self.movements(), 1)
