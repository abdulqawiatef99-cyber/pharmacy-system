"""Owner 14/12/2026: the sale screen has to say that this invoice is a Hikma branch's, before any money is taken.

The claim bills the branch's account, so the branch is told on the invoice itself — not only while the hospital
store is open — and the payment starts on credit, because cash taken at the counter is left out of the claim.
Synthetic data only."""
import unittest
from pathlib import Path

from app.db import new_id
from app.reports import hikma_claim as hk
from tests.test_sales import SalesCase

ROOT = Path(__file__).resolve().parent.parent
JS = (ROOT / "app/web/app.js").read_text(encoding="utf-8")
EN = (ROOT / "app/web/i18n-en.js").read_text(encoding="utf-8")


class TestHikmaCustomerOnTheInvoice(SalesCase):
    def setUp(self):
        super().setUp()
        self.cust = new_id()
        with self.db.transaction():
            self.db.execute("INSERT INTO customers (id, org_id, name, credit_limit, notes) VALUES (?,?,?,?,?)",
                            (self.cust, self.ctx.org_id, "مستشفى تجربة شبين", 10_000_000, ""))
        hk.save_settings(self.db, self.ctx, "shibin", self.cust)

    def test_the_invoice_says_which_branch_it_is_even_with_the_hospital_store_closed(self):
        sid = self.s.create(self.ctx, self.cust)
        d = self.s.get(self.ctx, sid)
        self.assertEqual(d["hikma_branch"], "shibin")
        self.assertFalse(d.get("hospital_store_on"))          # the store feature is not what makes the notice

    def test_another_customer_carries_no_branch(self):
        other = new_id()
        with self.db.transaction():
            self.db.execute("INSERT INTO customers (id, org_id, name, credit_limit) VALUES (?,?,?,?)",
                            (other, self.ctx.org_id, "عميل عادي", 0))
        d = self.s.get(self.ctx, self.s.create(self.ctx, other))
        self.assertIsNone(d["hikma_branch"])


class TestTheSaleScreenSaysIt(unittest.TestCase):
    def test_the_notice_is_on_the_sale_screen(self):
        self.assertIn("عميل الحكمة (${s.hikma_branch === \"shibin\" ? \"شبين\" : \"ميت خلف\"})", JS)

    def test_choosing_the_customer_starts_the_payment_on_credit(self):
        block = JS[JS.index('$("#posCust").addEventListener("input"'):]
        block = block[:block.index('$("#custClear")')]
        # owner 15/12/2026: a delivery is no different — the branch's account pays for it, not the courier, so the
        # screen starts a Hikma delivery on credit too (Codex P1 on 803 asked for exactly this)
        self.assertIn('if (SALE.hikma_branch && !POS.split && POS.method === "cash") POS.method = "credit";', block)

    def test_the_notice_has_english(self):
        self.assertIn('"🏥 عميل الحكمة (0):', EN)


if __name__ == "__main__":
    unittest.main()
