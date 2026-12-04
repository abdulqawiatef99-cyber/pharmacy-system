"""Owner 04/12/2026 02:39 (hub #35): «العميل لغى الأوردر». A delivery order the customer cancelled before it was
delivered (status «out»: the goods came back, no money came in) is cancelled on any day, through one confirmation;
nothing leaves the drawer. Every other sale keeps the same-day limit. Synthetic data."""
from pathlib import Path

from app.core.errors import Conflict, Forbidden
from tests.test_cashier_v2 import V2


class TestCancelCourierOrder(V2):
    def delivery_sale(self, payments=None):
        d = self.draft()
        d = self.s.set_details(self.ctx, d["id"], {"kind": "delivery", "delivery": {"address": "شارع تجربة",
                                                                                    "phone": "0100", "fee": 1000}})
        self.done(d, payments or [{"method": "cash", "amount": 5000}])
        return d["id"]

    def to_yesterday(self, sid):
        from datetime import datetime, timedelta
        at = self.db.one("SELECT completed_at FROM sales WHERE id=?", (sid,))["completed_at"]
        day = (datetime.fromisoformat(at[:19]) - timedelta(days=1)).isoformat()[:19]
        with self.db.transaction():
            self.db.execute("UPDATE sales SET completed_at=? WHERE id=?", (day + at[19:], sid))

    def stock(self):
        return self.db.one("SELECT coalesce(sum(qty_delta),0) q FROM stock_movements WHERE item_id=?", (self.pan,))["q"]

    def test_yesterdays_order_still_out_is_cancelled(self):
        before = self.stock()
        sid = self.delivery_sale()
        expected = self.cd.summary(self.ctx)["expected_cash"]
        self.to_yesterday(sid)
        r = self.s.void(self.ctx, sid, "العميل لغى الأوردر قبل ما يتسلّم")
        self.assertEqual(r["status"], "voided")
        self.assertEqual(self.stock(), before)                                   # the items are back
        self.assertEqual(self.cd.summary(self.ctx)["expected_cash"], expected)   # nothing left the drawer
        self.assertEqual(self.s.open_deliveries(self.ctx), [])
        self.assertEqual(self.db.one("SELECT status FROM sale_deliveries WHERE sale_id=?", (sid,))["status"], "cancelled")

    def test_delivered_order_keeps_the_same_day_limit(self):
        sid = self.delivery_sale()
        self.s.delivery_status(self.ctx, sid, "delivered")        # the goods are with the customer now
        self.to_yesterday(sid)
        with self.assertRaises(Forbidden) as e:
            self.s.void(self.ctx, sid, "العميل لغى الأوردر")
        self.assertEqual(e.exception.code, "void_too_late")

    def test_store_sale_keeps_the_same_day_limit(self):
        d = self.draft()
        self.done(d, [{"method": "cash", "amount": 4000}])
        self.to_yesterday(d["id"])
        with self.assertRaises(Forbidden):
            self.s.void(self.ctx, d["id"], "سبب تجربة")

    def test_return_of_an_order_still_out_is_refused(self):
        sid = self.delivery_sale()
        line = self.s.get(self.ctx, sid)["lines"][0]["id"]
        with self.assertRaises(Conflict) as e:
            self.s.return_items(self.ctx, sid, {line: 1}, refund_method="cash", reason="سبب تجربة")
        self.assertEqual(e.exception.code, "delivery_not_settled")

    def test_screen(self):
        js = Path("app/web/app.js").read_text(encoding="utf-8")
        self.assertIn('id="coGo"', js)
        self.assertIn("العميل لغى الأوردر", js)
        # the refund list is not shown for an order the courier still has
        self.assertIn('can("sales.return") && !courierPending ? `<div class="row mt"><label class="f">طريقة الاسترداد', js)
