"""Codex audit 10/12/2026, S2 (P1): a manual stock adjustment pressed twice posts twice (+5 becomes +10).

The adjust screen has no double-submit guard: the same POST sent again (a double click, a double Enter, or the
browser retrying an answer that never came) posts a second movement. The money forms already carry the same
protection (app.js ONCE_PATHS + api AUTO_ONCE_PATHS); the adjustment did not.

Synthetic data only."""
import uuid
from decimal import Decimal

from app.inventory import service as inv
from tests.test_api import APICase, H


class AdjustCase(APICase):
    def setUp(self):
        super().setUp()
        self.http_login()
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=self.pan, qty_delta=10, batch_id=None,
                              movement_type="opening", unit_cost=Decimal("2"))

    def stock(self):
        return self.db.one("SELECT coalesce(sum(qty),0) q FROM stock_balances WHERE item_id=?", (self.pan,))["q"]

    def moves(self):
        return self.db.one("SELECT count(*) n FROM stock_movements WHERE movement_type='adjustment'"
                           " AND ref_type='manual_adjust'")["n"]


class TestAdjustDoublePress(AdjustCase):
    def test_the_same_press_twice_adds_five_once(self):
        """The screen sends no Idempotency-Key on this route: the second identical press must not post again."""
        body = {"qty_delta": 5, "reason": "found", "note": "تجربة"}
        first = self.c.post(f"/api/items/{self.pan}/adjust", json=body, headers=H)
        self.assertEqual(first.status_code, 200, first.text)
        second = self.c.post(f"/api/items/{self.pan}/adjust", json=body, headers=H)
        self.assertIn(second.status_code, (200, 409), second.text)     # replayed, or refused as unconfirmed
        self.assertEqual(self.stock(), 15)                             # +5 once, never +10
        self.assertEqual(self.moves(), 1)

    def test_the_same_key_twice_adds_five_once(self):
        key = uuid.uuid4().hex
        body = {"qty_delta": 5, "reason": "found", "note": "تجربة"}
        self.assertEqual(self.c.post(f"/api/items/{self.pan}/adjust", json=body,
                                     headers={**H, "Idempotency-Key": key}).status_code, 200)
        again = self.c.post(f"/api/items/{self.pan}/adjust", json=body, headers={**H, "Idempotency-Key": key})
        self.assertEqual(again.status_code, 200, again.text)
        self.assertEqual(self.stock(), 15)
        self.assertEqual(self.moves(), 1)

    def test_a_different_adjustment_right_after_still_posts(self):
        """The guard is for the same press repeated, never for a second, different adjustment."""
        a = {"qty_delta": 5, "reason": "found", "note": "زيادة أولى"}
        b = {"qty_delta": 5, "reason": "found", "note": "زيادة تانية"}
        self.assertEqual(self.c.post(f"/api/items/{self.pan}/adjust", json=a, headers=H).status_code, 200)
        self.assertEqual(self.c.post(f"/api/items/{self.pan}/adjust", json=b, headers=H).status_code, 200)
        self.assertEqual(self.stock(), 20)
        self.assertEqual(self.moves(), 2)
