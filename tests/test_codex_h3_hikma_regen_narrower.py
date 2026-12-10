"""Codex audit 10/12/2026, H3 (P1): regenerating a narrower period erases a booked reversal.

An issued claim is corrected by regenerating it, and the regeneration wrote the form's own dates onto the row. A
period narrower than the issued one dropped its last days, and a return dated in those days was then reversed by
no claim at all: the row that took it off lost them, and no later claim can reach them (a period before the last
issued one is refused). 17.39 EGP of credit disappeared from the example below.

A regenerated period must keep every day of the claim it corrects: it can stay the same or get wider, never
narrower. The refusal names the days the issued claim covers, and nothing is written.

Synthetic data only.
"""
from app.core.errors import Conflict
from app.reports import hikma_claim as hk
from tests.test_m109_hikma_reversal_once import ReversalCase


class TestRegeneratingNarrower(ReversalCase):
    def february(self):
        """January's claim issued, one strip of it back on 10 February, and the February claim that reverses it."""
        ph = self.sell(units=2)
        self.issue("2026-01-01", "2026-01-31")
        self.give_back(ph, 1, at="2026-02-10T10:00:00.000000Z")
        feb = self.issue("2026-02-01", "2026-02-28")
        self.assertEqual(feb["claim"]["previous_returns"]["due"], 1739)
        return feb

    def test_a_regenerated_period_must_keep_every_day_of_the_issued_one(self):
        """Regenerating February as 20-28 February drops the 10th, where the return is: on 45b2034 the row was
        rewritten with those dates, the 17.39 reversal was in no claim, and 1-19 February could never be claimed
        again because the last issued claim now ends on the 28th."""
        feb = self.february()
        with self.assertRaises(Conflict) as e:                       # the screen's read is refused first
            hk.claim(self.db, self.ctx, "shibin", "2026-02-20", "2026-02-28", regen=feb["saved"]["id"])
        self.assertEqual(e.exception.code, "claim_regen_narrower")
        self.assertIn("2026-02-01", str(e.exception))                # the days the issued claim covers
        self.assertIn("2026-02-28", str(e.exception))
        with self.assertRaises(Conflict) as e:                       # and the write, not only the read
            self.issue("2026-02-20", "2026-02-28", regen=feb["saved"]["id"], note="تضييق الفترة")
        self.assertEqual(e.exception.code, "claim_regen_narrower")
        row = self.db.one("SELECT date_from, date_to, previous_returns FROM hikma_claims WHERE id=?",
                          (feb["saved"]["id"],))
        self.assertEqual((row["date_from"], row["date_to"], row["previous_returns"]),
                         ("2026-02-01", "2026-02-28", 1739))          # the row and its reversal are untouched

    def test_dropping_the_first_days_is_refused_too(self):
        """A narrowing at the start leaves the same days in no claim: February asked for as 10-28 February."""
        feb = self.february()
        with self.assertRaises(Conflict) as e:
            self.issue("2026-02-10", "2026-02-28", regen=feb["saved"]["id"], note="تضييق من الأول")
        self.assertEqual(e.exception.code, "claim_regen_narrower")

    def test_the_same_days_and_wider_days_still_go_through(self):
        """The correction itself is not broken: the same period and a wider one are still accepted, and the
        reversal is not deducted twice by the widening."""
        feb = self.february()
        same = self.issue("2026-02-01", "2026-02-28", regen=feb["saved"]["id"], note="تصحيح الإجمالي")
        self.assertEqual(same["claim"]["previous_returns"]["due"], 1739)
        wider = self.issue("2026-02-01", "2026-03-31", regen=feb["saved"]["id"], note="توسيع على مارس")
        self.assertEqual((wider["saved"]["date_from"], wider["saved"]["date_to"]), ("2026-02-01", "2026-03-31"))
        self.assertEqual(wider["claim"]["previous_returns"]["due"], 1739)
