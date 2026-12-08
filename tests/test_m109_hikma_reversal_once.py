"""M-109 v6 (Codex on PR 702, head 287f01a): an earlier period's return is reversed once.

P1: the reversal was measured from the end of the claim that carried the invoice every time, without taking off the
returns the periods before it had already reversed, so an invoice from one old claim whose units came back in two
different periods had the same units reversed twice - a piastre at a time, because the claim's one rounding lands
differently on each side. The reversal now starts where the last issued claim's stopped (`_measured_from`), and the
claim records which returns it reversed (`previous_returns.reversed`), so a second claim cannot take the same return
again.

P2: the invoice was matched to the claim that carried it by the date part of `completed_at`, which is UTC, while a
claim's days are the pharmacy's local days (Africa/Cairo). An invoice completed at 00:30 local on the claim's first
day is stored on the UTC day before it, so it was matched to no claim and its return was reversed on the invoice
alone instead of on the whole claim that charged it.

Every test here fails on 287f01a and passes on this patch.
"""
import json
import os
import time
import unittest
from app.db import new_id
from app.reports import hikma_claim as hk
from tests.test_hospital_store import Base


class ReversalCase(Base):
    def setUp(self):
        super().setUp()
        self.on()
        # the hospital's own lot: one unit at cost 12.05, sold at 15.00 a strip -> margin 2.95 (odd)
        self.load(units=1, cost="12.05", price=3000)

    def sell(self, units=1, owner="pharmacy", at="2026-01-10T10:00:00.000000Z", cust=None):
        sid = self.s.create(self.ctx, cust or self.cust)
        if owner == "hospital":
            self.s.set_details(self.ctx, sid, {"stock_owner": "hospital", "hikma_branch": "shibin"})
        d = self.s.add_line(self.ctx, sid, self.pan, units=units)
        done = self.s.complete(self.ctx, sid, on_credit=d["total"], safety_decisions=self.ack_all(sid))
        with self.db.transaction():
            self.db.execute("UPDATE sales SET completed_at=? WHERE id=?", (at, done["id"]))
        return done

    def give_back(self, sale, units=1, at="2026-02-10T10:00:00.000000Z"):
        """A return of `units` of the invoice's line, dated `at` (returns are written now, their day is the claim's)."""
        self.s.return_items(self.ctx, sale["id"], {sale["lines"][0]["id"]: units}, refund_method="credit", reason="test")
        with self.db.transaction():
            self.db.execute("UPDATE sale_returns SET created_at=? WHERE rowid=(SELECT max(rowid) FROM sale_returns"
                            " WHERE org_id=? AND sale_id=?)", (at, self.ctx.org_id, sale["id"]))

    def issue(self, d1, d2, branch="shibin", regen=None, **kw):
        r = hk.claim(self.db, self.ctx, branch, d1, d2, regen=regen)
        return hk.issue(self.db, self.ctx, branch, d1, d2, regen=regen, expected=r["fingerprint"], **kw)


class TestOneReversalPerReturn(ReversalCase):
    def test_the_second_period_reverses_only_what_the_first_did_not(self):
        """One January claim carries two invoices: the hospital's (1.50 value, 2.95 margin) and the pharmacy's
        (2 x 19.00, 2 x 15.77 cost). The claim is 36.24. Its pharmacy invoice comes back one strip in February and the
        other in March.

        February reverses 17.38 and leaves 18.86 - the claim without that strip. March has to reverse what is left:
        18.86 down to 1.47 (the hospital's invoice alone), which is 17.39, not 17.38. On 287f01a March measured its
        reversal from the January claim's end again (36.24 -> 18.86), so the two periods reversed 34.76 of a claim
        that is 34.77 less the returned units, and the hospital was left owing a piastre it was never charged."""
        ph = self.sell(units=2)
        self.sell(units=1, owner="hospital", at="2026-01-10T11:00:00.000000Z")
        jan = hk.claim(self.db, self.ctx, "shibin", "2026-01-01", "2026-01-31")
        self.assertEqual(jan["due"], 3624)
        self.issue("2026-01-01", "2026-01-31")

        self.give_back(ph, 1, at="2026-02-10T10:00:00.000000Z")
        feb = self.issue("2026-02-01", "2026-02-28")["claim"]
        self.assertEqual(feb["previous_returns"]["due"], 1738)
        self.assertEqual(jan["due"] - feb["previous_returns"]["due"], 1886)

        self.give_back(ph, 1, at="2026-03-10T10:00:00.000000Z")
        mar = self.issue("2026-03-01", "2026-03-31")["claim"]
        # 17.38 on 287f01a: measured from the January claim's end again instead of from where February stopped
        self.assertEqual(mar["previous_returns"]["due"], 1739)
        self.assertEqual(jan["due"] - feb["previous_returns"]["due"] - mar["previous_returns"]["due"], 147)
        # what is left of the January claim is the hospital's invoice alone: 15.00 - 12.05 - half of 2.95
        self.assertEqual(jan["hospital"]["due"], 147)
        # and neither period reversed a return the other one had already taken
        self.assertFalse(set(feb["previous_returns"]["reversed"]) & set(mar["previous_returns"]["reversed"]))
        self.assertEqual(len(set(feb["previous_returns"]["reversed"]) | set(mar["previous_returns"]["reversed"])), 2)

    def test_a_return_is_recorded_on_the_claim_that_reversed_it(self):
        """The key itself: the claim's row keeps the returns it took off, so the next claim can tell what was already
        reversed. 287f01a kept only the two figures, nothing that says which returns they were."""
        ph = self.sell(units=2)
        self.issue("2026-01-01", "2026-01-31")
        self.give_back(ph, 1, at="2026-02-10T10:00:00.000000Z")
        feb = self.issue("2026-02-01", "2026-02-28")["claim"]
        rows = self.db.all("SELECT snapshot FROM hikma_claims ORDER BY created_at")
        kept = [json.loads(r["snapshot"])["previous_returns"] for r in rows]
        self.assertEqual(kept[0].get("reversed"), [])
        self.assertEqual(kept[1].get("reversed"), feb["previous_returns"]["reversed"])
        self.assertEqual(len(kept[1]["reversed"]), 1)


