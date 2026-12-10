"""Codex H7 (10/12/2026): the claim rounds once, on the total - the stores' costs are not rounded first.

The claim's figures carry a lot's cost to six decimals (the moving average, 15.769231 a strip) and the claim used to
round each store's cost to whole piastres before it took the margin and the hospital's half of it. A lot whose cost
is not a whole piastre therefore moved the half a piastre and the claim came out a piastre off the exact figures:
16.99 where the exact figures give 17.00. The cost is now carried exact through the margins, the half is rounded once
on the claim's total (M-109) and each store's due is its own share of that one total, so the two dues add up to it.

Every test here fails on the commit before this patch and passes after it.
"""
import unittest
from app.reports import hikma_claim as hk
from tests.test_m109_hikma_reversal_once import ReversalCase


class ExactCostCase(ReversalCase):
    """ReversalCase's helpers without its lot: each test loads the lot it needs."""

    def setUp(self):
        super(ReversalCase, self).setUp()      # Base's pharmacy stock and customer, no hospital lot
        self.on()


class TestTheCostIsCarriedExact(ExactCostCase):
    def test_a_cost_that_is_not_a_whole_piastre_reaches_the_total_exact(self):
        """One hospital lot at 14.655 a strip (1465.5 piastres), sold at 15.00: the margin is 34.5 piastres, so the
        hospital's half is 17.25 and the claim is 1500 - 1465.5 - 17 = 17.5 piastres, 18.

        The store's cost used to be rounded to 1466 first: the margin became 34, its half 17 and the claim 17 - a
        piastre short of what the exact figures give."""
        self.load(units=1, cost="14.655", price=3000)
        self.sell(units=1, owner="hospital")
        r = hk.claim(self.db, self.ctx, "shibin", "2026-01-01", "2026-01-31")
        # the store's own line keeps the exact cost; what the screen shows for the store is whole piastres
        self.assertEqual(r["hospital"]["lines"][0]["cost"], 1466)
        self.assertEqual(r["hospital"]["value"], 1500)
        self.assertEqual(r["hospital"]["margin"], 34)
        # and the claim itself is taken from the exact 34.5 margin: half 17.25 -> 17, due 17.5 -> 18
        self.assertEqual(r["hospital"]["due"], 18)
        self.assertEqual(r["due"], 18)
        # the pair the screen shows still adds up: 34 - 16 = 18
        self.assertEqual(r["hospital"]["hospital_half"], 16)

    def test_the_two_dues_add_up_to_the_claims_one_total(self):
        """Both stores in one claim, both costs with a fraction of a piastre: the pharmacy's two strips at the moving
        average 15.769231 (margin 646.1538) and the hospital's lot at 14.655 (margin 34.5).

        The exact margins are 680.6538, their half 340, so the claim is 3800 + 1500 - 1465.5 - 340 = 3494.5 -> 3495.
        The stores' exact shares are 3476.9231 and 17.25; rounded to whole piastres they are 3477 and 18, which add
        up to the claim. The rounded costs gave 646 and 34, a claim of 3494 and a hospital due of 17."""
        self.load(units=1, cost="14.655", price=3000)
        self.sell(units=2)
        self.sell(units=1, owner="hospital", at="2026-01-10T11:00:00.000000Z")
        r = hk.claim(self.db, self.ctx, "shibin", "2026-01-01", "2026-01-31")
        self.assertEqual(r["pharmacy"]["due"], 3477)
        self.assertEqual(r["hospital"]["due"], 18)
        self.assertEqual(r["due"], 3495)
        self.assertEqual(r["pharmacy"]["due"] + r["hospital"]["due"], r["due"])

    def test_a_reversal_of_an_earlier_periods_return_is_taken_from_the_exact_costs_too(self):
        """The reversal of a January invoice returned in February is the difference between two claims - before the
        return and after it - so it has to be measured on the same exact costs, or the hospital is left owing a
        piastre that nothing on the claim accounts for.

        The hospital's lot is 1500 value and 1465.5 cost: the January claim is 18 and, once its one strip is back,
        the January claim without it is nothing, so February reverses 18. Rounded costs made the two figures 17 and
        0, and the hospital ended the return still charged a piastre."""
        self.load(units=1, cost="14.655", price=3000)
        hs_sale = self.sell(units=1, owner="hospital")
        jan = self.issue("2026-01-01", "2026-01-31")["claim"]
        self.assertEqual(jan["due"], 18)
        self.give_back(hs_sale, 1, at="2026-02-10T10:00:00.000000Z")
        feb = self.issue("2026-02-01", "2026-02-28")["claim"]
        self.assertEqual(feb["previous_returns"]["due"], 18)
        self.assertEqual(jan["due"] - feb["previous_returns"]["due"], 0)


if __name__ == "__main__":
    unittest.main()
