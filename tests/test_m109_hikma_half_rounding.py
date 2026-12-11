"""M-109: the Hikma claim's half-margin is rounded once, on the claim's total — never per line and never per store —
and a period that was issued is not produced again by itself, so an old period's returns are never deducted twice.

Every test here fails on c1ca8145 (see each test's comment): the first two because the half was rounded once per
store, the rest because nothing recorded an issued claim at all. The v2 tests (M1, M2, the reason, the permission,
the audit) also fail on the v1 patch, which is what they were written for.
"""
import inspect
import json
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from app.db import new_id
from app.inventory import service as inv
from app.reports import hikma_claim as hk
from tests.helpers import today
from tests.test_hospital_store import Base


class TestOneRounding(Base):
    def setUp(self):
        super().setUp()
        self.on()
        # the hospital's own store: one unit at cost 12.05, sold at 30.00 a pack (15.00 a strip) -> margin 2.95 (odd)
        self.load(units=1, cost="12.05", price=3000)

    def sell_both(self):
        """One invoice of the hospital's stock and one of the pharmacy's: margins 2.95 and 3.23."""
        sid = self.s.create(self.ctx, self.cust)
        self.s.set_details(self.ctx, sid, {"stock_owner": "hospital", "hikma_branch": "shibin"})
        d = self.s.add_line(self.ctx, sid, self.pan, units=1)
        self.s.complete(self.ctx, sid, on_credit=d["total"], safety_decisions=self.ack_all(sid))
        sid = self.s.create(self.ctx, self.cust)
        d = self.s.add_line(self.ctx, sid, self.pan, units=1)
        self.s.complete(self.ctx, sid, on_credit=d["total"], safety_decisions=self.ack_all(sid))

    def test_the_half_is_rounded_once_on_the_claim_total(self):
        self.sell_both()
        r = hk.claim(self.db, self.ctx, "shibin", today(), today())
        ph, ho = r["pharmacy"], r["hospital"]
        # the pharmacy's strip keeps the moving average the hospital's opening left behind (15.769231)
        self.assertEqual((ph["value"], ph["cost"], ph["margin"]), (1900, 1577, 323))
        self.assertEqual((ho["value"], ho["cost"], ho["margin"]), (1500, 1205, 295))
        # exact: 19.00 - 3.23/2 + 2.95/2 = 18.86, rounded once on the total
        self.assertEqual(r["due"], 1886)
        # one rounding per store takes 1.62 and 1.48 and leaves 18.85: the piastre the claim used to lose
        self.assertNotEqual(r["due"], 1885)
        # the two stores still add up to the total the hospital is asked for
        self.assertEqual(ph["due"] + ho["due"] - r["previous_returns"]["due"], r["due"])
        self.assertEqual((ph["due"], ph["hospital_half"]), (1738, 162))
        self.assertEqual((ho["due"], ho["hospital_half"]), (148, 147))

    def test_the_lines_add_up_to_their_store_total(self):
        """Three lines whose cost has half a piastre each: rounding each line on its own gave a sheet whose lines did
        not add up to its own total (3 x 6.06 = 18.18 against a total of 18.17)."""
        items = [cat.create_item(self.db, self.ctx, {"name_en": f"Fraction {i}", "public_price": 1000})
                 for i in range(3)]
        with self.db.transaction():
            for it in items:
                inv.post_movement(self.db, self.ctx, item_id=it, qty_delta=1, movement_type="opening",
                                  unit_cost=Decimal("6.055"))
        sid = self.s.create(self.ctx, self.cust)
        for it in items:
            self.s.add_line(self.ctx, sid, it, units=1)
        d = self.s.get(self.ctx, sid)
        self.s.complete(self.ctx, sid, on_credit=d["total"], safety_decisions=self.ack_all(sid))
        ph = hk.claim(self.db, self.ctx, "shibin", today(), today())["pharmacy"]
        self.assertEqual(ph["cost"], 1817)                       # 18.165 rounded half up, once
        self.assertEqual(sum(l["cost"] for l in ph["lines"]), ph["cost"])
        self.assertEqual(sum(l["margin"] for l in ph["lines"]), ph["margin"])
        self.assertEqual([l["cost"] for l in ph["lines"]], [606, 606, 605])


