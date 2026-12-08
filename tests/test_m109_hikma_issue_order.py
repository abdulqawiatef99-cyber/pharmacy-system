"""M-109 (Codex P2 on the just-merged claim): the periods are issued oldest first.

The claim measures an earlier period's returns from the end of the last claim issued before it (`_measured_from`), so
issuing March before February's left February's reversal out of March, and when February was issued afterwards there
was neither a refusal nor an update: both claims measured their reversal against the January claim, and the two took
34.76 of a 36.24 claim that should have left 1.47, so the hospital was left owing a piastre it was never charged.

Owner's decision (8/12/2026): issuing a claim for a period earlier than the last already-issued claim is rejected,
with a clear message that names the period and says what to do.

On the base commit b512ba5 six of the eight fail — every test that expects the refusal — and the two that pass there
are the regression proofs (the oldest-first order, and regenerating an earlier claim). The switched-customer test
fails on v9 too, where the guard read the branch's claims without the customer the measurement uses. Synthetic data
only.
"""
from app.core.errors import Conflict
from app.db import new_id
from app.reports import hikma_claim as hk
from tests.test_m109_hikma_reversal_once import ReversalCase


class TestIssueOrder(ReversalCase):
    def january(self):
        """One January claim of 36.24: two strips on the pharmacy's stock (38.00 value, 31.54 cost) and one on the
        hospital's (15.00 value, 12.05 cost). Its hospital invoice alone is 1.47."""
        ph = self.sell(units=2)
        self.sell(units=1, owner="hospital", at="2026-01-10T11:00:00.000000Z")
        jan = hk.claim(self.db, self.ctx, "shibin", "2026-01-01", "2026-01-31")
        self.issue("2026-01-01", "2026-01-31")
        return ph, jan

    def test_the_february_claim_is_refused_after_march_is_issued(self):
        """The Codex finding: March is issued first, then February's. On b512ba5 the February claim was recorded
        without a word, both claims reversed 17.38 of the same January claim, and the hospital was left owing 1.48
        where its own invoice is 1.47."""
        ph, jan = self.january()
        self.assertEqual(jan["due"], 3624)
        self.give_back(ph, 1, at="2026-02-10T10:00:00.000000Z")          # February's reversal
        self.give_back(ph, 1, at="2026-03-10T10:00:00.000000Z")          # March's
        mar = self.issue("2026-03-01", "2026-03-31")["claim"]
        self.assertEqual(mar["previous_returns"]["due"], 1738)
        with self.assertRaises(Conflict) as e:                           # the screen's read is refused first
            hk.claim(self.db, self.ctx, "shibin", "2026-02-01", "2026-02-28")
        self.assertEqual(e.exception.code, "claim_earlier_than_issued")
        with self.assertRaises(Conflict) as e:                           # and the write, not only the read
            self.issue("2026-02-01", "2026-02-28")
        self.assertEqual(e.exception.code, "claim_earlier_than_issued")
        self.assertEqual(self.db.all("SELECT id FROM hikma_claims WHERE date_from='2026-02-01'"), [])

    def test_the_refusal_names_the_skipped_period_and_the_route_that_works(self):
        """The owner's words: a clear message that names the period and says what to do. It names the period he asked
        for and the last issued one, and points at the route that can actually be taken — a regeneration widened over
        the skipped period — not at a claim for a period after the last one, which is not what he wants."""
        self.january()
        self.sell(units=1, at="2026-03-05T10:00:00.000000Z")
        self.issue("2026-03-01", "2026-03-31")
        with self.assertRaises(Conflict) as e:
            self.issue("2026-02-01", "2026-02-28")
        text = e.exception.message
        self.assertIn("من 2026-02-01 إلى 2026-02-28", text)               # the period he asked for
        self.assertIn("من 2026-03-01 إلى 2026-03-31", text)               # the last issued period
        self.assertIn("أعد توليد المطالبة المسجلة", text)                  # what to do
        self.assertIn("من بداية الفترة المطلوبة", text)                   # ... and how: regenerate from that start
        self.assertEqual((e.exception.details["from"], e.exception.details["to"]), ("2026-03-01", "2026-03-31"))

    def test_the_route_the_message_names_works(self):
        """The refusal sends the owner to a regeneration of the later claim with its period widened over the skipped
        one. That route has to go through, or the message sends him nowhere."""
        self.january()
        self.sell(units=1, at="2026-03-05T10:00:00.000000Z")
        mar = self.issue("2026-03-01", "2026-03-31")["saved"]
        with self.assertRaises(Conflict):
            self.issue("2026-02-01", "2026-02-28")
        got = self.issue("2026-02-01", "2026-03-31", regen=mar["id"], note="توسيع المطالبة على فبراير")
        self.assertEqual(got["saved"]["id"], mar["id"])
        self.assertEqual((got["saved"]["date_from"], got["saved"]["date_to"]), ("2026-02-01", "2026-03-31"))
        self.assertEqual(got["claim"]["invoices"], 1)                    # March's invoice, under the widened period

    def test_a_missing_period_between_two_issued_ones_is_refused(self):
        """February was skipped and March issued: February is now a period earlier than the last issued claim, so it
        is refused too — otherwise March's reversal would be measured against a claim February's came before."""
        self.january()
        self.issue("2026-03-01", "2026-03-31")
        with self.assertRaises(Conflict) as e:
            self.issue("2026-02-01", "2026-02-28")
        self.assertEqual(e.exception.code, "claim_earlier_than_issued")

    def test_a_switched_customer_is_not_blocked_by_the_old_customers_last_claim(self):
        """P2 on v9: the guard read the branch's claims without the customer that `_measured_from` measures by, so a
        branch whose customer was changed from A to B refused B's February because A had a March claim — B had no
        claim at all for its reversal to be measured against."""
        self.january()                                                   # customer A: January
        self.issue("2026-03-01", "2026-03-31")                           # customer A: March
        with self.assertRaises(Conflict) as e:                           # the same customer: still refused
            self.issue("2026-02-01", "2026-02-28")
        self.assertEqual(e.exception.code, "claim_earlier_than_issued")
        other = new_id()
        with self.db.transaction():
            self.db.execute("INSERT INTO customers (id, org_id, name, credit_limit, notes) VALUES (?,?,?,?,?)",
                            (other, self.ctx.org_id, "مستشفى تجربة شبين (عميل تاني)", 10_000_000, "كود إي ستوك: 50"))
        hk.save_settings(self.db, self.ctx, "shibin", other, hk.DEFAULT_ADVANCE)
        got = self.issue("2026-02-01", "2026-02-28")                     # B has no earlier claim to come after
        self.assertEqual(got["saved"]["customer_id"], other)

    def test_the_oldest_first_order_still_works_and_leaves_the_claim_whole(self):
        """The guard must not narrow the order that was always right: January, February, March still go through, and
        the two reversals still leave the January claim at its hospital invoice alone (1.47)."""
        ph, jan = self.january()
        self.give_back(ph, 1, at="2026-02-10T10:00:00.000000Z")
        feb = self.issue("2026-02-01", "2026-02-28")["claim"]
        self.give_back(ph, 1, at="2026-03-10T10:00:00.000000Z")
        mar = self.issue("2026-03-01", "2026-03-31")["claim"]
        self.assertEqual(feb["previous_returns"]["due"], 1738)
        self.assertEqual(mar["previous_returns"]["due"], 1739)
        self.assertEqual(jan["due"] - feb["previous_returns"]["due"] - mar["previous_returns"]["due"],
                         jan["hospital"]["due"])

    def test_correcting_an_earlier_claim_is_not_a_new_period(self):
        """A regeneration keeps the days of the claim it corrects, and those days can be earlier than a later issued
        claim: it is a correction, not a new period, so the guard leaves it alone."""
        self.january()
        self.issue("2026-02-01", "2026-02-28")
        row = self.db.one("SELECT id FROM hikma_claims WHERE date_from='2026-01-01'")["id"]
        again = self.issue("2026-01-01", "2026-01-31", regen=row, note="تصحيح إجمالي مطالبة يناير")
        self.assertEqual(again["saved"]["id"], row)
        self.assertEqual(again["saved"]["note"], "تصحيح إجمالي مطالبة يناير")

    def test_the_guard_refuses_the_order_and_does_not_repair_the_issued_period(self):
        """What the guard does, plainly: after March is issued the February claim is refused, and March keeps the
        figure it was issued with. February's 17.38 reversal of the January invoice is in neither claim, and nothing
        recomputes March. The guard stops the wrong measurement; it does not undo a March already recorded."""
        ph, jan = self.january()
        self.give_back(ph, 1, at="2026-02-10T10:00:00.000000Z")
        self.give_back(ph, 1, at="2026-03-10T10:00:00.000000Z")
        mar = self.issue("2026-03-01", "2026-03-31")["claim"]
        with self.assertRaises(Conflict):
            self.issue("2026-02-01", "2026-02-28")
        self.assertEqual(mar["previous_returns"]["due"], 1738)           # March's own return only
        self.assertEqual(jan["due"] - mar["previous_returns"]["due"], 1886)   # February's 17.38 is not reversed
        self.assertEqual(jan["hospital"]["due"], 147)                    # what the claim should come to
