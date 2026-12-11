"""M-109 (Codex P2 on the just-merged claim): the periods are issued oldest first.

The claim measures an earlier period's returns from the end of the last claim issued before it (`_measured_from`), so
issuing March before February's left February's reversal out of March, and when February was issued afterwards there
was neither a refusal nor an update: both claims measured their reversal against the January claim, and the two took
34.76 of a 36.24 claim that should have left 1.47, so the hospital was left owing a piastre it was never charged.

Manager's decision (8/12/2026): issuing a claim for a period earlier than the last already-issued claim is rejected,
with a clear message that names the period and says what to do. Codex P2 on #711: the claim the message points at is
the FIRST one issued after the gap, not the last — widening the last one back would swallow the claims in between.

On the base commit b512ba5 sixteen of the eighteen fail (every test that expects the refusal) and the two that pass
there are the regression proofs: the oldest-first order, and regenerating an earlier claim. On the #711 head plus v11
(7dc5fee2) six fail, and each is one
of the two P3 fixes on v11: the message sent the owner to widen from the requested start instead of the day after the
claim before the gap (`test_a_request_for_part_of_the_gap_is_widened_from_the_day_after_the_previous_claim` and the
wording assertion in `test_the_refusal_names_the_skipped_period_and_the_route_that_works`), the new `widen_from` the
plainest shape now carries (`test_a_period_before_the_first_claim_is_widened_from_the_day_it_asks_for`), and the
overlap check that was still branch-scoped, so B's March was refused as A's
(`test_the_overlap_refusal_is_scoped_by_customer_too`); and the two 92-day tests, whose message that names an
impossible route did not exist yet. Synthetic data only.
"""
import json

