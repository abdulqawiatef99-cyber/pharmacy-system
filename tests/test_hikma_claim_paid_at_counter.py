"""Owner 14/12/2026 (Telegram, 6:47 PM): «صورة فاتورة الحكمة فين طريقة الدفع؟ الفاتورة دي غالباً تبوظلنا المطالبة».

The claim bills the branch's account. An invoice paid at the counter was already paid, and it was charged in the
claim as well, so the hospital was asked for the same money twice — a cash invoice of 57.00 made the claim 52.15
and the account 0, with the screen only printing «التطابق 0%». Now the claim charges what is still owed on each
invoice paid in full: a cash invoice is out of the claim, and the period's invoices are listed with how each was
paid. A half-paid invoice is still charged whole, as before, and the claim names it so it is checked by hand: its
own change (the reversal of a part-paid invoice) is a separate pull request. Synthetic data only.
"""
import unittest
from dataclasses import replace
from pathlib import Path

from app.db import new_id
from app.reports import hikma_claim as hk
from tests.helpers import today
from tests.test_owner_plan_priority_1_2 import PlanCase
from tests.test_sales import SalesCase


class TestClaimPaidAtCounter(SalesCase):
    def setUp(self):
        super().setUp()
        self.cust = new_id()
        with self.db.transaction():
            self.db.execute("INSERT INTO customers (id, org_id, name, credit_limit, notes) VALUES (?,?,?,?,?)",
                            (self.cust, self.ctx.org_id, "مستشفى تجربة شبين", 10_000_000, "كود إي ستوك: 50"))

    def sell(self, units, cash=0, credit=None):
        sid = self.s.create(self.ctx, self.cust)
        d = self.s.add_line(self.ctx, sid, self.pan, units=units)
        if credit is None:
            credit = d["total"] - cash
        return self.s.complete(self.ctx, sid, paid_cash=cash, on_credit=credit, safety_decisions=self.ack_all(sid))

    def test_a_cash_invoice_is_not_charged_and_the_account_matches(self):
        d = self.sell(3, cash=5700)
        r = hk.claim(self.db, self.ctx, "shibin", today(), today())
        self.assertEqual((r["pharmacy"]["value"], r["pharmacy"]["cost"], r["due"], r["total"]), (0, 0, 0, 0))
        self.assertEqual(r["paid_at_counter"], 5700)
        self.assertEqual(r["account"]["matched_bp"], 10000)          # the two sides now describe the same money
        self.assertEqual([(i["sale_no"], i["paid"], i["tender"]) for i in r["invoices_list"]],
                         [(d["sale_no"], 5700, "نقدي")])
        self.assertEqual(r["invoices"], 1)                           # the invoice is still in the period's count

    def test_a_half_paid_invoice_is_still_charged_whole_and_is_named(self):
        self.sell(3, cash=2000)                                      # 57.00, 20.00 at the counter, 37.00 on account
        r = hk.claim(self.db, self.ctx, "shibin", today(), today())
        ph = r["pharmacy"]
        self.assertEqual((ph["value"], ph["cost"]), (5700, 4731))    # unchanged: exactly what a credit invoice reads
        self.assertEqual(r["paid_at_counter"], 0)                    # nothing was left out of the claim
        self.assertEqual(r["part_paid_at_counter"], 2000)            # and the screen is told what to check by hand
        self.assertEqual([(i["paid"], i["settled"]) for i in r["invoices_list"]], [(2000, False)])

    def test_a_cash_invoice_beside_a_credit_one_takes_only_itself_out(self):
        self.sell(3, cash=5700)
        owed = self.sell(3)                                          # the second invoice, all of it on the account
        r = hk.claim(self.db, self.ctx, "shibin", today(), today())
        self.assertEqual(r["pharmacy"]["value"], owed["total"])
        self.assertEqual(r["pharmacy"]["value"], r["account"]["net"])   # the claim asks for what the account owes
        self.assertEqual((r["paid_at_counter"], r["part_paid_at_counter"]), (5700, 0))
        self.assertEqual(sorted(i["settled"] for i in r["invoices_list"]), [False, True])

    def test_a_credit_invoice_is_unchanged(self):
        self.sell(3)
        r = hk.claim(self.db, self.ctx, "shibin", today(), today())
        self.assertEqual((r["pharmacy"]["value"], r["pharmacy"]["cost"]), (5700, 4731))
        self.assertEqual(r["paid_at_counter"], 0)
        self.assertEqual(r["invoices_list"][0]["paid"], 0)
        self.assertEqual(r["invoices_list"][0]["tender"], "")

    def test_issuing_a_period_with_a_cash_invoice_saves_the_reduced_total(self):
        self.sell(3, cash=5700)
        r = hk.claim(self.db, self.ctx, "shibin", "2026-01-01", "2026-01-31")
        saved = hk.issue(self.db, self.ctx, "shibin", "2026-01-01", "2026-01-31", expected=r["fingerprint"])
        self.assertEqual(saved["saved"]["total"], 0)

    def test_a_return_of_a_cash_invoice_reverses_nothing(self):
        d = self.sell(2, cash=3800)
        lid = d["lines"][0]["id"]
        self.s.return_items(self.ctx, d["id"], {lid: 1}, refund_method="cash", reason="test")
        with self.db.transaction():                                   # the invoice belongs to an earlier period
            self.db.execute("UPDATE sales SET completed_at='2026-01-05T10:00:00.000000Z' WHERE id=?", (d["id"],))
        r = hk.claim(self.db, self.ctx, "shibin", "2026-01-01", "2026-01-31")
        hk.issue(self.db, self.ctx, "shibin", "2026-01-01", "2026-01-31", expected=r["fingerprint"])
        nxt = hk.claim(self.db, self.ctx, "shibin", today(), today())
        self.assertEqual(nxt["previous_returns"]["due"], 0)           # it was never charged, so nothing to reverse
        self.assertEqual(nxt["previous_returns"]["rows"], [])

    def test_a_payment_the_hospital_made_in_the_period_is_shown(self):
        self.sell(3)
        self.s.customer_payment(self.ctx, self.cust, 1000, "تحويل بنكي", method="cash")
        r = hk.claim(self.db, self.ctx, "shibin", today(), today())
        self.assertEqual([p["amount"] for p in r["payments"]], [1000])
        self.assertIn("تحويل بنكي", r["payments"][0]["note"])

    def test_the_cashier_keeps_his_rights(self):
        from app.core.errors import Forbidden
        with self.assertRaises(Forbidden):
            hk.claim(self.db, replace(self.ctx, permissions=self.ctx.permissions - {"costs.read"}),
                     "shibin", today(), today())