@unittest.skipUnless(hasattr(time, "tzset"), "needs a settable time zone (not on Windows)")
class TestTheClaimOfTheLocalDay(ReversalCase):
    def setUp(self):
        self._tz = os.environ.get("TZ")
        os.environ["TZ"] = "Africa/Cairo"
        time.tzset()
        super().setUp()

    def tearDown(self):
        super().tearDown()
        if self._tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self._tz
        time.tzset()

    def test_an_invoice_just_after_midnight_on_the_first_day_is_carried_by_the_claim(self):
        """00:30 local on 1 July 2026 in Cairo is 21:30 UTC on 30 June. The July claim charges that invoice (36.24
        together with the hospital's), so its return in August has to be measured on the whole claim: 18.86 -> 1.47
        is 17.39. On 287f01a the invoice was matched to the claim by its UTC day (30 June), found no claim, and the
        reversal was measured on the invoice alone: 17.38 - a piastre the July claim did charge."""
        ph = self.sell(units=1, at="2026-06-30T21:30:00.000000Z")
        self.sell(units=1, owner="hospital", at="2026-07-10T10:00:00.000000Z")
        jul = hk.claim(self.db, self.ctx, "shibin", "2026-07-01", "2026-07-31")
        self.assertEqual((jul["invoices"], jul["due"]), (2, 1886))
        self.issue("2026-07-01", "2026-07-31")
        self.give_back(ph, 1, at="2026-08-10T10:00:00.000000Z")
        aug = hk.claim(self.db, self.ctx, "shibin", "2026-08-01", "2026-08-31")
        self.assertEqual(aug["previous_returns"]["due"], 1739)
        self.assertEqual(jul["due"] - aug["previous_returns"]["due"], 147)


class TestAnotherHikmaCustomer(ReversalCase):
    def test_another_customers_claim_does_not_move_the_measurement(self):
        """P2 on v6: `_measured_from` read the branch's claims without the customer filter `_reversal_groups` uses, so
        when a branch carried claims of two Hikma customers (the branch's customer was changed and changed back) the
        other customer's claim became this one's measurement point. January's claim here is 36.24 and carries a
        two-strip pharmacy invoice; one strip comes back in February (this customer has no February claim) and the
        other in March. March has to measure its reversal from the January claim's own end, 1 February, where both
        strips were still there: 36.24 down to 18.86 is 17.38. The other customer's February claim ends 1 March, and
        measuring from there starts from a claim the February strip has already left: 18.86 down to 1.47, which is
        17.39 - a piastre that moved because of another customer's claim."""
        ph = self.sell(units=2)
        self.sell(units=1, owner="hospital", at="2026-01-10T11:00:00.000000Z")
        self.issue("2026-01-01", "2026-01-31")
        self.give_back(ph, 1, at="2026-02-10T10:00:00.000000Z")     # this customer has no February claim
        self.give_back(ph, 1, at="2026-03-10T10:00:00.000000Z")
        alone = hk.claim(self.db, self.ctx, "shibin", "2026-03-01", "2026-03-31")
        self.assertEqual(alone["previous_returns"]["due"], 1738)

        other = new_id()
        with self.db.transaction():
            self.db.execute("INSERT INTO customers (id, org_id, name, credit_limit, notes) VALUES (?,?,?,?,?)",
                            (other, self.ctx.org_id, "مستشفى تجربة تاني", 10_000_000, "كود إي ستوك: 50"))
        hk.save_settings(self.db, self.ctx, "shibin", other, 1_000_000)
        self.sell(units=1, cust=other, at="2026-02-10T10:00:00.000000Z")
        self.issue("2026-02-01", "2026-02-28")                 # the other customer's claim, same branch
        hk.save_settings(self.db, self.ctx, "shibin", self.cust, 1_000_000)

        after = hk.claim(self.db, self.ctx, "shibin", "2026-03-01", "2026-03-31")
        self.assertEqual(after["previous_returns"]["due"], 1738)     # 1739 on v6
        for k in ("due", "total", "net", "fingerprint"):
            self.assertEqual(after[k], alone[k])                    # the other customer's claim moved nothing
        self.assertEqual(after["previous_returns"]["due"], alone["previous_returns"]["due"])
