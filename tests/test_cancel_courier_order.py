"""Owner 04/12/2026 02:39 (hub #35): «العميل لغى الأوردر». A delivery order the customer cancelled before it was
delivered (status «out»: the goods came back, no money came in) is cancelled on any day, through one confirmation;
nothing leaves the drawer. Every other sale keeps the same-day limit. Synthetic data."""
from pathlib import Path

import json

from app.core import accounts
from app.core.errors import Conflict, Forbidden
from tests.test_cashier_v2 import V2


class TestCancelCourierOrder(V2):
    def delivery_sale(self, payments=None, customer=None):
        d = self.s.add_line(self.ctx, self.s.create(self.ctx, customer), self.pan, units=2) if customer else self.draft()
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

    def test_card_and_cash_order_audit_says_what_goes_back(self):
        sid = self.delivery_sale([{"method": "cash", "amount": 2000}, {"method": "card", "amount": 3000, "channel_id": self.visa}])
        expected = self.cd.summary(self.ctx)["expected_cash"]
        self.to_yesterday(sid)
        self.s.void(self.ctx, sid, "العميل لغى الأوردر قبل ما يتسلّم")
        self.assertEqual(self.cd.summary(self.ctx)["expected_cash"], expected)
        a = json.loads(self.db.one("SELECT after_json FROM audit_log WHERE action='sale.void' AND entity_id=?", (sid,))["after_json"])
        self.assertTrue(a["courier_cancel"])
        self.assertEqual((a["delivery_status"], a["give_back_card"], a["give_back_transfer"]), ("out", 3000, 0))

    def test_credit_order_comes_off_the_customer_account(self):
        cust = self.s.create_customer(self.ctx, name="عميل آجل", credit_limit=100000)
        sid = self.delivery_sale([{"method": "cash", "amount": 2000}, {"method": "credit", "amount": 3000}], customer=cust)
        bal = lambda: self.db.one("SELECT coalesce(sum(amount),0) b FROM customer_ledger WHERE customer_id=?", (cust,))["b"]
        self.assertEqual(bal(), 3000)
        self.to_yesterday(sid)
        self.s.void(self.ctx, sid, "العميل لغى الأوردر قبل ما يتسلّم")
        self.assertEqual(bal(), 0)

    def test_without_void_permission_is_refused(self):
        sid = self.delivery_sale()
        accounts.add_user(self.db, self.ctx, username="asst", full_name="a", password="Assist-Pass-2026",
                          role_code="assistant")
        with self.assertRaises(Forbidden):
            self.s.void(self.login("asst", "Assist-Pass-2026"), sid, "العميل لغى الأوردر")

    def test_transfer_shows_only_what_arrived(self):
        sid = self.delivery_sale([{"method": "cash", "amount": 1000}, {"method": "transfer", "amount": 4000, "channel_id": self.insta}])
        self.assertIn("transfer_received", self.s.get(self.ctx, sid))
        js = Path("app/web/app.js").read_text(encoding="utf-8")
        self.assertIn("(s.paid_card || 0) + (s.transfer_received || 0)", js)
