"""Owner 05/12/2026 23:56: a delivery invoice paid in full without cash (InstaPay / card / credit) is
returned at once - the courier carries no money, so nothing waits for him - and the delivery closes itself
in the same transaction (the customer handing the goods back means the order arrived). A delivery that still
has cash with the courier stays refused, and its message names the exact steps. Synthetic data."""
import json
from pathlib import Path

from app.core.errors import Conflict
from app.sales import attachments as att
from tests.test_cashier_v2 import V2

PNG = b"\x89PNG\r\n\x1a\n" + b"cashless-delivery-return" * 4


class TestCashlessDeliveryReturn(V2):
    def delivery(self, payments, *, units=2, customer=None):
        sid = self.s.create(self.ctx, customer)
        d = self.s.add_line(self.ctx, sid, self.pan, units=units)
        d = self.s.set_details(self.ctx, sid, {"kind": "delivery",
                                               "delivery": {"address": "شارع تجربة", "phone": "0100", "fee": 1000}})
        return self.done(d, payments)

    def verify_transfer(self, sid):
        aid = att.attach(self.db, self.tmp, self.ctx, sid, PNG)["attachments"][-1]["id"]
        att.review(self.db, self.ctx, aid, True)

    def delivery_row(self, sid):
        return self.db.one("SELECT status, cash_due, settled_at, settled_by, delivered_at FROM sale_deliveries"
                           " WHERE sale_id=?", (sid,))

    # ---------------------------------------------------------------- the defect: money that never was cash
    def test_wallet_delivery_returns_at_once_and_closes_itself(self):
        r = self.delivery([{"method": "transfer", "amount": 5000, "channel_id": self.insta}])
        sid, line = r["id"], r["lines"][0]["id"]
        self.assertEqual((r["delivery"]["status"], r["delivery"]["cash_due"]), ("out", 0))
        self.verify_transfer(sid)
        out = self.s.return_items(self.ctx, sid, {line: 1}, refund_method="transfer",
                                  channel_id=self.insta, reason="العميل رجّع الصنف")
        self.assertEqual(out["refund"], 2000)
        d = self.delivery_row(sid)
        self.assertEqual((d["status"], d["settled_by"]), ("settled", self.ctx.user_id))
        self.assertIsNotNone(d["settled_at"])
        self.assertIsNotNone(d["delivered_at"])               # the goods came back: the order did arrive
        self.assertEqual(self.s.open_deliveries(self.ctx), [])
        self.assertEqual(self.cd.summary(self.ctx)["expected_cash"], 10000)   # no cash entered the drawer
        self.assertEqual(self.cd.summary(self.ctx)["with_courier"], 0)

    def test_card_delivery_too(self):
        r = self.delivery([{"method": "card", "amount": 5000, "channel_id": self.visa}])
        sid, line = r["id"], r["lines"][0]["id"]
        out = self.s.return_items(self.ctx, sid, {line: 2}, refund_method="card", reason="العميل رجّع الصنف")
        self.assertEqual(out["refund"], 4000)                 # the items; the delivery fee is not given back
        self.assertEqual(self.delivery_row(sid)["status"], "settled")
        self.assertEqual(self.s.open_deliveries(self.ctx), [])
        self.assertEqual(self.cd.summary(self.ctx)["expected_cash"], 10000)

    def test_credit_delivery_too(self):
        cust = self.s.create_customer(self.ctx, name="عميل تجربة", credit_limit=100000)
        r = self.delivery([{"method": "credit", "amount": 5000}], customer=cust)
        sid, line = r["id"], r["lines"][0]["id"]
        out = self.s.return_items(self.ctx, sid, {line: 2}, refund_method="credit", reason="العميل رجّع الصنف")
        self.assertEqual(out["refund"], 4000)
        self.assertEqual(self.delivery_row(sid)["status"], "settled")

    def test_the_screen_offers_the_refund_before_the_courier_settles(self):
        # the return screen reads refund_plan: it must not say «مااتسلمتش» for an invoice with no cash due
        r = self.delivery([{"method": "card", "amount": 5000, "channel_id": self.visa}])
        sale = self.s.get(self.ctx, r["id"])
        self.assertEqual(sale["refund_plan"]["mode"], "single")
        self.assertEqual(sale["refund_plan"]["method"], "card")
        self.assertEqual(self.s.refund_method_for(self.ctx, r["id"]), ("card", None))

    def test_a_second_return_finds_it_already_closed(self):
        r = self.delivery([{"method": "card", "amount": 5000, "channel_id": self.visa}])
        sid, line = r["id"], r["lines"][0]["id"]
        self.s.return_items(self.ctx, sid, {line: 1}, refund_method="card", reason="مرتجع أول")
        first = self.delivery_row(sid)["settled_at"]
        self.s.return_items(self.ctx, sid, {line: 1}, refund_method="card", reason="مرتجع تاني")
        self.assertEqual(self.delivery_row(sid)["settled_at"], first)          # closed once, not rewritten
        self.assertEqual(self.db.one("SELECT count(*) FROM sale_returns WHERE sale_id=?", (sid,))[0], 2)

    def test_the_self_close_is_in_the_audit_trail(self):
        r = self.delivery([{"method": "card", "amount": 5000, "channel_id": self.visa}])
        sid, line = r["id"], r["lines"][0]["id"]
        self.s.return_items(self.ctx, sid, {line: 1}, refund_method="card", reason="مرتجع تجربة")
        row = self.db.one("SELECT after_json FROM audit_log WHERE action='delivery.settled' AND entity_id=?", (sid,))
        a = json.loads(row["after_json"])
        self.assertEqual((a["status"], a["cash"], a["closed_by"]), ("settled", 0, "return"))

    def test_the_sale_joins_the_open_shift_when_it_had_none(self):
        # like «وصل المبلغ إلى الخزينة»: a card delivery sold with no shift still reaches one (review P1)
        self.cd.close(self.ctx, self.cd.summary(self.ctx)["expected_cash"], note="فكة ناقصة", float_ack=True)
        r = self.delivery([{"method": "card", "amount": 5000, "channel_id": self.visa}])
        sid, line = r["id"], r["lines"][0]["id"]
        self.assertIsNone(self.db.one("SELECT shift_id FROM sales WHERE id=?", (sid,))["shift_id"])
        self.s.delivery_status(self.ctx, sid, "delivered")       # the open waits for the check (owner 10/12)
        self.cd.open(self.ctx, 0)
        self.s.return_items(self.ctx, sid, {line: 1}, refund_method="card", reason="مرتجع تجربة")
        self.assertIsNotNone(self.db.one("SELECT shift_id FROM sales WHERE id=?", (sid,))["shift_id"])

    # ---------------------------------------------------------------- the cash the courier still holds
    def test_cash_with_the_courier_still_waits_and_the_message_names_the_steps(self):
        r = self.delivery([{"method": "cash", "amount": 5000}])
        sid, line = r["id"], r["lines"][0]["id"]
        with self.assertRaises(Conflict) as e:
            self.s.return_items(self.ctx, sid, {line: 1}, refund_method="cash", reason="مرتجع تجربة")
        self.assertEqual(e.exception.code, "delivery_not_settled")
        msg = str(e.exception)
        for part in ("شاشة البيع", "التوصيلات المفتوحة", "وصل المبلغ إلى الخزينة"):
            self.assertIn(part, msg)
        self.assertEqual(self.delivery_row(sid)["status"], "out")
        self.assertEqual(self.db.one("SELECT count(*) FROM sale_returns")[0], 0)
        plan = self.s.get(self.ctx, sid)["refund_plan"]
        self.assertEqual(plan["mode"], "blocked")
        self.assertIn("التوصيلات المفتوحة", plan["note"])
        self.assertIn("وصل المبلغ إلى الخزينة", plan["note"])

    def test_the_sale_screen_only_hides_the_return_when_the_courier_holds_cash(self):
        js = Path("app/web/app.js").read_text(encoding="utf-8")
        at = js.index("const courierPending =")
        line = js[at:js.index("\n", at)]
        self.assertIn("cash_due", line)
