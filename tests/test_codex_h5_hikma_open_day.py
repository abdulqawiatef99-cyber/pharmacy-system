"""Codex audit 10/12/2026, H5 (P1): a claim can be issued while its last day is still open.

The claim's figures are computed up to the end of its last day, so recording it while that day is still running
leaves everything sold afterwards out of a claim nobody regenerates: on 45b2034 an 80.00 invoice was completed
after the claim was recorded and was in no claim at all.

A claim is recorded only after the last day of its period has ended (the pharmacy's local day). The screen can
still show the figures for a period that is still open; recording it is what is refused, and the refusal names
the day.

Synthetic data only.
"""
from datetime import date, timedelta

from app.core.errors import Conflict
from app.core.messages import day_read
from app.reports import hikma_claim as hk
from tests.helpers import today
from tests.test_m109_hikma_reversal_once import ReversalCase


class TestTheLastDayMustBeOver(ReversalCase):
    def day(self, back):
        return (date.fromisoformat(today()) - timedelta(days=back)).isoformat()

    def test_a_period_that_ends_today_cannot_be_recorded(self):
        with self.assertRaises(Conflict) as e:
            self.issue(self.day(7), self.day(0))
        self.assertEqual(e.exception.code, "claim_period_open")
        self.assertIn(day_read(self.day(0)), str(e.exception))    # the day that has not ended, as he reads it
        self.assertEqual(self.db.all("SELECT id FROM hikma_claims"), [])

    def test_the_screen_still_shows_a_period_that_is_still_open(self):
        """Only recording it is refused: the owner may look at the running month."""
        self.sell(units=1, at=f"{self.day(0)}T08:00:00.000000Z")
        r = hk.claim(self.db, self.ctx, "shibin", self.day(7), self.day(0))
        self.assertEqual((r["invoices"], r["due"]), (1, 1900 - 162))
        with self.assertRaises(Conflict):
            hk.issue(self.db, self.ctx, "shibin", self.day(7), self.day(0), expected=r["fingerprint"])

    def test_a_period_that_ends_in_the_future_cannot_be_recorded(self):
        with self.assertRaises(Conflict) as e:
            self.issue(self.day(1), self.day(-3))                 # ends three days from today
        self.assertEqual(e.exception.code, "claim_period_open")

    def test_a_period_that_ended_yesterday_is_recorded(self):
        """The guard is the open day, not the recent past: yesterday ended, so its claim is recorded."""
        self.sell(units=1, at=f"{self.day(2)}T12:00:00.000000Z")
        got = self.issue(self.day(7), self.day(1))
        self.assertEqual(got["saved"]["date_to"], self.day(1))
        self.assertEqual(got["claim"]["invoices"], 1)
