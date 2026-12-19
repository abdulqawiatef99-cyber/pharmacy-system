"""M-039 (review full-2026-12-04): the purchase price, the discount and the net cost stay the owner's (decision
F1, 17/11). Whoever enters invoices still sees a draft's prices; an approved invoice shows them only with
costs.read, and the supplier account hides its invoice totals without suppliers.pay."""
from datetime import timedelta

from app import config
from app.catalog import service as cat
from app.core import people
from app.core.errors import Forbidden
from app.procurement import suppliers as sup
from app.purchasing.service import Purchasing
from tests.test_cashier_acceptance import Base, T

PW = "Staff-Pass-2026"


class TestPurchaseCostHidden(Base):
    def setUp(self):
        super().setUp()
        self.p = Purchasing(self.db, config.load())
        self.sid = cat.create_supplier(self.db, self.ctx, name="مورد تجربة")
        self.inv = self.p.create_manual(self.ctx, supplier_id=self.sid)
        self.p.update_header(self.ctx, self.inv, {"invoice_no": "F1"}, self.p.get(self.ctx, self.inv)["invoice"]["version"])
        self.p.add_line(self.ctx, self.inv, {"item_id": self.pan, "qty": 5, "public_price": 4000, "discount_bp": 2500,
                                             "expiry_date": (T + timedelta(days=500)).isoformat()},
                        self.p.get(self.ctx, self.inv)["invoice"]["version"])
        people.add_user(self.db, self.ctx, username="assistant", full_name="Assistant", password=PW, role_code="assistant")
        self.a = self.login("assistant", PW)

    def _approve(self):
        self.p.approve(self.ctx, self.inv, self.p.get(self.ctx, self.inv)["invoice"]["version"])

    def test_a_draft_keeps_its_prices_for_whoever_enters_it(self):
        line = self.p.get(self.a, self.inv)["lines"][0]
        self.assertEqual(line["unit_net_price"], 3000)          # the entry screen is where the price is typed

    def test_an_approved_invoice_hides_the_price_from_a_non_owner(self):
        self._approve()
        got = self.p.get(self.a, self.inv)
        self.assertNotIn("unit_net_price", got["lines"][0])
        self.assertNotIn("discount_bp", got["lines"][0])
        self.assertNotIn("computed_total", got["invoice"])
        self.assertNotIn("declared_total", got["invoice"])
        self.assertNotIn("pay_amount", got["invoice"])             # the raw column of the hidden «pay»
        # full review 15/12, N6: an issue's figures are the same price (tests/test_approved_purchase_issues_cost.py)
        self.assertFalse([i for i in got["issues"] + got["invoice"]["acknowledged_issues"] if "details" in i])
        self.assertEqual(self.p.get(self.ctx, self.inv)["lines"][0]["unit_net_price"], 3000)   # the owner still sees it

    def test_the_supplier_account_hides_the_invoice_totals_without_money_permission(self):
        self._approve()
        inv = sup.account(self.db, self.a, self.sid)["invoices"][0]
        self.assertNotIn("computed_total", inv)
        self.assertNotIn("declared_total", inv)
        self.assertIn("computed_total", sup.account(self.db, self.ctx, self.sid)["invoices"][0])

    # ---- re-cut after the reviewer's finding: the list, its totals and the last-discount suggestion are the
    # same money as the invoice screen, so they are gated the same way
    def test_the_purchases_list_hides_the_invoice_totals_from_a_non_owner(self):
        self._approve()
        row = [r for r in self.p.list(self.a) if r["id"] == self.inv][0]
        self.assertNotIn("declared_total", row)
        self.assertNotIn("computed_total", row)
        self.assertEqual(row["status"], "approved")                 # the list itself still works
        owner_row = [r for r in self.p.list(self.ctx) if r["id"] == self.inv][0]
        self.assertEqual(owner_row["computed_total"], 15000)
        self.assertIn("declared_total", owner_row)

    def test_the_period_totals_hide_the_money_from_a_non_owner(self):
        self._approve()
        got = self.p.list_with_totals(self.a)
        self.assertNotIn("approved_total", got["totals"])
        self.assertEqual((got["totals"]["count"], got["totals"]["approved_count"]), (1, 1))
        owner = self.p.list_with_totals(self.ctx)
        self.assertEqual(owner["totals"]["approved_total"], 15000)

    def test_last_supplier_discount_is_refused_without_costs_read(self):
        self._approve()                                   # an approved invoice for this supplier and item
        other = self.p.create_manual(self.ctx, supplier_id=self.sid)
        self.p.update_header(self.ctx, other, {"invoice_no": "F2"},
                             self.p.get(self.ctx, other)["invoice"]["version"])
        self.assertEqual(self.p.last_supplier_discount(self.ctx, other, self.pan)["discount_bp"], 2500)
        with self.assertRaises(Forbidden):
            self.p.last_supplier_discount(self.a, other, self.pan)
