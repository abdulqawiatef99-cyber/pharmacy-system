"""Codex audit 10/12/2026, H6 (P1): a return can credit an invoice that was never claimed.

The reversal of an earlier period's returns fell back to the returned invoice itself when no claim had carried it
(sold before the first claim was ever issued, or in a period nobody claimed). Nothing was charged for that invoice,
so the credit came off against nothing: the hospital was refunded the goods once at the counter and again on the
claim, 17.39 EGP on the example below (80.00 on the audit's).

Only the invoices an issued claim carried are reversed now. A return of an invoice its own claim carried is
reversed exactly as before.

Synthetic data only.
"""
from app.reports import hikma_claim as hk
from tests.test_m109_hikma_reversal_once import ReversalCase


class TestOnlyCarriedInvoices(ReversalCase):
    def test_a_return_of_an_invoice_no_claim_carried_credits_nothing(self):
        """January's invoice is never claimed, and one of its two strips comes back in February. On 45b2034 the
        February claim credited 17.39 for it: the invoice was in no claim, so nothing was ever charged for it."""
        ph = self.sell(units=2)                                       # 10 January
        self.give_back(ph, 1, at="2026-02-10T10:00:00.000000Z")       # 10 February
        feb = hk.claim(self.db, self.ctx, "shibin", "2026-02-01", "2026-02-28")
        self.assertEqual(feb["previous_returns"]["due"], 0)
        self.assertEqual(feb["previous_returns"]["value"], 0)
        self.assertEqual(feb["previous_returns"]["rows"], [])
        self.assertEqual(feb["due"], 0)

    def test_an_invoice_sold_before_the_first_claim_is_not_credited_either(self):
        """The first claim ever is March's, and the returned invoice was sold in January: it is in no claim, and
        its strip comes back inside March's period."""
        ph = self.sell(units=2)                                       # 10 January, never claimed
        self.give_back(ph, 1, at="2026-03-10T10:00:00.000000Z")       # back inside March's period
        mar = self.issue("2026-03-01", "2026-03-31")["claim"]
        self.assertEqual(mar["previous_returns"]["due"], 0)
        self.assertEqual(mar["due"], 0)                               # no invoice of March's own

    def test_a_return_of_an_invoice_its_own_claim_carried_still_comes_off(self):
        """The reversal that is real is untouched: January claimed, one strip back in February, February's claim
        reverses the 17.39 the January claim charged."""
        ph = self.sell(units=2)
        self.issue("2026-01-01", "2026-01-31")
        self.give_back(ph, 1, at="2026-02-10T10:00:00.000000Z")
        feb = self.issue("2026-02-01", "2026-02-28")["claim"]
        self.assertEqual(feb["previous_returns"]["due"], 1739)
        self.assertEqual(feb["previous_returns"]["value"], 1900)
        self.assertEqual(feb["due"], -1739)