class TestIssuedClaim(Base):
    def setUp(self):
        super().setUp()
        # Codex H4 (10/12/2026): one customer per branch; Mit Khalaf gets a customer of its own
        other = new_id()
        with self.db.transaction():
            self.db.execute("INSERT INTO customers (id, org_id, name, credit_limit, notes) VALUES (?,?,?,?,?)",
                            (other, self.ctx.org_id, "مستشفى تجربة ميت خلف", 10_000_000, "كود إي ستوك: 10"))
        # Codex H8 (10/12/2026): the advance is the agreed 10,000 a branch, not a per-branch setting; this saved
        # 500,000 here, a figure the settings no longer accept
        hk.save_settings(self.db, self.ctx, "mitkhalaf", other)
        d = self.sell(2)
        with self.db.transaction():      # the sale belongs to an earlier period, its return to this one
            self.db.execute("UPDATE sales SET completed_at='2026-01-05T10:00:00.000000Z' WHERE id=?", (d["id"],))
        self.s.return_items(self.ctx, d["id"], {d["lines"][0]["id"]: 1}, refund_method="credit", reason="test")
        # Codex H6 (10/12/2026): only an invoice a claim carried is reversed, so January's claim is issued here
        jan = hk.claim(self.db, self.ctx, "shibin", "2026-01-01", "2026-01-31")
        hk.issue(self.db, self.ctx, "shibin", "2026-01-01", "2026-01-31", expected=jan["fingerprint"])
        with self.db.transaction():      # the return falls inside the period, which ends yesterday (H5)
            self.db.execute("UPDATE sale_returns SET created_at=? WHERE rowid=(SELECT max(rowid) FROM sale_returns"
                            " WHERE org_id=? AND sale_id=?)",
                            ((date.fromisoformat(today()) - timedelta(days=1)).isoformat() + "T12:00:00.000000Z",
                             self.ctx.org_id, d["id"]))

    def sell(self, units):
        sid = self.s.create(self.ctx, self.cust)
        d = self.s.add_line(self.ctx, sid, self.pan, units=units)
        return self.s.complete(self.ctx, sid, on_credit=d["total"], safety_decisions=self.ack_all(sid))

    def in_period(self, sale):
        """The sale's day: inside the period, which ends yesterday (Codex H5 refuses a period whose last day is
        still open, so a sale made now would be outside it)."""
        with self.db.transaction():
            self.db.execute("UPDATE sales SET completed_at=? WHERE id=?",
                            ((date.fromisoformat(today()) - timedelta(days=1)).isoformat()
                             + "T10:00:00.000000Z", sale["id"]))

    def period(self, days=7):
        """Ends yesterday: Codex H5 (10/12/2026) refuses to record a period whose last day has not ended."""
        t = date.fromisoformat(today())
        return (t - timedelta(days=days + 1)).isoformat(), (t - timedelta(days=1)).isoformat()

    def claims(self):
        """The rows these tests count: the January claim `setUp` issues is not one of them (Codex H6 needs it so the
        return has a claim to come off)."""
        return [r["id"] for r in self.db.all("SELECT id FROM hikma_claims WHERE date_from<>'2026-01-01'")]

    def issue(self, d1, d2, branch="shibin", regen=None, shown=None, **kw):
        """What the screen does: show the claim, then record the figures it showed.

        The fingerprint argument exists only from v2. On v1 the same call is made without it, so these tests fail
        there for the behaviour they are about (a row taking another period's figures, figures saved unseen) and not
        because an argument is missing."""
        r = shown if shown is not None else hk.claim(self.db, self.ctx, branch, d1, d2, regen=regen)
        if "expected" in inspect.signature(hk.issue).parameters:
            kw["expected"] = r["fingerprint"]
        return hk.issue(self.db, self.ctx, branch, d1, d2, regen=regen, **kw)

    def test_an_issued_period_is_not_produced_again_by_itself(self):
        d1, d2 = self.period()
        first = self.issue(d1, d2)
        saved = first["saved"]
        self.assertGreater(first["claim"]["previous_returns"]["due"], 0)     # the old sale's return came off
        with self.assertRaises(Conflict) as e:
            hk.claim(self.db, self.ctx, "shibin", d1, d2)
        self.assertEqual(e.exception.code, "claim_issued")
        self.assertEqual(e.exception.details["claim_id"], saved["id"])
        with self.assertRaises(Conflict):            # a day that overlaps it is refused too, so a half-month claim
            hk.claim(self.db, self.ctx, "shibin", d2, d2)                  # cannot deduct the same return again
        # Codex H4 (10/12/2026): the other branch has its own customer now, so the same return cannot be deducted
        # there at all - the arithmetic that would double it is out of reach by construction
        self.assertEqual(hk.claim(self.db, self.ctx, "mitkhalaf", d1, d2)["previous_returns"]["due"], 0)
        # the explicit procedure opens it, and shows which claim it is correcting
        self.assertEqual(hk.claim(self.db, self.ctx, "shibin", d1, d2, regen=saved["id"])["saved"]["id"], saved["id"])

    def test_a_correction_needs_a_reason_and_deducts_the_return_once(self):
        d1, d2 = self.period()
        first = self.issue(d1, d2)
        with self.assertRaises(ValidationFailed):
            self.issue(d1, d2, note="", regen=first["saved"]["id"])
        again = self.issue(d1, d2, note="مطالبة الشهر اتصلحت", regen=first["saved"]["id"])
        self.assertEqual(again["claim"]["previous_returns"]["due"], first["claim"]["previous_returns"]["due"])
        self.assertEqual(again["claim"]["due"], first["claim"]["due"])
        self.assertEqual(again["saved"]["id"], first["saved"]["id"])          # the same row, corrected
        self.assertEqual(again["saved"]["note"], "مطالبة الشهر اتصلحت")
        self.assertEqual(len(self.claims()), 1)

    def test_a_one_character_reason_is_not_a_reason(self):
        """v2: the reason was only checked for being non-empty, so «x» opened an issued period."""
        d1, d2 = self.period()
        first = self.issue(d1, d2)
        with self.assertRaises(ValidationFailed):
            self.issue(d1, d2, note="x", regen=first["saved"]["id"])

    def test_regenerating_another_period_does_not_touch_an_old_claim(self):
        """M1 on v1: `issue(regen=<other claim>)` updated that row with this period's figures and left its own days
        in place, so one period's money sat on another period's row and both could deduct the same return."""
        d1, d2 = self.period()
        first = self.issue(d1, d2)
        before = dict(first["saved"])
        other = (date.fromisoformat(d2) + timedelta(days=1)).isoformat()
        with self.assertRaises(Conflict) as e:
            self.issue(other, other, regen=before["id"], note="إعادة توليد فترة مجاورة")
        self.assertEqual(e.exception.code, "claim_regen_other")
        row = dict(self.db.one("SELECT * FROM hikma_claims WHERE id=?", (before["id"],)))
        self.assertEqual((row["date_from"], row["date_to"], row["total"], row["due"]),
                         (before["date_from"], before["date_to"], before["total"], before["due"]))
        self.assertEqual(len(self.claims()), 1)   # and nothing was issued for `other`
        self.assertEqual(hk.claim(self.db, self.ctx, "shibin", other, other)["saved"], None)

    def test_regenerating_a_period_that_swallows_a_second_issued_claim_is_refused(self):
        """P1 on v3: the regeneration wrote the form's dates onto its row without checking them against the branch's
        other issued claims, so one claim could be widened over a second one and the days the two shared could
        deduct a return twice - the module's own promise («two issued claims of one branch never overlap») broken."""
        t = date.fromisoformat(today())
        a1, a2 = (t - timedelta(days=10)).isoformat(), (t - timedelta(days=7)).isoformat()
        b1, b2 = (t - timedelta(days=4)).isoformat(), (t - timedelta(days=1)).isoformat()
        a = self.issue(a1, a2)["saved"]
        b = self.issue(b1, b2)["saved"]
        self.assertEqual(len(self.claims()), 2)
        with self.assertRaises(Conflict) as e:       # a regeneration asked for a period that covers both claims
            hk.claim(self.db, self.ctx, "shibin", a1, b2, regen=a["id"])
        self.assertEqual(e.exception.code, "claim_regen_overlap")
        self.assertEqual(e.exception.details["claim_id"], b["id"])
        self.assertEqual((e.exception.details["from"], e.exception.details["to"]), (b1, b2))
        with self.assertRaises(Conflict) as e:       # and the write is refused, not only the read
            self.issue(a1, b2, regen=a["id"], note="إعادة توليد بتغطي مطالبتين")
        self.assertEqual(e.exception.code, "claim_regen_overlap")
        rows = {r["id"]: dict(r) for r in self.db.all("SELECT * FROM hikma_claims"
                                                      " WHERE date_from<>'2026-01-01'")}
        self.assertEqual(len(rows), 2)               # neither row moved
        self.assertEqual((rows[a["id"]]["date_from"], rows[a["id"]]["date_to"]), (a1, a2))
        self.assertEqual((rows[b["id"]]["date_from"], rows[b["id"]]["date_to"]), (b1, b2))
        again = self.issue(a1, a2, regen=a["id"], note="تصحيح إجمالي المطالبة")   # its own days still correctable
        self.assertEqual(again["saved"]["id"], a["id"])

    def test_issue_refuses_figures_that_changed_since_the_screen(self):
        """M2 on v1: the issue recomputed the claim and saved it, so a sale landing between showing and saving was
        recorded without the owner ever seeing it."""
        d1, d2 = self.period()
        shown = hk.claim(self.db, self.ctx, "shibin", d1, d2)
        self.in_period(self.sell(1))                     # a sale lands before the owner presses save
        try:
            self.issue(d1, d2, shown=shown)
        except Conflict as e:
            self.assertEqual(e.code, "claim_changed")
        else:
            self.fail("figures the owner never saw were recorded")
        self.assertEqual(self.claims(), [])
        fresh = hk.claim(self.db, self.ctx, "shibin", d1, d2)
        if "fingerprint" in fresh:                       # v2 only: the screen can tell the two apart
            self.assertNotEqual(fresh["fingerprint"], shown["fingerprint"])
        self.issue(d1, d2)                               # what he sees now is what gets recorded

    def test_issuing_needs_the_write_permission(self):
        """v1 gated the write with costs.read + sales.totals: the two read permissions of the report."""
        d1, d2 = self.period()
        r = hk.claim(self.db, self.ctx, "shibin", d1, d2)
        expected = ({"expected": r["fingerprint"]}
                    if "expected" in inspect.signature(hk.issue).parameters else {})
        with self.assertRaises(Forbidden):
            hk.issue(self.db, replace(self.ctx, permissions=self.ctx.permissions - {"settings.manage"}),
                     "shibin", d1, d2, **expected)

    def test_the_audit_keeps_the_figures_before_and_after(self):
        d1, d2 = self.period()
        first = self.issue(d1, d2)
        self.in_period(self.sell(1))
        self.issue(d1, d2, note="فاتورة اتضافت بعد الإصدار", regen=first["saved"]["id"])
        row = self.db.one("SELECT before_json, after_json FROM audit_log WHERE action='hikma_claim.correct'"
                          " ORDER BY seq DESC LIMIT 1")
        before, after = json.loads(row["before_json"]), json.loads(row["after_json"])
        self.assertEqual(sorted(before), ["advance", "due", "from", "hospital", "net", "note", "pharmacy",
                                          "previous_returns", "to", "total"])       # v1 kept four of these
        self.assertEqual(before["total"], first["saved"]["total"])
        self.assertNotEqual(after["total"], before["total"])
        for side in (before, after):
            self.assertIn("pharmacy", side)
            self.assertIn("due", side["pharmacy"])
            self.assertIn("previous_returns", side)
        self.assertEqual(after["note"], "فاتورة اتضافت بعد الإصدار")


