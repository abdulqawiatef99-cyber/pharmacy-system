"""v5-B (Codex P2 on #625, app/procurement/purchase_plan.py:227): the duplicate guard on a delivery kept only the
last key, so a late retry of an older delivery was recorded a second time: 3 then 3 of 10 came out 9 instead of 6.
Every delivery now keeps its own key and the guard checks all of them, so a retried old delivery is recognised.
Synthetic data."""
import json

from tests.test_api import H
from tests.test_night_p4_receipts import ReceiptCase


class TestARetriedOldDelivery(ReceiptCase):
    def test_a_late_retry_of_an_older_delivery_is_not_recorded_twice(self):
        # 3 + 3 of 10 is 6. The first press is retried late because its answer was lost: one delivery, not a third.
        self.assertEqual(self.receipt(3, key="k1").status_code, 200)
        self.assertEqual(self.receipt(3, key="k2").status_code, 200)
        _o, ln = self.line()
        self.assertEqual(ln["got"], 6)
        self.assertEqual(self.receipt(3, key="k1").status_code, 200)     # the late retry of the first press
        o, ln = self.line()
        self.assertEqual(ln["got"], 6, "the late retry of an older delivery was recorded a second time")
        self.assertEqual((o["received"], o["missing"]), (6, 4))
        self.assertEqual(len(ln["receipts"]), 2)

    def test_every_delivery_keeps_its_key_not_only_the_last_one(self):
        for key in ("k1", "k2", "k3"):
            self.assertEqual(self.receipt(2, key=key).status_code, 200)
        _o, ln = self.line()
        self.assertEqual(ln["got"], 6)
        for key in ("k1", "k2", "k3"):                                  # each of the three, retried late
            self.assertEqual(self.receipt(2, key=key).status_code, 200)
            _o, ln = self.line()
            self.assertEqual(ln["got"], 6, f"the retry of {key} was recorded a second time")
        self.assertEqual(len(ln["receipts"]), 3)
        self.assertEqual(self.receipt(4, key="k4").status_code, 200)     # a real new delivery still counts
        _o, ln = self.line()
        self.assertEqual(ln["got"], 10)

    def test_a_line_recorded_before_this_fix_still_refuses_its_own_retry(self):
        # the shape the program wrote until now: the last key on its own, no list of keys
        self.assertEqual(self.receipt(3, key="k1").status_code, 200)
        rows = json.loads(self.db.one("SELECT value FROM org_settings WHERE org_id=? AND key='purchase_orders'",
                                      (self.ctx.org_id,))["value"])
        line = rows[0]["lines"][0]
        line.pop("receipt_keys", None)
        line["last_key"] = "k1"
        with self.db.transaction():
            self.db.execute("UPDATE org_settings SET value=? WHERE org_id=? AND key='purchase_orders'",
                            (json.dumps(rows), self.ctx.org_id))
        self.assertEqual(self.receipt(3, key="k1").status_code, 200)
        _o, ln = self.line()
        self.assertEqual(ln["got"], 3, "an older record lost its guard when the keys moved to a list")

    def test_resetting_a_line_drops_the_keys_with_the_deliveries_it_had(self):
        self.assertEqual(self.receipt(3, key="k1").status_code, 200)
        self.assertEqual(self.c.post(f"/api/procurement/orders/{self.order}/line",
                                     json={"item_id": self.item, "status": "sent"}, headers=H).status_code, 200)
        # got is 0 again, so the same key is a new delivery, not a repeat of one the reset threw away
        self.assertEqual(self.receipt(3, key="k1").status_code, 200)
        _o, ln = self.line()
        self.assertEqual(ln["got"], 3)
        self.assertEqual(len(ln["receipts"]), 1)