from app.core.errors import Conflict
from app.db import new_id
from app.reports import hikma_claim as hk
from tests.test_api import H
from tests.helpers import OWNER_PW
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

    def three_claims(self):
        """January, March and April, each with one pharmacy strip, issued in order; February skipped."""
        self.sell(units=1)
        self.sell(units=1, at="2026-03-05T10:00:00.000000Z")
        self.sell(units=1, at="2026-04-05T10:00:00.000000Z")
        self.issue("2026-01-01", "2026-01-31")
        mar = self.issue("2026-03-01", "2026-03-31")["saved"]
        apr = self.issue("2026-04-01", "2026-04-30")["saved"]
        return mar, apr

    def test_the_february_claim_is_refused_after_march_is_issued(self):
        """The Codex finding: March is issued first, then February's. On b512ba5 the February claim was recorded
        without a word, both claims reversed 17.38 of the same January claim, and the hospital was left owing 1.48
        where its own invoice is 1.47.

        Codex H2 (10/12/2026) closed the shape this test used to build: a gap holding only a return is now refused at
        issue, so February here holds nothing and the return is March's. The guard's own assertion is unchanged -
        February, asked for after March was issued, is refused and nothing is recorded."""
        ph, jan = self.january()
        self.assertEqual(jan["due"], 3624)
        self.give_back(ph, 1, at="2026-03-10T10:00:00.000000Z")          # March's reversal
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
        """The manager's brief: a clear message that names the period and says what to do. It names the period he asked
        for and the claim to widen, and points at the route that can actually be taken — a regeneration of that claim
        from the skipped period's start — not at a claim for a period after the last one, which is not what he wants."""
        self.january()
        self.sell(units=1, at="2026-03-05T10:00:00.000000Z")
        self.issue("2026-03-01", "2026-03-31")
        with self.assertRaises(Conflict) as e:
            self.issue("2026-02-01", "2026-02-28")
        text = e.exception.message
        self.assertIn("من 2026-02-01 إلى 2026-02-28", text)               # the period he asked for
        self.assertIn("من 2026-03-01 إلى 2026-03-31", text)               # the claim issued after it
        self.assertIn("أعد توليد هذه المطالبة من 2026-02-01 واكتب السبب", text)   # what to do, from where
        self.assertEqual((e.exception.details["from"], e.exception.details["to"]), ("2026-03-01", "2026-03-31"))

    def test_a_request_for_part_of_the_gap_is_widened_from_the_day_after_the_previous_claim(self):
        """P3 on v11: January and March issued, 15-28 February asked for. The message sent the owner to widen March
        from the requested start — 15 February — which leaves 1-14 February in no claim and unclaimable for good,
        because every later request for those days meets the same guard. It names 1 February, the day after January
        ends, and the route widened from there covers the whole uncovered stretch."""
        self.january()
        self.sell(units=1, at="2026-03-05T10:00:00.000000Z")
        mar = self.issue("2026-03-01", "2026-03-31")["saved"]
        with self.assertRaises(Conflict) as e:
            self.issue("2026-02-15", "2026-02-28")
        text = e.exception.message
        self.assertIn("من 2026-02-15 إلى 2026-02-28", text)               # the period he asked for
        self.assertIn("من 2026-03-01 إلى 2026-03-31", text)               # the claim he widens
        self.assertIn("أعد توليد هذه المطالبة من 2026-02-01 واكتب السبب", text)   # not from 15 February
        self.assertNotIn("من 2026-02-15 واكتب السبب", text)
        self.assertEqual(e.exception.details["widen_from"], "2026-02-01")
        got = self.issue("2026-02-01", "2026-03-31", regen=mar["id"], note="توسيع مطالبة مارس على كل فبراير")
        self.assertEqual(got["saved"]["id"], mar["id"])
        self.assertEqual((got["saved"]["date_from"], got["saved"]["date_to"]), ("2026-02-01", "2026-03-31"))
        jan = self.db.one("SELECT date_to FROM hikma_claims WHERE date_from='2026-01-01'")
        self.assertEqual(jan["date_to"], "2026-01-31")                   # no day between the two is left out

    def test_a_period_before_the_first_claim_is_widened_from_the_day_it_asks_for(self):
        """No claim ends before the gap: there is no earlier day to cover, so the widening starts at the requested
        start itself."""
        self.january()
        with self.assertRaises(Conflict) as e:
            self.issue("2025-12-01", "2025-12-31")
        self.assertEqual(e.exception.details["widen_from"], "2025-12-01")
        self.assertIn("أعد توليد هذه المطالبة من 2025-12-01 واكتب السبب", e.exception.message)

    def test_the_message_names_the_first_claim_after_the_gap_not_the_last(self):
        """P2 on #711: January, March and April issued, February asked for. The refusal named April — the latest-ending
        claim — and sent the owner to widen April back to February, which would swallow March, already issued. It
        names March: widened back to 1 February it makes one claim for February and March and leaves April alone."""
        mar, apr = self.three_claims()
        with self.assertRaises(Conflict) as e:
            self.issue("2026-02-01", "2026-02-28")
        text = e.exception.message
        self.assertIn("من 2026-03-01 إلى 2026-03-31", text)               # the first claim after the gap
        self.assertNotIn("2026-04-01", text)                             # not the last issued one
        self.assertEqual(e.exception.details["claim_id"], mar["id"])
        self.assertNotEqual(e.exception.details["claim_id"], apr["id"])

    def test_the_two_claim_shape_still_names_the_claim_after_the_gap(self):
        """January and March issued, February asked for: March is both the first claim after the gap and the last
        issued, so the two readings agree and the message names it."""
        self.january()
        mar = self.issue("2026-03-01", "2026-03-31")["saved"]
        with self.assertRaises(Conflict) as e:
            self.issue("2026-02-01", "2026-02-28")
        self.assertEqual(e.exception.details["claim_id"], mar["id"])
        self.assertIn("من 2026-03-01 إلى 2026-03-31", e.exception.message)

    def test_a_period_before_the_first_claim_names_the_first_one(self):
        """January is the only claim and December of the year before is asked for: the first claim after that period is
        January, and the message names it."""
        self.january()
        with self.assertRaises(Conflict) as e:
            self.issue("2025-12-01", "2025-12-31")
        self.assertIn("من 2026-01-01 إلى 2026-01-31", e.exception.message)
        self.assertEqual((e.exception.details["from"], e.exception.details["to"]), ("2026-01-01", "2026-01-31"))

    def test_the_route_the_message_names_works(self):
        """The refusal sends the owner to a regeneration of the named claim with its period widened over the skipped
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

    def test_the_named_route_widens_the_first_claim_after_the_gap(self):
        """The route on the shape that broke it: January, March and April issued, February asked for and refused
        naming March, then March regenerated from 1 February. Same row, February and March in one claim, April
        untouched.

        Codex H2 (10/12/2026) closed the shape this test used to build: a gap that holds a return is refused at issue
        now, so February here holds nothing and March cannot be issued while it does. That the widened period carries
        a February return, and reverses it once, is
        `tests/test_codex_h2_hikma_gap_returns.test_the_widened_period_carries_the_return_and_nothing_is_lost`."""
        ph = self.sell(units=2)                                          # January
        self.sell(units=1, at="2026-03-05T10:00:00.000000Z")             # March
        self.sell(units=1, at="2026-04-05T10:00:00.000000Z")             # April
        self.issue("2026-01-01", "2026-01-31")
        mar = self.issue("2026-03-01", "2026-03-31")["saved"]
        apr = self.issue("2026-04-01", "2026-04-30")["saved"]
        with self.assertRaises(Conflict) as e:
            self.issue("2026-02-01", "2026-02-28")
        self.assertEqual(e.exception.details["claim_id"], mar["id"])
        got = self.issue("2026-02-01", "2026-03-31", regen=mar["id"], note="توسيع مطالبة مارس على فبراير")
        self.assertEqual(got["saved"]["id"], mar["id"])                  # the same row, widened
        self.assertEqual((got["saved"]["date_from"], got["saved"]["date_to"]), ("2026-02-01", "2026-03-31"))
        self.assertEqual(got["claim"]["invoices"], 1)                    # March's invoice; February had no sale
        rows = {r["id"]: dict(r) for r in self.db.all("SELECT * FROM hikma_claims")}
        self.assertEqual(len(rows), 3)                                   # nothing new was added
        self.assertEqual((rows[apr["id"]]["date_from"], rows[apr["id"]]["date_to"], rows[apr["id"]]["total"]),
                         (apr["date_from"], apr["date_to"], apr["total"]))     # April untouched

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

    def test_the_overlap_refusal_is_scoped_by_customer_too(self):
        """P3 on v11: `saved_claim` read the branch's rows without the customer, and it runs before the guard, so
        after a switch the old customer's claims blocked the new customer's claim with `claim_issued` naming a row
        that is not its own. A has January and March; the branch switches to B; B's February goes through, and so does
        B's March, which shares its days with A's March; back on A, February is still refused."""
        self.january()
        self.issue("2026-03-01", "2026-03-31")
        first = self.db.one("SELECT customer_id FROM hikma_claims WHERE date_from='2026-01-01'")["customer_id"]
        other = new_id()
        with self.db.transaction():
            self.db.execute("INSERT INTO customers (id, org_id, name, credit_limit, notes) VALUES (?,?,?,?,?)",
                            (other, self.ctx.org_id, "مستشفى تجربة شبين (عميل تاني)", 10_000_000, "كود إي ستوك: 50"))
        hk.save_settings(self.db, self.ctx, "shibin", other, hk.DEFAULT_ADVANCE)
        feb = self.issue("2026-02-01", "2026-02-28")["saved"]
        self.assertEqual(feb["customer_id"], other)
        mar = self.issue("2026-03-01", "2026-03-31")["saved"]           # A's March is another customer's row
        self.assertEqual(mar["customer_id"], other)
        self.assertEqual(len(self.db.all("SELECT id FROM hikma_claims WHERE date_from='2026-03-01'")), 2)
        hk.save_settings(self.db, self.ctx, "shibin", first, hk.DEFAULT_ADVANCE)
        with self.assertRaises(Conflict) as e:                           # A's own February, still refused
            self.issue("2026-02-01", "2026-02-28")
        self.assertEqual(e.exception.code, "claim_earlier_than_issued")
        self.assertEqual(e.exception.details["claim_id"],
                         self.db.one("SELECT id FROM hikma_claims WHERE date_from='2026-03-01'"
                                     " AND customer_id=?", (first,))["id"])

    def test_a_widening_past_the_three_month_limit_is_not_named_as_the_route(self):
        """Codex P2 at :481 on #711: April issued and December asked for. The message sent the owner to widen April
        back to December, and the period check refuses a claim longer than three months, so the route it named could
        never be saved. The message now says the widening is too long, names the earliest start the limit allows, and
        says plainly that the days before it cannot be covered by a claim at all."""
        self.sell(units=1, at="2026-04-05T10:00:00.000000Z")
        self.issue("2026-04-01", "2026-04-30")
        with self.assertRaises(Conflict) as e:
            self.issue("2025-12-01", "2025-12-31")
        self.assertEqual(e.exception.code, "claim_earlier_than_issued")
        text = e.exception.message
        self.assertIn("من 2026-04-01 إلى 2026-04-30", text)              # the claim it would widen
        self.assertIn("يتجاوز الحد الأقصى", text)                        # too long, said plainly
        self.assertNotIn("أعد توليد هذه المطالبة من 2025-12-01", text)   # and not named as the route
        self.assertEqual(e.exception.details["widen_from"], "2025-12-01")
        self.assertEqual(e.exception.details["earliest_start"], "2026-01-28")
        self.assertTrue(e.exception.details["widen_too_long"])
        self.assertIn("2026-01-28", text)                                # the longest widening there is
        self.assertEqual(self.db.all("SELECT id FROM hikma_claims WHERE date_from='2025-12-01'"), [])

    def test_a_widening_within_the_limit_still_names_the_route(self):
        """The same shape with the gap inside the three months: April issued and February asked for, then the boundary
        itself — a widening of exactly 92 days is still named and still saves, one day more is not named."""
        self.sell(units=1, at="2026-04-05T10:00:00.000000Z")
        apr = self.issue("2026-04-01", "2026-04-30")["saved"]
        with self.assertRaises(Conflict) as e:
            self.issue("2026-02-01", "2026-02-28")
        self.assertIn("أعد توليد هذه المطالبة من 2026-02-01 واكتب السبب", e.exception.message)
        self.assertNotIn("widen_too_long", e.exception.details)
        got = self.issue("2026-02-01", "2026-04-30", regen=apr["id"], note="توسيع مطالبة أبريل على فبراير ومارس")
        self.assertEqual((got["saved"]["date_from"], got["saved"]["date_to"]), ("2026-02-01", "2026-04-30"))
        with self.assertRaises(Conflict) as e:                            # exactly 92 days: still a route
            self.issue("2026-01-28", "2026-01-31")
        self.assertIn("أعد توليد هذه المطالبة من 2026-01-28 واكتب السبب", e.exception.message)
        with self.assertRaises(Conflict) as e:                            # one day more: no route
            self.issue("2026-01-27", "2026-01-31")
        self.assertIn("يتجاوز الحد الأقصى", e.exception.message)
        self.assertNotIn("أعد توليد هذه المطالبة من 2026-01-27", e.exception.message)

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
        recomputes March. The guard stops the wrong measurement; it does not undo a March already recorded.

        Codex H2 (10/12/2026): February can no longer hold that return and be skipped - the gap guard refuses March
        while it does - so February here holds nothing and the two returns of this shape are one, in March."""
        ph, jan = self.january()
        self.give_back(ph, 1, at="2026-03-10T10:00:00.000000Z")
        mar = self.issue("2026-03-01", "2026-03-31")["claim"]
        with self.assertRaises(Conflict):
            self.issue("2026-02-01", "2026-02-28")
        self.assertEqual(mar["previous_returns"]["due"], 1738)           # March's own return only
        self.assertEqual(jan["due"] - mar["previous_returns"]["due"], 1886)   # February's 17.38 is not reversed
        self.assertEqual(jan["hospital"]["due"], 147)                    # what the claim should come to


