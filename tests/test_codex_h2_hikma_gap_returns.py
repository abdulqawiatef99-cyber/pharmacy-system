"""Codex audit 10/12/2026, H2 (P1): a gap that holds only returns can be skipped at issue.

A claim issued with days left between it and the claim before it is refused while those days hold the
hospital's invoices, because no later claim can reach them. The check counted invoices only, so a gap holding
only returns went through: the return was in no claim, and no later claim could reach it either - the credit
the hospital was owed for it was lost (17.39 EGP on the example below).

Any claimable activity in the gap blocks the issue now: the hospital's invoices, its returns, and an invoice
voided in the gap. The refusal names the day to start the period from, and widening it carries the return.

Synthetic data only.
"""
from app.core.errors import Conflict
from app.reports import hikma_claim as hk
from tests.test_m109_hikma_reversal_once import ReversalCase


class TestGapWithOnlyReturns(ReversalCase):
    def january(self):
        """Two strips of the pharmacy's stock claimed in January at 34.77; one comes back in February."""
        ph = self.sell(units=2)
        self.issue("2026-01-01", "2026-01-31")
        self.give_back(ph, 1, at="2026-02-10T10:00:00.000000Z")
        return ph

    def test_a_gap_holding_only_a_return_is_reported_and_refused_at_issue(self):
        """January issued, March claimed, February skipped, and February holds one return of a January invoice.
        On 45b2034 the gap reported 0 invoices and the March claim was recorded: the 17.39 credit that return
        was owed fell in no claim and no later claim could reach it (a period before the last issued one is
        refused)."""
        self.january()
        self.sell(units=1, at="2026-03-05T10:00:00.000000Z")
        with self.assertRaises(Conflict) as e:
            self.issue("2026-03-01", "2026-03-31")
        self.assertEqual(e.exception.code, "claim_gap")
        self.assertIn("2026-02-01", str(e.exception))            # the day to start the period from
        self.assertEqual(len(self.db.all("SELECT id FROM hikma_claims")), 1)      # nothing recorded
        r = hk.claim(self.db, self.ctx, "shibin", "2026-03-01", "2026-03-31")
        self.assertEqual(r["gap"], {"from": "2026-02-01", "to": "2026-02-28", "invoices": 0, "returns": 1})

    def test_a_void_in_the_gap_blocks_it_too(self):
        """An invoice cancelled in the gap is a reversal in no claim, exactly like a return: the void happened
        after its January claim was issued, so the January claim charged it and only a claim that reaches
        February can take it off."""
        sale = self.sell(units=2)
        with self.db.transaction():
            self.db.execute("UPDATE sales SET kind='delivery' WHERE id=?", (sale["id"],))
            self.db.execute("INSERT INTO sale_deliveries (sale_id, org_id, status) VALUES (?,?,'out')",
                            (sale["id"], self.ctx.org_id))
        jan = self.issue("2026-01-01", "2026-01-31")
        with self.db.transaction():
            self.db.execute("UPDATE hikma_claims SET created_at='2026-02-01T09:00:00.000000Z' WHERE id=?",
                            (jan["saved"]["id"],))
        self.s.void(self.ctx, sale["id"], "العميل لغى الأوردر قبل التسليم")
        with self.db.transaction():
            self.db.execute("UPDATE sales SET voided_at='2026-02-10T10:00:00.000000Z' WHERE id=?", (sale["id"],))
        self.sell(units=1, at="2026-03-05T10:00:00.000000Z")
        with self.assertRaises(Conflict) as e:
            self.issue("2026-03-01", "2026-03-31")
        self.assertEqual(e.exception.code, "claim_gap")
        r = hk.claim(self.db, self.ctx, "shibin", "2026-03-01", "2026-03-31")
        self.assertEqual((r["gap"]["invoices"], r["gap"]["returns"]), (0, 1))

    def test_the_widened_period_carries_the_return_and_nothing_is_lost(self):
        """The route the refusal names: the period starts 1 February, so the return is reversed in it and the
        hospital keeps its 17.39."""
        self.january()
        r = self.issue("2026-02-01", "2026-03-31")["claim"]
        self.assertIsNone(r["gap"])
        self.assertEqual(r["previous_returns"]["due"], 1739)
        # review P3 (10/12/2026): the widened claim records which returns it reversed, in the row as well, so the
        # next claim cannot take the same return again - the assertion the issue-order test used to carry
        self.assertEqual(len(r["previous_returns"]["reversed"]), 1)
        snap = self.db.one("SELECT snapshot FROM hikma_claims WHERE date_from='2026-02-01'")["snapshot"]
        self.assertIn(r["previous_returns"]["reversed"][0], snap)
