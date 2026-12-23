"""A contract's claim over the old program's invoices that had a discount on the whole invoice (invented data).

E-Stock writes such a discount in the invoice's head and leaves the lines as they were before it. The claim added the lines up:
an invoice of two boxes at 100.00 with 10% off, 180.00 on the customer's account, was claimed at 200.00. A line of the program's
own invoice carries its share of the invoice's discount in the claim, and so does this one now."""
from decimal import Decimal

from app.sales import contracts
from tests import test_old_invoice_discount as old
from tests.test_estock_db_import import Base


class TestTheClaim(Base):
    move, off, take = (vars(old.TestAnInvoicesOwnDiscount)[k] for k in ("move", "off", "take"))

    def setUp(self):
        super().setUp()
        self.kid = None

    def claimed(self):
        """{invoice: its lines' sale}, and the claim's total."""
        if not self.kid:
            cust = self.db.one("SELECT id FROM customers WHERE name='أحمد تجربة'")["id"]
            self.kid = contracts.save(self.db, self.ctx, {"name": "جهة تجربة"})[0]["id"]
            contracts.link_customer(self.db, self.ctx, cust, self.kid)
        r = contracts.claim(self.db, self.ctx, self.kid, "2026-11-01", "2026-11-30")
        out = {}
        for x in r["lines"]:
            out.setdefault(x["invoice"], []).append(x["sale"])
        total = sum(Decimal(s["sale"]) for c in r["totals"].values() for s in c["stores"].values())
        self.assertEqual(total, sum(Decimal(v) for vs in out.values() for v in vs))
        return out

    def test_the_claim_asks_for_what_was_charged(self):
        self.move((self.off("10.0000", "180.0000"), ("100.0000", "100.0000")),
                  (self.off("0.0000", "185.0000", total_disc_money="15.0000"), ("120.0000", "80.0000")))
        self.assertEqual(self.claimed(), {"1": ["90.00", "90.00"], "2": ["111.00", "74.00"]})

    def test_what_came_back_comes_off_at_what_was_paid_for_it(self):
        """One box given back in the program for 90.00: the other one is left, at 90.00."""
        self.move((self.off("10.0000", "180.0000"), ("100.0000", "100.0000")))
        self.assertEqual(self.take(1, 1), 9000)
        self.assertEqual(self.claimed(), {"1": ["90.00"]})

    def test_an_invoice_without_one_and_lines_that_carry_it_already_are_as_before(self):
        self.move(({}, ("100.0000", "33.3333")), (self.off("10.0000", "180.0000", total_bill="200.0000"), ("90.0000", "90.0000")))
        self.assertEqual(self.claimed(), {"1": ["100.00", "33.33"], "2": ["90.00", "90.00"]})
