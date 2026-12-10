"""Codex audit 4 (10/12/2026), the P1-4 side hole on contract tickets: the hospital / company ticket on a contract
sale is written on the invoice, but the open-invoice branch only checked who may OPEN it, so a staff member holding
sales.return_others could write a ticket name on another cashier's draft.

The ticket now takes the same ownership check as every other draft change (`_may_edit`). Synthetic data only.
"""
import unittest

from app.core import people
from app.core.errors import Forbidden
from app.sales import contracts as k
from tests.test_contract_tickets import _TicketBase

PW = "Staff-Pass-2026"


class TicketWriteCase(_TicketBase):
    def setUp(self):
        super().setUp()
        self.other_id = people.add_user(self.db, self.ctx, username="ret5", full_name="موظف تيكت",
                                        password=PW, role_code="assistant")
        people.set_exception(self.db, self.ctx, self.other_id, "sales.return_others", "grant")
        self.other = self.login("ret5", PW)

    def test_writing_the_ticket_on_another_cashiers_draft_needs_sales_totals(self):
        sid = self.sale(self.cust)
        with self.assertRaises(Forbidden) as e:
            k.set_ticket(self.db, self.other, sid, {"name": "مستشفى الحكمة"})
        self.assertEqual(e.exception.code, "approval_required")
        self.assertEqual(e.exception.details["permission"], "sales.totals")
        self.assertIsNone(self.db.one("SELECT ticket_name FROM sales WHERE id=?", (sid,))["ticket_name"])

    def test_the_seller_and_a_supervisor_still_write_it(self):
        sid = self.sale(self.cust)
        self.assertEqual(k.set_ticket(self.db, self.a, sid, {"name": "مستشفى الحكمة"})["ticket_name"],
                         "مستشفى الحكمة")
        self.assertEqual(k.set_ticket(self.db, self.ctx, sid, {"number": "T-5"})["ticket_no"], "T-5")


if __name__ == "__main__":
    unittest.main()
