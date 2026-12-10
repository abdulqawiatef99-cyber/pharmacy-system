"""Codex audit 10/12/2026, H1 (P1): a void after the claim was issued does not reverse the invoice.

`void` puts the units back on the shelf and reverses the money, but it writes no `sale_returns` row, and the
claim's reversal of an earlier period's activity reads those rows only. An invoice the hospital was charged for,
cancelled after its claim was issued, stayed charged for ever: the example below leaves 34.77 EGP on a claim
whose invoice was voided.

The void is a reversal event in the period it happened, measured on the claim that carried the invoice exactly
like a return (the claim less the voided invoice, each side rounded once). An invoice voided before its claim
was issued is not reversed: that claim never charged it, because a voided sale is not one of the period's
completed invoices.

The void is made on a delivery order the courier still has, which is the one kind of sale the program lets the
owner void on a later day (owner 04/12/2026, hub #35); the day it happened is then written back, the way the
returns in these tests are dated. Synthetic data only.
"""
import unittest
from app.reports import hikma_claim as hk
from tests.test_m109_hikma_reversal_once import ReversalCase


class TestVoidAfterTheClaim(ReversalCase):
    def courier_order(self, sale, at="2026-01-10T10:00:00.000000Z"):
        """The invoice as a delivery order the courier still has, completed on `at`."""
        with self.db.transaction():
            self.db.execute("UPDATE sales SET kind='delivery', completed_at=? WHERE id=?", (at, sale["id"]))
            self.db.execute("INSERT INTO sale_deliveries (sale_id, org_id, status) VALUES (?,?,'out')",
                            (sale["id"], self.ctx.org_id))

    def issued_at(self, claim_id, at):
        """The claim's own issue time. The rows are written now; a void that came after its claim's issue is the
        case here, so the claim is dated the way it really was: issued at the start of February, voided on the 10th."""
        with self.db.transaction():
            self.db.execute("UPDATE hikma_claims SET created_at=? WHERE id=?", (at, claim_id))

    def void_on(self, sale, at):
        """The owner cancels the order and the program voids the invoice; the void is dated `at`, the day it
        happened in the claim's terms."""
        self.s.void(self.ctx, sale["id"], "العميل لغى الأوردر قبل التسليم")
        with self.db.transaction():
            self.db.execute("UPDATE sales SET voided_at=? WHERE id=?", (at, sale["id"]))

    def test_a_void_after_the_claim_comes_off_the_next_period(self):
        """January: two strips of the pharmacy's stock (38.00 value, 31.54 cost) are claimed at 34.77. On
        10 February the hospital cancels the order and the invoice is voided. The February claim has to reverse
        the 34.77 the January claim charged; on 45b2034 it showed 0.00 of previous returns and left the hospital
        paying for goods it never took."""
        sale = self.sell(units=2)
        self.courier_order(sale)
        jan = self.issue("2026-01-01", "2026-01-31")
        self.assertEqual(jan["claim"]["due"], 3477)
        self.issued_at(jan["saved"]["id"], "2026-02-01T09:00:00.000000Z")

        self.void_on(sale, "2026-02-10T10:00:00.000000Z")
        feb = self.issue("2026-02-01", "2026-02-28")["claim"]
        self.assertEqual(feb["previous_returns"]["due"], 3477)
        self.assertEqual(feb["previous_returns"]["value"], 3800)
        self.assertEqual(feb["due"], -3477)
        self.assertEqual(feb["net"], -3477 - 1_000_000)
        self.assertEqual([r["sale_no"] for r in feb["previous_returns"]["rows"]], [sale["sale_no"]])

    def test_the_void_is_recorded_as_reversed_so_a_later_period_does_not_take_it_again(self):
        """The claim keeps which reversals it took, the way it does for returns."""
        sale = self.sell(units=2)
        self.courier_order(sale)
        jan = self.issue("2026-01-01", "2026-01-31")
        self.issued_at(jan["saved"]["id"], "2026-02-01T09:00:00.000000Z")
        self.void_on(sale, "2026-02-10T10:00:00.000000Z")
        feb = self.issue("2026-02-01", "2026-02-28")["claim"]
        self.assertEqual(len(feb["previous_returns"]["reversed"]), 1)
        self.assertIn(sale["id"], feb["previous_returns"]["reversed"][0])
        mar = self.issue("2026-03-01", "2026-03-31")["claim"]
        self.assertEqual(mar["previous_returns"]["due"], 0)          # the void is not reversed a second time

    def test_a_void_before_the_claim_was_issued_reverses_nothing(self):
        """The invoice was voided on 20 January, before the January claim was issued: the claim never charged it
        (a voided sale is not one of the period's completed invoices), so the February claim has nothing to
        reverse. Without this guard the void would take off money the hospital was never charged."""
        sale = self.sell(units=2)
        self.courier_order(sale)
        self.void_on(sale, "2026-01-20T10:00:00.000000Z")
        jan = self.issue("2026-01-01", "2026-01-31")["claim"]
        self.assertEqual((jan["invoices"], jan["due"]), (0, 0))
        feb = self.issue("2026-02-01", "2026-02-28")["claim"]
        self.assertEqual(feb["previous_returns"]["due"], 0)

    def test_a_void_in_the_period_of_the_sale_is_simply_not_charged(self):
        """Sold and voided in February: the February claim has no line for it and no reversal either."""
        sale = self.sell(units=2, at="2026-02-05T10:00:00.000000Z")
        self.courier_order(sale, at="2026-02-05T10:00:00.000000Z")
        self.void_on(sale, "2026-02-10T10:00:00.000000Z")
        feb = self.issue("2026-02-01", "2026-02-28")["claim"]
        self.assertEqual((feb["invoices"], feb["due"], feb["previous_returns"]["due"]), (0, 0, 0))