class TestClaimScreen(unittest.TestCase):
    """The screen side: the claim lists the period's invoices with the way each was paid (read as text, like the
    other screen tests)."""
    JS = (Path(__file__).resolve().parent.parent / "app/web/app.js").read_text(encoding="utf-8")
    EN = (Path(__file__).resolve().parent.parent / "app/web/i18n-en.js").read_text(encoding="utf-8")

    def test_the_claim_screen_lists_the_invoices_and_how_each_was_paid(self):
        block = self.JS[self.JS.index("async function viewHikmaClaim"):]
        block = block[:block.index("\n}\n")]
        self.assertIn("فواتير الفترة (${R.invoices_list.length}) وطريقة دفعها", block)
        self.assertIn("i.tender", block)
        self.assertIn("R.paid_at_counter", block)                  # the warning that some money was paid at the till
        self.assertIn("R.part_paid_at_counter", block)             # and the one for an invoice paid only in part
        self.assertIn("i.settled", block)
        # the red row is the invoice that needs a look (paid in part), never the one that is simply settled
        self.assertIn('i.paid && !i.settled ? "has-err" : ""', block)
        self.assertNotIn('i.paid ? "has-err"', block)
        self.assertIn("R.payments.map(", block)                    # what the hospital paid in the period

    def test_the_labels_have_english(self):
        for ar in ("اتدفع عند الكاشير", "فواتير الفترة (0) وطريقة دفعها", "تحصيلات من المستشفى في الفترة: 0"):
            self.assertIn(f'"{ar}":', self.EN)


class TestClaimAPI(PlanCase):
    def test_the_screen_gets_the_invoice_list_and_the_payments(self):
        cust = self.call("POST", "/api/customers", 201, json={"name": "مستشفى تجربة"})["id"]
        self.call("PUT", "/api/settings/hikma-claim", json={"branch": "shibin", "customer_id": cust})
        r = self.call("GET", f"/api/reports/hikma-claim?branch=shibin&from={self.today}&to={self.today}")
        self.assertEqual((r["invoices_list"], r["paid_at_counter"], r["part_paid_at_counter"], r["payments"]),
                         ([], 0, 0, []))


if __name__ == "__main__":
    unittest.main()
