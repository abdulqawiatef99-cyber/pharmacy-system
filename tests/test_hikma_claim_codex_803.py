"""Codex's findings on PR 803 (15/12/2026), each one a case that was wrong before this patch.

1. P1 — the reversal's cap was the whole earlier claim's total, not the returned invoice's own share: a claim
   carrying 38.00 (19.00 of it charged) and 19.00 had 34.77 taken off when the 38.00 invoice was returned whole.
2. P1 — what was paid at the counter was charged as still paid after the counter had handed money back: an invoice
   of 38.00 with 19.00 cash returned inside the period claimed nothing, while the account still owed 19.00.
3. P2 — `max(0, rounding)` threw a downward rounding away: an 18.60 invoice rounded to 18.50 and paid in full left
   10 piastres charged on the claim.
4. A Hikma branch's delivery invoice starts on credit, not cash: the branch's account pays for it, not the courier.

Synthetic data only.
"""
import unittest
from datetime import date
from pathlib import Path

from app.catalog import service as cat
from app.reports import hikma_claim as hk
from app.sales.service import local_day_bounds
from tests.test_money_wiring import WiringCase

OCT = ("2026-10-01", "2026-10-31")
NOV = ("2026-11-01", "2026-11-30")
ROOT = Path(__file__).resolve().parent.parent


def stamp(day: str, hour: int = 10) -> str:
    """A UTC stamp inside that Cairo day, at `hour` local."""
    lo, _ = local_day_bounds(date.fromisoformat(day))
    return lo.replace("T00:00:00.000000Z", f"T{hour:02d}:00:00.000000Z")


class ClaimCase(WiringCase):
    def setUp(self):
        super().setUp()
        self.cust = self.call("POST", "/api/customers", 201,
                              json={"name": "مستشفى تجربة شبين", "credit_limit": 10_000_000})["id"]
        hk.save_settings(self.db, self.ctx, "shibin", self.cust)
        # 19.00 a unit, so a two-unit invoice is the 38.00 of Codex's example
        self.a = cat.create_item(self.db, self.ctx, {"name_en": "Synthetic 1900", "pack_size": 1,
                                                     "public_price": 1900})
        self.stock(self.a, 40, "10")

    def sold(self, payments, units=1, day="2026-10-10", item=None, **extra):
        sid = self.draft(self.cust)
        self.line(sid, item or self.pan, units=units)
        s = self.complete(sid, payments, **extra)
        with self.db.transaction():
            self.db.execute("UPDATE sales SET completed_at=? WHERE id=?", (stamp(day), s["id"]))
        return s

    def refunded(self, sale, qty, method, day="2026-11-10"):
        r = self.call("POST", f"/api/sales/{sale['id']}/return",
                      json={"lines": {sale["lines"][0]["id"]: qty}, "refund_method": method,
                            "reason": "مرتجع تجربة"})
        rid = self.db.one("SELECT id FROM sale_returns WHERE sale_id=? ORDER BY created_at DESC LIMIT 1",
                          (sale["id"],))["id"]
        with self.db.transaction():
            self.db.execute("UPDATE sale_returns SET created_at=? WHERE id=?", (stamp(day), rid))
        return r

    def issued(self, period=OCT):
        c = hk.claim(self.db, self.ctx, "shibin", *period)
        hk.issue(self.db, self.ctx, "shibin", *period, expected=c["fingerprint"])
        return c


class TestTheReversalIsCappedPerInvoice(ClaimCase):
    def test_a_returned_invoice_takes_off_its_own_charged_share_not_the_whole_earlier_claim(self):
        a = self.sold([{"method": "cash", "amount": 1900}, {"method": "credit", "amount": 1900}], units=2,
                      item=self.a)
        self.sold([{"method": "credit", "amount": 1900}], units=1, item=self.a)   # a second invoice on the claim
        october = self.issued()
        self.refunded(a, 2, "original")                                     # the 38.00 invoice comes back whole
        nov = hk.claim(self.db, self.ctx, "shibin", *NOV)
        # 19.00 of the 38.00 was paid at the counter, so 19.00 was charged for it: that, and no more, is the cap
        self.assertGreater(nov["previous_returns"]["due"], 0)
        self.assertLessEqual(nov["previous_returns"]["due"], 1900,
                             f"the reversal took off the whole earlier claim ({october['due']}) instead of the "
                             f"returned invoice's own charged 19.00")


class TestMoneyHandedBackIsNotStillPaid(ClaimCase):
    def test_a_cash_refund_inside_the_period_is_no_longer_counted_as_paid_at_the_counter(self):
        a = self.sold([{"method": "cash", "amount": 1900}, {"method": "credit", "amount": 1900}],
                      units=2, day="2026-11-05", item=self.a)
        self.refunded(a, 1, "cash", day="2026-11-20")                       # 19.00 handed back at the counter
        nov = hk.claim(self.db, self.ctx, "shibin", *NOV)
        # the returned half is off the claim's value (19.00 left), and the 19.00 the counter gave back is not paid
        self.assertEqual(nov["pharmacy"]["value"], 1900)
        self.assertEqual(nov["account"]["debit"], 1900)                     # the account still owes it
        self.assertGreater(nov["due"], 0)


class TestTheRoundingKeepsItsSign(ClaimCase):
    def test_an_invoice_rounded_down_and_paid_leaves_no_piastres_on_the_claim(self):
        item = cat.create_item(self.db, self.ctx, {"name_en": "Synthetic 1840", "pack_size": 1,
                                                   "public_price": 1840})
        self.stock(item, 5, "10")
        sale = self.sold([{"method": "cash", "amount": 1800}], units=1, item=item, day="2026-11-05",
                         manual_rounding=-40)
        rounding = self.db.one("SELECT coalesce(rounding,0) r FROM sales WHERE id=?", (sale["id"],))["r"]
        self.assertEqual(rounding, -40)                                     # 18.40 rounded down to 18.00
        nov = hk.claim(self.db, self.ctx, "shibin", *NOV)
        self.assertEqual((nov["pharmacy"]["value"], nov["due"], nov["total"]), (0, 0, 0))


class TestAHikmaDeliveryStartsOnCredit(ClaimCase):
    def test_the_screen_does_not_start_a_hikma_delivery_on_cash(self):
        js = (ROOT / "app/web/app.js").read_text(encoding="utf-8")
        rule = [ln for ln in js.splitlines() if 'POS.method = "credit"' in ln]
        self.assertEqual(len(rule), 1)
        self.assertNotIn('kind !== "delivery"', rule[0],
                         "a Hikma delivery is still excluded from the credit default")

    def test_a_credit_delivery_carries_no_courier_cash(self):
        sid = self.draft(self.cust)
        self.line(sid, self.pan, units=2)
        self.call("PATCH", f"/api/sales/{sid}", json={"kind": "delivery", "delivery": {"phone": "0100"}})
        self.complete(sid, [{"method": "credit", "amount": 4000}])
        row = self.db.one("SELECT cash_due FROM sale_deliveries WHERE sale_id=?", (sid,))
        self.assertEqual(row["cash_due"], 0)          # the branch's account pays: nothing with the courier


if __name__ == "__main__":
    unittest.main()