class TestTheRefusalOverHTTP(ReversalCase):
    """The same two steps over the API the screen calls, not only in-process: the preview answers 409 with the message
    naming March, and the regeneration it names goes through with the fingerprint the screen would send."""

    def setUp(self):
        super().setUp()
        from dataclasses import replace
        from starlette.testclient import TestClient
        from app import config
        from app.api.app import create_app
        from app.purchasing.service import Purchasing
        settings = replace(config.load(), upload_dir=self.tmp / "up", anthropic_api_key=None, data_dir=self.tmp,
                           backup_dir=self.tmp / "backups")
        self.c = TestClient(create_app(self.db, settings, Purchasing(self.db, settings)))
        r = self.c.post("/api/auth/login", json={"username": "owner", "password": OWNER_PW}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)

    def test_the_named_claim_and_its_widening_over_http(self):
        self.sell(units=1)
        self.sell(units=1, at="2026-03-05T10:00:00.000000Z")
        self.sell(units=1, at="2026-04-05T10:00:00.000000Z")
        mar_id = None
        for d1, d2 in (("2026-01-01", "2026-01-31"), ("2026-03-01", "2026-03-31"), ("2026-04-01", "2026-04-30")):
            shown = self.c.get(f"/api/reports/hikma-claim?branch=shibin&from={d1}&to={d2}", headers=H)
            self.assertEqual(shown.status_code, 200, shown.text)
            issued = self.c.post("/api/reports/hikma-claim/issue", headers=H,
                                 json={"branch": "shibin", "from": d1, "to": d2, "note": "",
                                       "expected": shown.json()["fingerprint"]})
            self.assertEqual(issued.status_code, 200, issued.text)
            if d1 == "2026-03-01":
                mar_id = issued.json()["saved"]["id"]
        refused = self.c.get("/api/reports/hikma-claim?branch=shibin&from=2026-02-01&to=2026-02-28", headers=H)
        self.assertEqual(refused.status_code, 409, refused.text)
        err = refused.json()["error"]
        self.assertEqual(err["code"], "claim_earlier_than_issued")
        self.assertIn("من 2026-03-01 إلى 2026-03-31", err["message"])
        self.assertNotIn("2026-04-01", err["message"])
        self.assertEqual(err["details"]["claim_id"], mar_id)
        blocked = self.c.post("/api/reports/hikma-claim/issue", headers=H,
                              json={"branch": "shibin", "from": "2026-02-01", "to": "2026-02-28", "note": "",
                                    "expected": "not-a-fingerprint"})
        self.assertEqual(blocked.status_code, 409, blocked.text)          # the write is refused too
        shown = self.c.get(f"/api/reports/hikma-claim?branch=shibin&from=2026-02-01&to=2026-03-31&regen={mar_id}",
                           headers=H)
        self.assertEqual(shown.status_code, 200, shown.text)
        got = self.c.post("/api/reports/hikma-claim/issue", headers=H,
                          json={"branch": "shibin", "from": "2026-02-01", "to": "2026-03-31", "regen": mar_id,
                                "note": "توسيع مطالبة مارس على فبراير", "expected": shown.json()["fingerprint"]})
        self.assertEqual(got.status_code, 200, got.text)
        saved = got.json()["saved"]
        self.assertEqual(saved["id"], mar_id)
        self.assertEqual((saved["date_from"], saved["date_to"]), ("2026-02-01", "2026-03-31"))