class TestTheVoidedInvoiceStaysInTheClaimItWasChargedIn(ReversalCase):
    def test_a_void_next_to_another_invoice_reverses_the_whole_invoice(self):
        """Review P2 (10/12/2026): `_reversal_groups` built the claim's invoices from `status='completed'`, and a
        voided invoice is `voided`, so the invoice the void reversed was missing from the "before" side and the
        reversal was measured on a claim that never had it.

        January carries two invoices: 2 strips (38.00) and 1 strip (19.00), so the claim is 52.15. The 2-strip one is
        voided in February: its own due is 34.77 (38.00 - 3.23 of half margin), and that is what February has to
        reverse - the whole claim less the invoice that stays. Measured without it the reversal came out 34.76 and
        the hospital was left owing 17.39 instead of 17.38."""
        two = self.sell(units=2)
        self.sell(units=1)
        with self.db.transaction():
            self.db.execute("UPDATE sales SET kind='delivery' WHERE id=?", (two["id"],))
            self.db.execute("INSERT INTO sale_deliveries (sale_id, org_id, status) VALUES (?,?,'out')",
                            (two["id"], self.ctx.org_id))
        jan = self.issue("2026-01-01", "2026-01-31")
        self.assertEqual(jan["claim"]["due"], 5215)
        with self.db.transaction():          # the claim was issued before the void
            self.db.execute("UPDATE hikma_claims SET created_at='2026-02-01T09:00:00.000000Z' WHERE id=?",
                            (jan["saved"]["id"],))
        self.s.void(self.ctx, two["id"], "العميل لغى الأوردر قبل التسليم")
        with self.db.transaction():
            self.db.execute("UPDATE sales SET voided_at='2026-02-10T10:00:00.000000Z' WHERE id=?", (two["id"],))
        feb = hk.claim(self.db, self.ctx, "shibin", "2026-02-01", "2026-02-28")
        self.assertEqual(feb["previous_returns"]["due"], 3477)
        self.assertEqual(jan["claim"]["due"] - feb["previous_returns"]["due"], 1738)   # the invoice that stays
