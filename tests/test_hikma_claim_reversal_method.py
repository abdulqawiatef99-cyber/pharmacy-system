"""The reversal of an earlier claim's invoice, computed the way the owner asked (15/12/2026): the invoice's share in
the claim before this period's returns, less its share after them — both read off the claim's own lines through
`_still_owed`, the one place the counter's payments are spread over the lines that are left. The values on both sides
are whole piastres; the costs are carried exact and the claim rounds once, on its own total.

Codex's three examples, then the return to the account, two returns in two periods, and a claim carrying both the
pharmacy's store and the hospital's. Synthetic data only.
"""
from datetime import date

from app.catalog import service as cat
from app.inventory import hospital_store as hs
from app.reports import hikma_claim as hk
from app.sales.service import Sales, local_day_bounds
from tests.test_money_wiring import WiringCase

OCT = ("2026-10-01", "2026-10-31")
NOV = ("2026-11-01", "2026-11-30")
DEC = ("2026-12-01", "2026-12-31")


def stamp(day: str, hour: int = 10) -> str:
    lo, _ = local_day_bounds(date.fromisoformat(day))
    return lo.replace("T00:00:00.000000Z", f"T{hour:02d}:00:00.000000Z")


class ClaimCase(WiringCase):
    def setUp(self):
        super().setUp()
        self.cust = self.call("POST", "/api/customers", 201,
                              json={"name": "مستشفى تجربة شبين", "credit_limit": 10_000_000})["id"]
        hk.save_settings(self.db, self.ctx, "shibin", self.cust)
        # the 19.00 item of Codex's examples, at the cost that carries 17.38 for a 19.00 unit
        self.same = self.item("Synthetic 1900", "15.76")
        # the owner's own example: two 19.00 items, one at 10.00 and one at 18.00
        self.cheap = self.item("Synthetic 1900 cheap", "10")
        self.dear = self.item("Synthetic 1900 dear", "18")
        self.ward = self.item("Synthetic 1900 ward", "12")          # the hospital's own lot

    def item(self, name, cost):
        it = cat.create_item(self.db, self.ctx, {"name_en": name, "pack_size": 1, "public_price": 1900})
        self.stock(it, 60, cost)
        return it

    def sold(self, payments, lines=None, units=1, day="2026-10-10", item=None, **extra):
        sid = self.draft(self.cust)
        for it, qty in (lines or [(item or self.same, units)]):
            self.line(sid, it, units=qty)
        s = self.complete(sid, payments, **extra)
        with self.db.transaction():
            self.db.execute("UPDATE sales SET completed_at=? WHERE id=?", (stamp(day), s["id"]))
        return s

    def refunded(self, sale, qty, method, day="2026-11-10", line=0):
        r = self.call("POST", f"/api/sales/{sale['id']}/return",
                      json={"lines": {sale["lines"][line]["id"]: qty}, "refund_method": method,
                            "reason": "مرتجع تجربة"})
        rid = self.db.one("SELECT id FROM sale_returns WHERE sale_id=? ORDER BY created_at DESC LIMIT 1",
                          (sale["id"],))["id"]
        with self.db.transaction():
            self.db.execute("UPDATE sale_returns SET created_at=? WHERE id=?", (stamp(day), rid))
        return r

    def issued(self, period=OCT):
        c = hk.claim(self.db, self.ctx, "shibin", *period)
        hk.issue(self.db, self.ctx, "shibin", *period, expected=c["fingerprint"])
        # issued at the end of its own period, the way the pharmacy issues them
        with self.db.transaction():
            self.db.execute("UPDATE hikma_claims SET created_at=?, updated_at=? WHERE branch='shibin'",
                            (stamp(period[1], 23), stamp(period[1], 23)))
        return c

    def next_claim(self, period=NOV):
        return hk.claim(self.db, self.ctx, "shibin", *period)

    def balance(self):
        return self.call("GET", f"/api/customers/{self.cust}")["balance"]


class TestCodexOneMoneyHandedBackIsNotStillPaid(ClaimCase):
    """38.00 (19.00 cash + 19.00 credit), charged 17.38; half back for 19.00 cash."""

    def test_the_half_returned_for_cash_takes_nothing_off_the_claim(self):
        a = self.sold([{"method": "cash", "amount": 1900}, {"method": "credit", "amount": 1900}], units=2)
        october = self.issued()
        self.assertEqual(october["due"], 1738)
        self.refunded(a, 1, "cash")
        nov = self.next_claim()
        self.assertEqual(nov["previous_returns"]["due"], 0)        # the account still owes the other 19.00
        self.assertEqual(self.balance(), 1900)


