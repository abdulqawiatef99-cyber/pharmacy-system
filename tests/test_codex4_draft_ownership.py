"""Codex audit 4 (10/12/2026), P1-4: sales.return_others is the right to return an invoice someone else sold. It
was also opening that cashier's OPEN draft: with a known draft id, a staff member holding it could edit and even
post the other person's open invoice, because the write path used the view check.

Now an open invoice is changed by its own seller, or by someone with sales.totals (a supervisor taking the till
over, with his PIN where the screen asks for one). sales.return_others stays on the return flow only. Synthetic
data only.
"""
import unittest

from app.core import people
from app.core.errors import Forbidden
from tests.test_sales import SalesCase

PW = "Staff-Pass-2026"


class DraftOwnershipCase(SalesCase):
    def setUp(self):
        super().setUp()
        self.cashier_id = people.add_user(self.db, self.ctx, username="cash3", full_name="كاشير ثالث",
                                          password=PW, role_code="assistant")
        self.cashier = self.login("cash3", PW)
        self.other_id = people.add_user(self.db, self.ctx, username="ret3", full_name="موظف مرتجع",
                                        password=PW, role_code="assistant")
        people.set_exception(self.db, self.ctx, self.other_id, "sales.return_others", "grant")
        self.other = self.login("ret3", PW)
        self.sid = self.s.create(self.cashier)
        self.draft = self.s.add_line(self.cashier, self.sid, self.pan, packs=1)
        self.line_id = self.draft["lines"][0]["id"]

    def assert_refused(self, call, *args, **kwargs):
        with self.assertRaises(Forbidden) as e:
            call(*args, **kwargs)
        self.assertEqual(e.exception.code, "approval_required")
        self.assertEqual(e.exception.details["permission"], "sales.totals")
        return e.exception

    def test_sales_return_others_no_longer_opens_another_cashiers_draft(self):
        self.assert_refused(self.s.add_line, self.other, self.sid, self.pan, units=1)
        self.assert_refused(self.s.update_line, self.other, self.sid, self.line_id, qty_base=1)
        self.assert_refused(self.s.remove_line, self.other, self.sid, self.line_id)
        self.assert_refused(self.s.set_invoice_discount, self.other, self.sid, bp=100)
        self.assert_refused(self.s.set_details, self.other, self.sid, {"kind": "delivery"})
        self.assert_refused(self.s.complete, self.other, self.sid, paid_cash=self.draft["total"],
                            safety_decisions=self.ack_all(self.sid))
        # the draft is untouched and still the seller's
        d = self.s.get(self.cashier, self.sid)
        self.assertEqual((d["status"], d["created_by"]), ("draft", self.cashier_id))
        self.assertEqual([(l["id"], l["qty_base"]) for l in d["lines"]], [(self.line_id, 2)])

    def test_the_seller_still_runs_his_own_draft(self):
        d = self.s.update_line(self.cashier, self.sid, self.line_id, discount_bp=0, qty_base=1)
        self.assertEqual(d["lines"][0]["qty_base"], 1)
        d = self.s.complete(self.cashier, self.sid, paid_cash=d["total"],
                            safety_decisions=self.ack_all(self.sid))
        self.assertEqual(d["status"], "completed")

    def test_a_supervisor_with_sales_totals_can_still_take_the_till_over(self):
        d = self.s.update_line(self.ctx, self.sid, self.line_id, qty_base=1)     # the owner
        self.assertEqual(d["lines"][0]["qty_base"], 1)
        d = self.s.complete(self.ctx, self.sid, paid_cash=d["total"], safety_decisions=self.ack_all(self.sid))
        self.assertEqual(d["status"], "completed")

    def test_sales_return_others_still_returns_someone_elses_completed_invoice(self):
        d = self.s.complete(self.cashier, self.sid, paid_cash=self.draft["total"],
                            safety_decisions=self.ack_all(self.sid))
        self.assertEqual(d["status"], "completed")
        # the same person still reads it and returns it, as the return flow needs
        seen = self.s.get(self.other, self.sid)
        self.assertEqual(seen["status"], "completed")
        r = self.s.return_items(self.other, self.sid, {self.line_id: 1}, refund_method="cash",
                                reason="مرتجع تجربة")
        self.assertEqual(r["refund"], 1900)              # one strip at the OLD batch's 19.00


if __name__ == "__main__":
    unittest.main()
