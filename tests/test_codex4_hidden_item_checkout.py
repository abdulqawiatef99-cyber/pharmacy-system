"""Codex audit 4 (10/12/2026), P1-5: an item hidden after its line was scanned could still be sold. The hidden
right was checked when the line was added, never when the invoice posted.

Now every line's item is checked again inside the checkout transaction: a cashier without items.hidden is refused
(a supervisor's PIN still passes it, as it does when the line is added). Synthetic data only.
"""
import dataclasses
import unittest

from app.catalog import service as cat
from app.core import people
from app.core.errors import Forbidden
from app.core.permissions import PERMISSIONS
from app.inventory import service as inv
from tests.test_sales import SalesCase

PW = "Staff-Pass-2026"


class HiddenItemCheckoutCase(SalesCase):
    def setUp(self):
        super().setUp()
        self.cashier_id = people.add_user(self.db, self.ctx, username="cash2", full_name="كاشير ثاني",
                                          password=PW, role_code="assistant")
        self.cashier = self.login("cash2", PW)

    def hidden_draft(self):
        sid = self.s.create(self.cashier)
        d = self.s.add_line(self.cashier, sid, self.pan, packs=1)          # not hidden yet: the line goes on
        cat.update_item(self.db, self.ctx, self.pan, {"hidden": True})     # the owner hides it now
        return sid, d

    def test_a_line_of_an_item_hidden_after_it_was_added_is_refused_at_checkout(self):
        sid, d = self.hidden_draft()
        with self.assertRaises(Forbidden) as e:
            self.s.complete(self.cashier, sid, paid_cash=d["total"], safety_decisions=self.ack_all(sid))
        self.assertEqual(e.exception.code, "approval_required")
        self.assertEqual(e.exception.details["permission"], "items.hidden")
        # nothing was posted: still a draft, stock untouched
        self.assertEqual(self.db.one("SELECT status FROM sales WHERE id=?", (sid,))["status"], "draft")
        st = inv.stock_for_item(self.db, self.ctx, self.pan)
        self.assertEqual({b["batch_no"]: b["qty"] for b in st["batches"]}, {"OLD": 3, "NEW": 10})

    def test_an_approver_who_may_see_hidden_items_still_posts_it(self):
        sid, d = self.hidden_draft()
        approved = dataclasses.replace(self.cashier, approver_id=self.ctx.user_id,
                                       approver_permissions=frozenset(PERMISSIONS))
        d = self.s.complete(approved, sid, paid_cash=d["total"], safety_decisions=self.ack_all(sid))
        self.assertEqual(d["status"], "completed")


if __name__ == "__main__":
    unittest.main()
