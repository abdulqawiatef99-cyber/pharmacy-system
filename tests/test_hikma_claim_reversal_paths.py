"""The reversal paths of an earlier claim's invoice, one by one (Codex P1 on 803, 15/12/2026).

The rule: a return, a void or a refund reverses what the earlier claim charged for that invoice, and nothing more.
The reversal is the difference between the invoice's own share of that claim before the event and after it — so money
the counter handed back is not still counted as paid, and a half returned for cash takes nothing off a claim that
charged the other half.

The item is 19.00 a unit at 15.76 cost, so a two-unit invoice charged for one unit (19.00) carries 17.38 on the
claim — the numbers of Codex's example. Synthetic data only.
"""
from datetime import date

from app.catalog import service as cat
from app.reports import hikma_claim as hk
from app.sales.service import local_day_bounds
from tests.test_money_wiring import WiringCase

OCT = ("2026-10-01", "2026-10-31")
NOV = ("2026-11-01", "2026-11-30")


def stamp(day: str, hour: int = 10) -> str:
    lo, _ = local_day_bounds(date.fromisoformat(day))
    return lo.replace("T00:00:00.000000Z", f"T{hour:02d}:00:00.000000Z")


class ClaimCase(WiringCase):
    def setUp(self):
        super().setUp()
        self.cust = self.call("POST", "/api/customers", 201,
                              json={"name": "مستشفى تجربة شبين", "credit_limit": 10_000_000})["id"]
        hk.save_settings(self.db, self.ctx, "shibin", self.cust)
        self.item = cat.create_item(self.db, self.ctx, {"name_en": "Synthetic 1900", "pack_size": 1,
                                                        "public_price": 1900})
        self.stock(self.item, 60, "15.76")

    def sold(self, payments, units=1, day="2026-10-10", **extra):
        sid = self.draft(self.cust)
        self.line(sid, self.item, units=units)
        s = self.complete(sid, payments, **extra)
        if day:
            with self.db.transaction():
                self.db.execute("UPDATE sales SET completed_at=? WHERE id=?", (stamp(day), s["id"]))
        return s

    def refunded(self, sale, qty, method, day="2026-11-10"):
        r = self.call("POST", f"/api/sales/{sale['id']}/return",
                      json={"lines": {sale["lines"][0]["id"]: qty}, "refund_method": method, "reason": "مرتجع تجربة"})
        rid = self.db.one("SELECT id FROM sale_returns WHERE sale_id=? ORDER BY created_at DESC LIMIT 1",
                          (sale["id"],))["id"]
        with self.db.transaction():
            self.db.execute("UPDATE sale_returns SET created_at=? WHERE id=?", (stamp(day), rid))
        return r

    def issued(self, period=OCT):
        c = hk.claim(self.db, self.ctx, "shibin", *period)
        hk.issue(self.db, self.ctx, "shibin", *period, expected=c["fingerprint"])
        # the claim was issued at the end of its own period, the way the pharmacy issues them: the reversal is measured
        # against when it was issued, so a period issued today against an October period would refuse its own order
        with self.db.transaction():
            self.db.execute("UPDATE hikma_claims SET created_at=?, updated_at=? WHERE branch='shibin'",
                            (stamp(period[1], 23), stamp(period[1], 23)))
        return c

    def november(self):
        return hk.claim(self.db, self.ctx, "shibin", *NOV)


class TestAHalfReturnedForCashTakesNothingOffTheClaim(ClaimCase):
    """Codex's own example: 38.00 (19.00 cash + 19.00 credit), 17.38 charged, half back for 19.00 cash."""

    def test_the_account_still_owes_the_other_half_and_the_claim_does_not_drop(self):
        a = self.sold([{"method": "cash", "amount": 1900}, {"method": "credit", "amount": 1900}], units=2)
        october = self.issued()
        self.assertEqual(october["due"], 1738)                 # 19.00 charged, its half margin 1.62: 17.38
        self.refunded(a, 1, "cash")                            # half the goods, 19.00 handed back at the counter
        nov = self.november()
        self.assertEqual(nov["previous_returns"]["due"], 0)    # nothing came off: the hospital owes what it owed
        self.assertEqual(nov["account"]["debit"], 0)           # the returned half was cash, not a credit on the account
        self.assertEqual(nov["previous_returns"]["value"], 1900)   # the return is still listed, at its own value


class TestAReturnToTheAccountComesOffTheClaim(ClaimCase):
    def test_the_whole_share_comes_off_because_the_account_dropped_with_it(self):
        a = self.sold([{"method": "cash", "amount": 1900}, {"method": "credit", "amount": 1900}], units=2)
        self.issued()
        self.refunded(a, 1, "credit")                          # the half goes back on the hospital's account
        nov = self.november()
        # the half came off the account, so the account owes nothing for this invoice and the claim charges nothing:
        # what was charged (17.38) comes off whole — the goods kept are covered by the 19.00 paid at the counter
        self.assertEqual(nov["previous_returns"]["due"], 1738)
        self.assertEqual(self.call("GET", f"/api/customers/{self.cust}")["balance"], 0)   # the account dropped with it


class TestAVoidTakesOffTheWholeInvoice(ClaimCase):
    def test_the_whole_share_of_that_invoice_comes_off(self):
        a = self.sold([{"method": "credit", "amount": 1900}], units=1, day="2026-10-10")
        october = self.issued()
        self.assertEqual(october["due"], 1738)                 # October charged it, before the void
        # a void is allowed on the invoice's own day only, and this one lands a month later: the row is written the way
        # the void writes it (status and its moment), which is all the claim reads
        with self.db.transaction():
            self.db.execute("UPDATE sales SET status='voided', voided_at=? WHERE id=?",
                            (stamp("2026-11-12"), a["id"]))
        nov = self.november()
        self.assertEqual(nov["previous_returns"]["due"], 1738)  # exactly what October charged for it, and no more


class TestTwoPartialReturnsOnOneInvoice(ClaimCase):
    def test_the_two_returns_together_take_off_the_invoice_share_and_no_more(self):
        a = self.sold([{"method": "credit", "amount": 3800}], units=2)
        october = self.issued()
        self.assertEqual(october["due"], 3476)                 # 38.00 charged, half margin 3.24
        self.refunded(a, 1, "credit", day="2026-11-08")
        self.refunded(a, 1, "credit", day="2026-11-20")
        nov = self.november()
        self.assertEqual(nov["previous_returns"]["due"], 3476)  # the two halves, never more than the invoice



class TestACashRefundIsNeverMoreThanTheCounterTook(ClaimCase):
    """The path the model has to be right about does not exist: the counter refuses to hand back cash for a part of
    the invoice that was never paid in cash. So a refund can never exceed what the counter took, and a return can
    never cancel more of a reversal than the till actually gave back."""

    def test_a_cash_refund_on_an_invoice_paid_on_the_account_is_refused(self):
        a = self.sold([{"method": "credit", "amount": 3800}], units=2)
        self.issued()
        r = self.call("POST", f"/api/sales/{a['id']}/return", 409,
                      json={"lines": {a["lines"][0]["id"]: 1}, "refund_method": "cash", "reason": "مرتجع تجربة"})
        self.assertEqual(r["error"]["code"], "cash_refund_exceeds_paid")
        self.assertEqual(r["error"]["details"]["max_cash"], 0)
