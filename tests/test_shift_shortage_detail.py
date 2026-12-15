"""Owner 14/12/2026 (Telegram, 10:36 PM): «عاوزين نراجع العجز ده كله بالتفصيل» — a close of 19,108.50 expected
against 6,994.50 counted, and «فواتير التوصيل كلها كانت متعلقة برا»، and «أنهي فواتير توصيل اتسجل «وصل المبلغ»
فيها وهي من شيفت قديم».

`difference_hunt` now names every row that made up the expected cash (the same rows `_expected()` sums) and marks
the delivery invoices whose cash was recorded into this shift while the invoice itself belongs to an older one —
`_movement_shift` sends the money to the open shift of the register when the sale's own shift is closed, so it
lands in today's drawer while `sales.shift_id` still points at the old one. Synthetic data only.
"""
import unittest
from datetime import timedelta
from decimal import Decimal

from app.inventory import service as inv
from app.sales.cash import CashDrawer, open_shift_id
from app.sales.service import Sales, local_today
from app.sales import shift_tools
from tests.test_api import APICase


def sell(s, ctx, item, units, **details):
    sid = s.create(ctx)
    d = s.add_line(ctx, sid, item, units=units)
    if details:
        d = s.set_details(ctx, sid, details)
    f = s.safety_check(ctx, sid)
    return s.complete(ctx, sid, payments=[{"method": "cash", "amount": d["total"]}],
                      safety_decisions={i: "ok" for i in range(len(f))}, confirm_below_cost=True)


class TestShortageDetail(APICase):
    def setUp(self):
        super().setUp()
        self.s, self.cd = Sales(self.db), CashDrawer(self.db)
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, self.pan, "SHORT-1",
                                        (local_today() + timedelta(days=500)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=self.pan, qty_delta=20, batch_id=b,
                              movement_type="purchase", unit_cost=Decimal("15"))
        self.cd.open(self.ctx, 10000)                        # 100.00 opening float

    def test_every_movement_is_listed_and_adds_up_to_the_expected(self):
        sale = sell(self.s, self.ctx, self.pan, 2)           # 2 units = 40.00
        self.cd.movement(self.ctx, 500, "payout", "فكة للمندوب")
        shift = open_shift_id(self.db, self.ctx)
        h = shift_tools.difference_hunt(self.db, self.ctx, shift)
        self.assertEqual([r["label"] for r in h["ledger"]], ["فاتورة بيع نقدي", "مصروف من الخزينة"])
        self.assertEqual([r["amount"] for r in h["ledger"]], [sale["total"], -500])
        self.assertEqual(h["opening_cash"], 10000)
        self.assertEqual(h["ledger_total"], sale["total"] - 500)
        self.assertEqual(h["expected_from_ledger"], 10000 + sale["total"] - 500)
        self.assertEqual(h["ledger"][0]["sale_no"], sale["sale_no"])   # the invoice the money came from
        self.assertEqual(h["old_shift_settlements"], [])

    def test_a_delivery_settled_after_its_shift_closed_is_marked(self):
        first = open_shift_id(self.db, self.ctx)
        order = sell(self.s, self.ctx, self.pan, 2, kind="delivery", delivery={"phone": "0100"})
        self.assertEqual(order["delivery"]["status"], "out")           # the courier carries the cash
        # shift guard v3 (#793): a shift does not close over the courier's cash on its own. This is the exception the
        # guard keeps — the owner or a manager with his PIN and a written reason — which is exactly how a shift gets
        # closed with a delivery still out in the real pharmacy, and how the money then lands in the next drawer.
        from dataclasses import replace
        owner_override = replace(self.ctx, approver_id=self.ctx.user_id,
                                 approver_permissions=frozenset({"cash.close"}))
        self.cd.close(owner_override, counted_cash=10000, note="المندوب هيسلّم الفلوس بكرة", shift_id=first,
                      float_ack=True, float_left=10000)
        # the courier says the order reached the customer before the next shift opens (the guard refuses an open
        # over a delivery nobody recorded), and the cash itself only arrives later, in the shift after it
        self.s.delivery_status(self.ctx, order["id"], "delivered")
        self.cd.open(self.ctx, 10000)                                  # today's shift, the same register
        second = open_shift_id(self.db, self.ctx)
        self.s.delivery_status(self.ctx, order["id"], "settled", confirm_old=True)   # P1-1: another shift, asks first
        h = shift_tools.difference_hunt(self.db, self.ctx, second)
        self.assertEqual(len(h["old_shift_settlements"]), 1)
        row = h["old_shift_settlements"][0]
        self.assertEqual((row["sale_no"], row["amount"]), (order["sale_no"], order["total"]))
        self.assertTrue(row["old_shift"])
        self.assertTrue(any("شيفت قديم" in x for x in h["hints"]))
        self.assertEqual(h["expected_from_ledger"], 10000 + order["total"])   # the money is in TODAY's drawer

    def test_a_delivery_settled_in_its_own_shift_is_not_marked(self):
        order = sell(self.s, self.ctx, self.pan, 2, kind="delivery", delivery={"phone": "0100"})
        self.s.delivery_status(self.ctx, order["id"], "settled")
        shift = open_shift_id(self.db, self.ctx)
        h = shift_tools.difference_hunt(self.db, self.ctx, shift)
        self.assertEqual(len(h["delivery_settlements"]), 1)
        self.assertEqual(h["old_shift_settlements"], [])

    def test_the_screen_shows_it(self):
        self.http_login()
        shift = open_shift_id(self.db, self.ctx)
        r = self.c.get(f"/api/cash/shifts/{shift}/hunt")
        self.assertEqual(r.status_code, 200, r.text)
        d = r.json()
        for key in ("ledger", "ledger_total", "expected_from_ledger", "delivery_settlements", "old_shift_settlements"):
            self.assertIn(key, d)


if __name__ == "__main__":
    unittest.main()
