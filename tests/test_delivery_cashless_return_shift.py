"""Owner 05/12/2026 P2: a delivery return paid by card or wallet closes the delivery itself, so the invoice's
card / wallet amount has to be counted on a shift - a shift report counts the sales that belong to it, and a
sale that belongs to no shift is counted nowhere. An invoice sold with no shift open therefore waits for one,
the same way «وصل المبلغ إلى الخزينة» refuses (delivery_status, service.py:1707-1710), and nothing is written
while it waits. Once a shift is open the same return goes through and the amount shows in that shift's report.
Synthetic data."""
from app.core.errors import Conflict
from app.inventory import service as inv
from app.sales import attachments as att
from app.sales import refunds
from app.sales import customers
from tests.test_cashier_v2 import V2

PNG = b"\x89PNG\r\n\x1a\n" + b"delivery-return-shift" * 4


class TestCashlessReturnNeedsAShift(V2):
    def delivery(self, payments, *, units=2, customer=None):
        sid = self.s.create(self.ctx, customer)
        self.s.add_line(self.ctx, sid, self.pan, units=units)
        d = self.s.set_details(self.ctx, sid, {"kind": "delivery",
                                               "delivery": {"address": "شارع تجربة", "phone": "0100", "fee": 1000}})
        return self.done(d, payments)

    def close_shift(self):
        self.cd.close(self.ctx, self.cd.summary(self.ctx)["expected_cash"], note="فكة ناقصة", float_ack=True)

    def verify_transfer(self, sid):
        aid = att.attach(self.db, self.tmp, self.ctx, sid, PNG)["attachments"][-1]["id"]
        att.review(self.db, self.ctx, aid, True)

    def delivery_row(self, sid):
        return self.db.one("SELECT status, cash_due, settled_at, settled_by FROM sale_deliveries WHERE sale_id=?",
                           (sid,))

    def shift_of(self, sid):
        return self.db.one("SELECT shift_id FROM sales WHERE id=?", (sid,))["shift_id"]

    def written(self, sid):
        """Everything a return would write, as one comparable tuple: the return rows, the returned units, the
        drawer movements, the stock, the audit trail, and the shift the sale ended up in."""
        return (self.db.one("SELECT count(*) c FROM sale_returns WHERE sale_id=?", (sid,))["c"],
                self.db.one("SELECT coalesce(sum(returned_qty),0) q FROM sale_allocations a"
                            " JOIN sale_lines l ON l.id=a.sale_line_id WHERE l.sale_id=?", (sid,))["q"],
                self.db.one("SELECT count(*) c FROM cash_movements")["c"],
                self.db.one("SELECT count(*) c FROM audit_log")["c"],
                inv.stock_for_item(self.db, self.ctx, self.pan)["total_qty"],
                self.shift_of(sid))

    # ---------------------------------------------------------------- the refusal, and that it writes nothing
    def test_a_card_return_with_no_shift_is_refused_and_writes_nothing(self):
        self.close_shift()
        r = self.delivery([{"method": "card", "amount": 5000, "channel_id": self.visa}])
        sid, line = r["id"], r["lines"][0]["id"]
        self.assertIsNone(self.shift_of(sid))                     # sold with no shift open: counted nowhere
        before = self.written(sid)
        with self.assertRaises(Conflict) as e:
            self.s.return_items(self.ctx, sid, {line: 1}, refund_method="card", reason="العميل رجّع الصنف")
        self.assertEqual(e.exception.code, "no_open_shift")        # the cash settlement path's own refusal
        # what the cashier has to do, on a word that survives the dictionary rewording every refusal sentence
        # («افتح شيفت…» today, «افتح الشيفت من شاشة «الشيفت»…» on the chain): never a full sentence
        self.assertIn("شيفت", str(e.exception))
        self.assertEqual(self.written(sid), before)                # no refund row, no unit, no movement, no audit
        d = self.delivery_row(sid)
        self.assertEqual((d["status"], d["settled_at"], d["settled_by"]), ("out", None, None))
        self.assertEqual(inv.verify_balances(self.db, self.ctx.org_id), [])
        self.assertEqual(len(self.s.open_deliveries(self.ctx)), 1)  # still with the courier, still open

    def test_a_wallet_and_a_credit_return_are_refused_the_same_way(self):
        cust = self.s.create_customer(self.ctx, name="عميل تجربة", credit_limit=100000)
        self.close_shift()
        for payments, method, channel in (([{"method": "transfer", "amount": 5000, "channel_id": self.insta}],
                                           "transfer", self.insta),
                                          ([{"method": "credit", "amount": 5000}], "credit", None)):
            with self.subTest(method=method):
                r = self.delivery(payments, customer=cust if method == "credit" else None)
                sid, line = r["id"], r["lines"][0]["id"]
                if method == "transfer":
                    self.verify_transfer(sid)
                balance = customers.profile(self.db, self.ctx, cust)["balance"]
                before = self.written(sid)
                with self.assertRaises(Conflict) as e:
                    self.s.return_items(self.ctx, sid, {line: 1}, refund_method=method, channel_id=channel,
                                        reason="العميل رجّع الصنف")
                self.assertEqual(e.exception.code, "no_open_shift")
                self.assertEqual(self.written(sid), before)
                self.assertEqual(self.delivery_row(sid)["status"], "out")
                # the customer's account did not move either: a debt cannot be reduced by a return that did not save
                self.assertEqual(customers.profile(self.db, self.ctx, cust)["balance"], balance)

    def test_the_screen_says_open_a_shift_first(self):
        self.close_shift()
        r = self.delivery([{"method": "card", "amount": 5000, "channel_id": self.visa}])
        plan = self.s.get(self.ctx, r["id"])["refund_plan"]
        self.assertEqual(plan["mode"], "blocked")
        self.assertIn("شيفت", plan["note"])                     # the shift, whatever the sentence around it
        self.assertNotEqual(plan["note"], refunds.DELIVERY_CASH_STEPS)   # not the courier's message
        with self.assertRaises(Conflict) as e:
            self.s.refund_method_for(self.ctx, r["id"])
        self.assertIn("شيفت", str(e.exception))
        # the open waits for the check (owner 10/12): the invoice is marked delivered first, as the cashier must,
        # and the shift opens on the next call. The refusal this test is about is the shift's, not the courier's.
        self.s.delivery_status(self.ctx, r["id"], "delivered")
        self.cd.open(self.ctx, 0)
        self.assertEqual(self.s.get(self.ctx, r["id"])["refund_plan"]["mode"], "single")

    def test_cash_with_the_courier_keeps_its_own_message(self):
        # the older refusal is not replaced: money still with the courier is about the courier, not the shift
        self.close_shift()
        r = self.delivery([{"method": "cash", "amount": 5000}])
        with self.assertRaises(Conflict) as e:
            self.s.return_items(self.ctx, r["id"], {r["lines"][0]["id"]: 1}, refund_method="cash", reason="مرتجع")
        self.assertEqual(e.exception.code, "delivery_not_settled")
        # the courier's own refusal is kept, not replaced by the shift one (compared to the note itself, so a
        # rewording of either sentence cannot make this pass by accident)
        self.assertNotEqual(self.s.get(self.ctx, r["id"])["refund_plan"]["note"], refunds.DELIVERY_SHIFT_NOTE)

    # ---------------------------------------------------------------- the money: the same return, shift open
    def test_once_a_shift_is_open_the_same_return_goes_through_and_the_report_shows_the_amount(self):
        self.close_shift()
        r = self.delivery([{"method": "card", "amount": 5000, "channel_id": self.visa}])
        sid, line = r["id"], r["lines"][0]["id"]
        with self.assertRaises(Conflict):
            self.s.return_items(self.ctx, sid, {line: 2}, refund_method="card", reason="العميل رجّع الصنف")
        self.s.delivery_status(self.ctx, sid, "delivered")   # the open waits for the check (owner 10/12)
        shift = self.cd.open(self.ctx, 0)             # opened after the sale, before the return: the counter order
        out = self.s.return_items(self.ctx, sid, {line: 2}, refund_method="card", reason="العميل رجّع الصنف")
        self.assertEqual(out["refund"], 4000)          # the items; the delivery fee is not given back
        self.assertEqual(self.delivery_row(sid)["status"], "settled")
        self.assertEqual(self.shift_of(sid), shift)    # the sale joined the shift the return closed it on
        rep = self.cd.report(self.ctx, shift)
        self.assertEqual(rep["sales_count"], 1)
        self.assertEqual(rep["sales_total"], 5000)
        self.assertEqual(rep["card_total"], 5000)      # the figure that used to reach no report at all
        self.assertEqual(rep["card_refunds"], 4000)
        self.assertEqual(rep["expected_cash"], 0)      # no cash moved: the drawer is untouched
        self.assertEqual(rep["returns_total"], 4000)    # and the money that went back is on the same report
        self.assertEqual(self.s.open_deliveries(self.ctx), [])

    def test_a_sale_that_already_has_a_shift_needs_no_new_one(self):
        # the other real order: the sale went through in the morning on the open shift, that shift is closed, and
        # the return arrives later with no shift open - the amount is already counted on that shift, so it passes
        r = self.delivery([{"method": "card", "amount": 5000, "channel_id": self.visa}])
        sid, line = r["id"], r["lines"][0]["id"]
        shift = self.shift_of(sid)
        self.assertIsNotNone(shift)
        self.close_shift()
        out = self.s.return_items(self.ctx, sid, {line: 2}, refund_method="card", reason="العميل رجّع الصنف")
        self.assertEqual(out["refund"], 4000)
        self.assertEqual(self.delivery_row(sid)["status"], "settled")
        rep = self.cd.report(self.ctx, shift)
        self.assertEqual((rep["sales_count"], rep["card_total"]), (1, 5000))
