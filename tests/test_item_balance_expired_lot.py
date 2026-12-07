"""An item whose only stock is one expired lot, an invented example: the items screen showed balance 0 while the
bottom strip said there were expired packs with stock, and the expiry report listed that lot with its units.

The batch really did carry its 4 units: a written-off lot has no stock_balances row left, so the expiry report (and
the strip) could not see it. What was wrong was the balance on the items screen: it showed only what can be sold
(expired lots are refused at the till, M-009) under the plain word «الرصيد», with nothing saying the units were
there. The balance now shows what the pharmacy holds and names the expired part on the same line; `stock_qty`
(the sellable figure) keeps driving the till, the low-stock badge and the pack lock exactly as before.
Synthetic data only."""
from datetime import timedelta
from decimal import Decimal

from app.inventory import service as inv
from app.sales.service import local_today
from tests.test_owner_plan_priority_1_2 import PlanCase


class TestExpiredLot(PlanCase):
    def setUp(self):
        super().setUp()
        self.past = (local_today() - timedelta(days=30)).isoformat()
        with self.db.transaction():
            self.batch = inv.get_or_create_batch(self.db, self.ctx, self.pan, "LOT-EXPIRED-1", self.past)
            inv.post_movement(self.db, self.ctx, item_id=self.pan, qty_delta=4, batch_id=self.batch,
                              movement_type="purchase", unit_cost=Decimal("125"))

    def row(self):
        rows = self.call("GET", "/api/items?q=Panadol&meta=1")["items"]
        return next(r for r in rows if r["id"] == self.pan)

    def test_the_items_balance_shows_the_units_the_report_shows(self):
        r = self.row()
        self.assertEqual((r["stock_qty"], r["expired_qty"], r["on_hand_qty"]), (20, 4, 24))   # 20 sellable + 4 expired
        stock = self.call("GET", "/api/reports/stock")
        lot = next(x for x in stock["expiring"] if x["batch_no"] == "LOT-EXPIRED-1")
        self.assertEqual(lot["qty"], 4)
        # the balance and the report now say the same thing about the same lot
        self.assertEqual(r["expired_qty"], lot["qty"])

    def test_the_item_card_agrees_with_its_own_lot_list(self):
        c = self.call("GET", f"/api/items/{self.pan}/card")
        self.assertEqual((c["stock_qty"], c["expired_qty"], c["on_hand_qty"]), (20, 4, 24))
        self.assertEqual(sum(b["qty"] for b in c["batches"]), c["on_hand_qty"])

    def test_the_till_still_refuses_the_expired_lot(self):
        """The sellable figure is unchanged: nothing about selling moved with the balance."""
        self.assertEqual(self.row()["stock_qty"], 20)
        self.call("POST", "/api/cash/open", 201, json={"opening_cash": 10000})
        sid = self.draft()
        r = self.c.post(f"/api/sales/{sid}/lines", headers={"X-Requested-With": "pharm"},
                        json={"item_id": self.pan, "packs": 11})     # 22 units: only 20 are sellable
        self.assertGreaterEqual(r.status_code, 400, r.text)
        self.assertIn("الكمية", r.text)