class TestV5On48178ec(Base):
    """The two P1/P2 Codex found after v4 was applied (48178ec): the claim row was read back by its id alone, and a
    return was reversed on the invoice it came from instead of on the whole claim that carried it. Every test here
    fails on 48178ec."""

    def setUp(self):
        super().setUp()
        self.on()
        # the hospital's own store: one unit at cost 12.05, sold at 30.00 a pack (15.00 a strip) -> margin 2.95 (odd)
        self.load(units=1, cost="12.05", price=3000)

    def sell_both(self):
        """One invoice of the hospital's stock and one of the pharmacy's: margins 2.95 and 3.23."""
        sid = self.s.create(self.ctx, self.cust)
        self.s.set_details(self.ctx, sid, {"stock_owner": "hospital", "hikma_branch": "shibin"})
        d = self.s.add_line(self.ctx, sid, self.pan, units=1)
        ho = self.s.complete(self.ctx, sid, on_credit=d["total"], safety_decisions=self.ack_all(sid))
        sid = self.s.create(self.ctx, self.cust)
        d = self.s.add_line(self.ctx, sid, self.pan, units=1)
        ph = self.s.complete(self.ctx, sid, on_credit=d["total"], safety_decisions=self.ack_all(sid))
        return ph, ho

    def period(self, days=7):
        """Ends yesterday: Codex H5 (10/12/2026) refuses to record a period whose last day has not ended."""
        t = date.fromisoformat(today())
        return (t - timedelta(days=days + 1)).isoformat(), (t - timedelta(days=1)).isoformat()

    def issue(self, d1, d2, branch="shibin", regen=None, **kw):
        r = hk.claim(self.db, self.ctx, branch, d1, d2, regen=regen)
        return hk.issue(self.db, self.ctx, branch, d1, d2, regen=regen, expected=r["fingerprint"], **kw)

    def test_a_return_is_reversed_on_the_whole_claim_it_was_issued_in(self):
        """P2 on v4: the reversal was measured on the returned invoice alone, so the earlier claim's one rounding could
        land on another piastre. January's claim here carries both stores' invoices and is 18.86; without the returned
        pharmacy invoice it is 1.47 (the hospital's 2.95 margin less its half), so the reversal has to be 17.39 and
        January less the reversal has to be 1.47 exactly. Reversing the invoice on its own gives 17.38 (19.00 less
        half of 3.23), which leaves the hospital's store a piastre the earlier claim never charged it."""
        ph, ho = self.sell_both()
        with self.db.transaction():
            for d in (ph, ho):
                self.db.execute("UPDATE sales SET completed_at='2026-01-10T10:00:00.000000Z' WHERE id=?", (d["id"],))
        jan = hk.claim(self.db, self.ctx, "shibin", "2026-01-01", "2026-01-31")
        self.assertEqual(jan["due"], 1886)
        self.issue("2026-01-01", "2026-01-31")
        self.s.return_items(self.ctx, ph["id"], {ph["lines"][0]["id"]: 1}, refund_method="credit", reason="test")
        now = hk.claim(self.db, self.ctx, "shibin", today(), today())
        self.assertEqual(now["previous_returns"]["due"], 1739)
        self.assertEqual(jan["due"] - now["previous_returns"]["due"], 147)

    def test_the_claim_is_read_back_inside_its_org(self):
        """P1 on v4: the row was read back after the write by its id alone, without the org filter every query
        touching pharmacy data carries (AGENTS.md). It is the same row only while ids never repeat, so the save is
        run and the statements it reads the claim back with are checked."""
        from unittest.mock import patch
        seen: list[str] = []
        real = self.db.one

        def spy(sql, params=()):
            seen.append(sql)
            return real(sql, params)

        d1, d2 = self.period()
        with patch.object(self.db, "one", side_effect=spy):
            first = self.issue(d1, d2)
            again = self.issue(d1, d2, regen=first["saved"]["id"], note="اتصلحت")
        reads = [s for s in seen if "FROM hikma_claims" in s and " id=?" in s]
        self.assertGreaterEqual(len(reads), 2)           # the issue reads it back, and so does the correction
        for sql in reads:
            self.assertIn("org_id=?", sql)
        self.assertEqual(again["saved"]["id"], first["saved"]["id"])