class TestCodexTwoDifferentCostsOnOneInvoice(ClaimCase):
    """The owner's example: two 19.00 items, cost 10.00 and 18.00, 19.00 paid at the counter and 19.00 on the
    account. The claim carries 16.50. The 10.00-cost item comes back to the account for 19.00: the account is at
    zero, so the reversal is the whole 16.50 — not the item's 19.00 value less its 10.00 cost."""

    def test_the_reversal_follows_the_payment_that_moves_onto_the_item_left(self):
        a = self.sold([{"method": "cash", "amount": 1900}, {"method": "credit", "amount": 1900}],
                      lines=[(self.cheap, 1), (self.dear, 1)])
        october = self.issued()
        self.assertEqual(october["due"], 1650)                     # 19.00 charged, its half margin 2.50
        self.refunded(a, 1, "credit", line=0)                      # the 10.00-cost item goes back on the account
        self.assertEqual(self.balance(), 0)                        # the account is at zero
        nov = self.next_claim()
        self.assertEqual(nov["previous_returns"]["due"], 1650)     # so nothing is left owing on it
        self.assertEqual(october["due"] - nov["previous_returns"]["due"], 0)


class TestCodexThreeTheInvoiceShareNotTheWholeClaim(ClaimCase):
    """The returned invoice comes off with its own share of what the earlier claim charged, never the claim."""

    def test_the_second_invoice_stays_charged(self):
        a = self.sold([{"method": "cash", "amount": 1900}, {"method": "credit", "amount": 1900}], units=2)
        self.sold([{"method": "credit", "amount": 1900}], units=1)   # a second invoice on the same claim
        october = self.issued()
        self.refunded(a, 2, "original")                              # the 38.00 invoice comes back whole
        nov = self.next_claim()
        self.assertEqual(nov["previous_returns"]["due"], 1738)        # its own charged 19.00, and no more
        self.assertLess(nov["previous_returns"]["due"], october["due"])


class TestAReturnToTheAccount(ClaimCase):
    def test_the_share_comes_off_whole_and_the_account_drops_with_it(self):
        a = self.sold([{"method": "credit", "amount": 3800}], units=2)
        october = self.issued()
        self.assertEqual(october["due"], 3476)
        self.refunded(a, 1, "credit")                                 # the half goes back on the account
        nov = self.next_claim()
        self.assertEqual(nov["previous_returns"]["due"], 1738)         # 34.76 down to 17.38
        self.assertEqual(self.balance(), 1900)


class TestTwoReturnsInTwoPeriods(ClaimCase):
    def test_each_period_reverses_its_own_return_and_the_claim_lands_on_zero(self):
        a = self.sold([{"method": "credit", "amount": 3800}], units=2)
        october = self.issued()
        self.assertEqual(october["due"], 3476)
        self.refunded(a, 1, "credit", day="2026-11-08")
        nov = self.issued(NOV)
        self.assertEqual(nov["previous_returns"]["due"], 1738)
        self.refunded(a, 1, "credit", day="2026-12-08")
        dec = self.next_claim(DEC)
        self.assertEqual(dec["previous_returns"]["due"], 1738)         # what is left of the claim, and no more
        self.assertEqual(october["due"] - nov["previous_returns"]["due"] - dec["previous_returns"]["due"], 0)


class TestAnInvoiceOfBothStores(ClaimCase):
    """The claim carries the pharmacy's invoice and the hospital's own; the hospital's comes back, and it comes off
    with the hospital's half margin alone."""

    def setUp(self):
        super().setUp()
        hs.set_enabled(self.db, self.ctx, True)
        hs.post_opening(self.db, self.ctx, [{"item_id": self.ward, "units": 10,
                                             "expiry_date": (date.fromisoformat("2027-12-01")).isoformat(),
                                             "batch_no": "W1", "unit_cost": "12"}], hs.new_ref())

    def test_the_hospital_invoice_comes_off_with_its_own_half_margin(self):
        sid = self.draft(self.cust)
        Sales(self.db).set_details(self.ctx, sid, {"stock_owner": "hospital", "hikma_branch": "shibin"})
        self.line(sid, self.ward, units=1)
        ward = self.complete(sid, [{"method": "credit", "amount": 1900}])
        with self.db.transaction():
            self.db.execute("UPDATE sales SET completed_at=? WHERE id=?", (stamp("2026-10-11"), ward["id"]))
        self.sold([{"method": "credit", "amount": 1900}], units=1)    # the pharmacy's invoice on the same claim
        october = self.issued()
        self.assertEqual((october["pharmacy"]["due"], october["hospital"]["due"]), (1738, 350))
        self.refunded(ward, 1, "credit")                               # the hospital's invoice comes back
        nov = self.next_claim()
        self.assertEqual(nov["previous_returns"]["due"], 350)           # the hospital's half margin, nothing of the pharmacy's
