"""Codex audit 4 (10/12/2026), P1-3: a cashier typed a 10% line discount while his limit allowed it; the owner
took the right away, and checkout still posted 10% off. Completion rechecked the fixed EGP discounts and the
invoice discount, never the line's own percentage.

Now every non-contract line percentage is rechecked at checkout against the limit in force, and a recorded
approval for that rate is what lets it through (a supervisor's PIN at the time the rate was typed). Synthetic
data only.
"""
import dataclasses
import unittest

from app.core import people
from app.core.errors import Forbidden
from app.core.permissions import PERMISSIONS
from app.inventory import service as inv
from tests.test_sales import SalesCase

PW = "Staff-Pass-2026"


class RevokedLineDiscountCase(SalesCase):
    def setUp(self):
        super().setUp()
        self.cashier_id = people.add_user(self.db, self.ctx, username="cash1", full_name="كاشير أول",
                                          password=PW, role_code="assistant")
        people.set_discount(self.db, self.ctx, self.cashier_id, 1000)      # 10% while he has the right
        self.cashier = self.login("cash1", PW)

    def draft(self, ctx=None, bp=1000):
        ctx = ctx or self.cashier
        sid = self.s.create(ctx)
        return sid, self.s.add_line(ctx, sid, self.pan, packs=1, discount_bp=bp)

    def test_a_line_percentage_withdrawn_before_checkout_is_refused(self):
        sid, d = self.draft()
        self.assertEqual(d["total"], 3800 - 380)          # 2 strips of the OLD batch at 38.00, 10% off
        people.set_discount(self.db, self.ctx, self.cashier_id, 0)         # the owner takes the right back
        cashier = self.login("cash1", PW)                                  # the till's next request: limit 0
        with self.assertRaises(Forbidden) as e:
            self.s.complete(cashier, sid, paid_cash=d["total"], safety_decisions=self.ack_all(sid))
        self.assertEqual(e.exception.code, "approval_required")
        self.assertEqual(e.exception.details["requested_bp"], 1000)
        self.assertEqual(e.exception.details["limit_bp"], 0)
        # nothing was posted: still a draft, stock untouched
        self.assertEqual(self.db.one("SELECT status FROM sales WHERE id=?", (sid,))["status"], "draft")
        st = inv.stock_for_item(self.db, self.ctx, self.pan)
        self.assertEqual({b["batch_no"]: b["qty"] for b in st["batches"]}, {"OLD": 3, "NEW": 10})

    def test_the_same_draft_posts_at_a_rate_the_limit_still_allows(self):
        sid, d = self.draft(bp=500)
        people.set_discount(self.db, self.ctx, self.cashier_id, 500)       # the limit now equals the rate
        cashier = self.login("cash1", PW)
        d = self.s.complete(cashier, sid, paid_cash=d["total"], safety_decisions=self.ack_all(sid))
        self.assertEqual(d["status"], "completed")

    def test_an_approval_recorded_for_that_rate_still_lets_it_through(self):
        people.set_discount(self.db, self.ctx, self.cashier_id, 0)
        cashier = self.login("cash1", PW)
        approved = dataclasses.replace(cashier, approver_id=self.ctx.user_id,
                                       approver_permissions=frozenset(PERMISSIONS), approver_discount_bp=10000)
        sid, d = self.draft(approved)
        row = self.db.one("SELECT discount_bp, discount_approved_by FROM sale_lines WHERE sale_id=?", (sid,))
        self.assertEqual((row["discount_bp"], row["discount_approved_by"]), (1000, self.ctx.user_id))
        # the approval sits on the line: checkout without a PIN in the request still posts it
        d = self.s.complete(cashier, sid, paid_cash=d["total"], safety_decisions=self.ack_all(sid))
        self.assertEqual(d["status"], "completed")


if __name__ == "__main__":
    unittest.main()