from tests.test_owner_plan_priority_1_2 import PlanCase          # noqa: E402


class TestIssuedClaimScreen(PlanCase):
    def test_the_screen_issues_and_is_blocked(self):
        cust = self.call("POST", "/api/customers", 201, json={"name": "مستشفى تجربة"})["id"]
        self.call("PUT", "/api/settings/hikma-claim", json={"branch": "shibin", "customer_id": cust, "advance": 1000000})
        # Codex H5 (10/12/2026): a period whose last day is still open cannot be recorded, so the screen's
        # period here ends yesterday
        yesterday = (date.fromisoformat(self.today) - timedelta(days=1)).isoformat()
        q = f"branch=shibin&from={yesterday}&to={yesterday}"
        shown = self.call("GET", f"/api/reports/hikma-claim?{q}")
        body = {"branch": "shibin", "from": yesterday, "to": yesterday, "note": ""}
        self.call("POST", "/api/reports/hikma-claim/issue", 422, json=body)                    # no fingerprint
        r = self.call("POST", "/api/reports/hikma-claim/issue", 200, json={**body, "expected": shown["fingerprint"]})
        self.assertTrue(r["saved"]["id"])
        self.call("GET", f"/api/reports/hikma-claim?{q}", 409)
        got = self.call("GET", f"/api/reports/hikma-claim?{q}&regen={r['saved']['id']}", 200)
        self.assertEqual(got["saved"]["id"], r["saved"]["id"])
        self.call("POST", "/api/reports/hikma-claim/issue", 422,
                  json={**body, "regen": r["saved"]["id"], "expected": got["fingerprint"]})

    def test_the_api_refuses_a_regeneration_that_covers_a_second_issued_claim(self):
        """P1 on v3, on the API the reviewer used: issue A, issue B, then ask for a regeneration of A over a period
        that covers both -> 409 naming the other claim, and the write is refused too."""
        cust = self.call("POST", "/api/customers", 201, json={"name": "مستشفى تجربة"})["id"]
        self.call("PUT", "/api/settings/hikma-claim", json={"branch": "shibin", "customer_id": cust, "advance": 1000000})
        t = date.fromisoformat(self.today)
        a1, a2, b1, b2 = [(t - timedelta(days=n)).isoformat() for n in (10, 7, 4, 1)]
        ids = []
        for d1, d2 in ((a1, a2), (b1, b2)):
            shown = self.call("GET", f"/api/reports/hikma-claim?branch=shibin&from={d1}&to={d2}")
            r = self.call("POST", "/api/reports/hikma-claim/issue", 200,
                          json={"branch": "shibin", "from": d1, "to": d2, "note": "", "expected": shown["fingerprint"]})
            ids.append(r["saved"]["id"])
        self.call("GET", f"/api/reports/hikma-claim?branch=shibin&from={a1}&to={b2}&regen={ids[0]}", 409)
        self.call("POST", "/api/reports/hikma-claim/issue", 409,
                  json={"branch": "shibin", "from": a1, "to": b2, "regen": ids[0],
                        "note": "إعادة توليد بتغطي مطالبتين"})
