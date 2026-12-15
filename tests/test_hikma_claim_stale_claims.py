"""Review of 15/12/2026 (Instinct, item 2): «تنبيه لما إجمالي مطالبة مسجلة يختلف عن إعادة حسابها».

A claim recorded before an invoice paid in full at the counter stopped being charged keeps the figures of the old
rule, and its returns reverse nothing until it is regenerated. The screen names such a claim from the figures
themselves: the stored total against the same days read today. The check is read only — it writes nothing, audits
nothing and re-issues nothing — and every guard stays where it is: a period already issued is still refused, and a
regeneration still asks for its written reason. Synthetic data only.
"""
import json
import time
import unittest
from pathlib import Path
from dataclasses import replace

from app.core.errors import Conflict, Forbidden, ValidationFailed
from app.core import people
from app.db import new_id
from app.reports import hikma_claim as hk
from app.sales import delivery_credit as dc
from tests.test_api import H
from tests.test_delivery_to_credit import REASON
from tests.test_owner_plan_priority_1_2 import PlanCase
from tests.test_sales import SalesCase

JAN = ("2026-01-01", "2026-01-31")
IN_JAN = "2026-01-05T10:00:00.000000Z"
PW = "Staff-Pass-2026"


class ClaimCase(SalesCase):
    def setUp(self):
        super().setUp()
        self.cust = new_id()
        with self.db.transaction():
            self.db.execute("INSERT INTO customers (id, org_id, name, credit_limit, notes) VALUES (?,?,?,?,?)",
                            (self.cust, self.ctx.org_id, "مستشفى تجربة شبين", 10_000_000, "كود إي ستوك: 50"))
        hk.save_settings(self.db, self.ctx, "shibin", self.cust, None)

    def sell(self, units=3, cash=0, day=IN_JAN):
        sid = self.s.create(self.ctx, self.cust)
        d = self.s.add_line(self.ctx, sid, self.pan, units=units)
        done = self.s.complete(self.ctx, sid, paid_cash=cash, on_credit=d["total"] - cash,
                               safety_decisions=self.ack_all(sid))
        if day:
            self.backdate(done["id"], day)
        return done

    def delivery(self, units=2, day=IN_JAN):
        """A delivery invoice paid in cash at the counter: the claim leaves it out whole (owner 14/12/2026)."""
        sid = self.s.create(self.ctx, self.cust)
        d = self.s.add_line(self.ctx, sid, self.pan, units=units)
        d = self.s.set_details(self.ctx, sid, {"kind": "delivery", "delivery": {"phone": "0100", "courier": "مندوب"}})
        done = self.s.complete(self.ctx, sid, payments=[{"method": "cash", "amount": d["total"]}],
                               safety_decisions=self.ack_all(sid))
        if day:
            self.backdate(done["id"], day)
        return done

    def backdate(self, sid, stamp):
        with self.db.transaction():
            self.db.execute("UPDATE sales SET completed_at=? WHERE id=?", (stamp, sid))

    def issue(self, d1=JAN[0], d2=JAN[1], note=""):
        r = hk.claim(self.db, self.ctx, "shibin", d1, d2)
        return hk.issue(self.db, self.ctx, "shibin", d1, d2, note=note, expected=r["fingerprint"])["saved"]

    def compare(self, d1=JAN[0], d2=JAN[1]):
        return hk.issued_claims(self.db, self.ctx, "shibin", d1, d2)["compare"]

    def rows(self, table):
        return self.db.one(f"SELECT count(*) n FROM {table}")["n"]


class TestTheComparison(ClaimCase):
    def test_a_claim_that_still_matches_says_nothing(self):
        self.sell(3)
        saved = self.issue()
        r = hk.issued_claims(self.db, self.ctx, "shibin", *JAN)
        self.assertEqual([c["id"] for c in r["claims"]], [saved["id"]])
        c = r["compare"]
        self.assertTrue(c["comparable"])
        self.assertFalse(c["changed"])
        self.assertEqual((c["delta"], c["fields"]), (0, []))
        self.assertEqual((c["stored"]["total"], c["fresh"]["total"]), (saved["total"], saved["total"]))
        self.assertTrue(c["figures_agree"])

    def test_an_invoice_moved_to_the_account_after_the_claim_names_the_difference(self):
        """The claim read the delivery as paid at the counter and charged nothing; it is corrected to credit after
        January was issued, so January must be regenerated to ask for it."""
        d = self.delivery()
        saved = self.issue()
        self.assertEqual(saved["total"], 0)
        time.sleep(0.01)                              # the correction is stamped after the issue
        dc.to_credit(self.db, self.ctx, d["id"], REASON)
        c = self.compare()
        self.assertTrue(c["comparable"])
        self.assertTrue(c["changed"])
        self.assertEqual(c["stored"]["total"], 0)
        self.assertGreater(c["fresh"]["total"], 0)
        self.assertEqual(c["delta"], c["fresh"]["total"])
        self.assertEqual(c["fields"], ["total", "due", "net"])     # the total, its due and the net it leaves
        self.assertEqual(c["fresh"]["invoices"], 1)                # the invoice was in the period's count all along

    def test_a_claim_recorded_under_the_old_rule_is_flagged_with_its_difference(self):
        """A row written before the counter-paid rule: its stored total still charges 1.00 the days no longer charge."""
        self.sell(3)
        saved = self.issue()
        snap = json.loads(saved["snapshot"])
        snap["pharmacy"]["due"] += 100                # what the old rule left in the row (synthetic)
        with self.db.transaction():
            self.db.execute("UPDATE hikma_claims SET total=total+100, due=due+100, net=net+100, snapshot=?"
                            " WHERE id=?", (json.dumps(snap, ensure_ascii=False), saved["id"]))
        c = self.compare()
        self.assertTrue(c["changed"])
        self.assertEqual(c["delta"], -100)
        self.assertEqual((c["stored"]["total"], c["fresh"]["total"]), (saved["total"] + 100, saved["total"]))
        self.assertTrue(c["figures_agree"])           # the row is self-consistent; only the days moved

    def test_the_period_given_must_cover_the_issued_claim(self):
        self.sell(3)
        self.issue()
        self.assertIsNone(self.compare("2026-02-01", "2026-02-28"))     # no issued claim there
        self.assertIsNone(self.compare("2026-01-31", "2026-01-01"))     # reversed dates: no read, no refusal
        self.assertIsNone(self.compare("2026-01-01", "2026-06-30"))     # longer than one claim
        self.assertIsNone(hk.issued_claims(self.db, self.ctx, "shibin")["compare"])   # no period: the list only


class TestTheReturnRecordedLater(ClaimCase):
    def test_a_return_of_an_invoice_inside_the_claim_does_not_move_it(self):
        """The return is recorded after January was issued and dated today: January's own days keep what they had
        (kept_at undoes later returns at the period end), and the later claim reverses it."""
        d = self.sell(3)
        self.issue()
        self.s.return_items(self.ctx, d["id"], {d["lines"][0]["id"]: 1}, refund_method="credit",
                            reason="مرتجع تجربة")
        c = self.compare()
        self.assertFalse(c["changed"])
        self.assertEqual((c["delta"], c["fields"]), (0, []))

    def test_a_return_dated_inside_the_issued_period_moves_it(self):
        """A return whose own date falls inside January (an imported or back-dated row): January's lines are net of
        it, so the stored total no longer matches and the claim is the one to regenerate."""
        d = self.sell(3)
        self.issue()
        ret = self.s.return_items(self.ctx, d["id"], {d["lines"][0]["id"]: 1}, refund_method="credit",
                                  reason="مرتجع تجربة")
        with self.db.transaction():
            self.db.execute("UPDATE sale_returns SET created_at='2026-01-20T10:00:00.000000Z' WHERE sale_id=?",
                            (d["id"],))
        self.assertTrue(ret)
        c = self.compare()
        self.assertTrue(c["changed"])
        self.assertLess(c["delta"], 0)
        self.assertLess(c["fresh"]["total"], c["stored"]["total"])


class TestReadOnlyAndGuards(ClaimCase):
    def test_the_check_writes_nothing_and_the_guards_stay(self):
        self.sell(3)
        saved = self.issue()
        tables = ("hikma_claims", "audit_log", "sale_returns", "customer_ledger", "sales")
        before = {t: self.rows(t) for t in tables}
        row_before = dict(self.db.one("SELECT * FROM hikma_claims WHERE id=?", (saved["id"],)))
        c = self.compare()
        self.assertTrue(c["comparable"])
        self.assertEqual({t: self.rows(t) for t in tables}, before)
        self.assertEqual(dict(self.db.one("SELECT * FROM hikma_claims WHERE id=?", (saved["id"],))), row_before)
        # the period is still refused, and only the written regeneration gets through
        with self.assertRaises(Conflict) as e:
            hk.claim(self.db, self.ctx, "shibin", *JAN)
        self.assertEqual(e.exception.code, "claim_issued")
        with self.assertRaises(Conflict) as e2:
            hk.issue(self.db, self.ctx, "shibin", *JAN, expected="x")
        self.assertEqual(e2.exception.code, "claim_issued")
        with self.assertRaises(ValidationFailed) as e3:
            hk.issue(self.db, self.ctx, "shibin", *JAN, regen=saved["id"], expected="x")
        self.assertIn("سبب إعادة توليد", e3.exception.message)
        self.assertEqual({t: self.rows(t) for t in tables}, before)

    def test_the_cost_permissions_are_the_claims_own(self):
        for missing in ("costs.read", "sales.totals"):
            with self.assertRaises(Forbidden):
                hk.issued_claims(self.db, replace(self.ctx, permissions=self.ctx.permissions - {missing}),
                                 "shibin", *JAN)

    def test_another_branch_has_no_claim_of_this_one(self):
        self.sell(3)
        self.issue()
        r = hk.issued_claims(self.db, self.ctx, "mitkhalaf", *JAN)
        self.assertEqual((r["claims"], r["compare"]), ([], None))

    def test_a_row_of_another_customer_is_not_compared(self):
        """The branch's customer changed: the old row is still listed, and the period is not read against the new
        customer's invoices (a regeneration would write today's customer onto the row)."""
        self.sell(3)
        saved = self.issue()
        other = new_id()
        with self.db.transaction():
            self.db.execute("INSERT INTO customers (id, org_id, name, credit_limit, notes) VALUES (?,?,?,?,?)",
                            (other, self.ctx.org_id, "مستشفى تاني", 10_000_000, "كود إي ستوك: 77"))
        hk.save_settings(self.db, self.ctx, "shibin", other, None)
        r = hk.issued_claims(self.db, self.ctx, "shibin", *JAN)
        self.assertEqual([c["id"] for c in r["claims"]], [saved["id"]])     # the list still shows the row
        self.assertEqual(r["claims"][0]["customer_id"], self.cust)
        self.assertIsNone(r["compare"])                                    # the guard's own lookup finds no row here
        # a row written with no customer (the guards treat it as every customer's): named, never compared
        with self.db.transaction():
            self.db.execute("UPDATE hikma_claims SET customer_id=NULL WHERE id=?", (saved["id"],))
        c = hk.issued_claims(self.db, self.ctx, "shibin", *JAN)["compare"]
        self.assertFalse(c["comparable"])
        self.assertEqual(c["why"], "customer_changed")
        self.assertIsNone(c["fresh"])

    def test_a_row_whose_own_figures_disagree_is_named(self):
        self.sell(3)
        saved = self.issue()
        with self.db.transaction():
            self.db.execute("UPDATE hikma_claims SET net=net+1 WHERE id=?", (saved["id"],))
        r = hk.issued_claims(self.db, self.ctx, "shibin", *JAN)
        self.assertFalse(r["claims"][0]["figures_agree"])
        self.assertFalse(r["compare"]["figures_agree"])
        with self.db.transaction():
            self.db.execute("UPDATE hikma_claims SET net=net-1, due=due+1 WHERE id=?", (saved["id"],))
        self.assertFalse(self.compare()["figures_agree"])                  # total and due are one figure


class TestIssuedClaimsAPI(PlanCase):
    def test_the_screen_reads_the_issued_claims_and_the_comparison(self):
        cust = self.call("POST", "/api/customers", 201, json={"name": "مستشفى تجربة"})["id"]
        self.call("PUT", "/api/settings/hikma-claim", json={"branch": "shibin", "customer_id": cust})
        self.assertEqual(self.call("GET", "/api/reports/hikma-claim/issued?branch=shibin"),
                         {"branch": "shibin", "customer_id": cust, "claims": [], "compare": None})
        r = hk.claim(self.db, self.ctx, "shibin", *JAN)
        saved = hk.issue(self.db, self.ctx, "shibin", *JAN, expected=r["fingerprint"])["saved"]
        out = self.call("GET", f"/api/reports/hikma-claim/issued?branch=shibin&from={JAN[0]}&to={JAN[1]}")
        self.assertEqual([c["id"] for c in out["claims"]], [saved["id"]])
        self.assertTrue(out["compare"]["comparable"])
        self.assertFalse(out["compare"]["changed"])
        self.assertEqual(out["compare"]["claim_id"], saved["id"])

    def test_the_cashier_is_refused(self):
        people.add_user(self.db, self.ctx, username="asst", full_name="A", password=PW, role_code="assistant")
        self.c.post("/api/auth/logout", headers=H)
        self.http_login("asst", PW)
        r = self.c.get("/api/reports/hikma-claim/issued?branch=shibin", headers=H)
        self.assertEqual(r.status_code, 403, r.text)


class TestTheClaimScreen(unittest.TestCase):
    """The screen side: the block screen says the stored total beside the same days read today, and the branch's
    issued claims are listed and compared one at a time (read as text, like the other screen tests)."""
    JS = (Path(__file__).resolve().parent.parent / "app/web/app.js").read_text(encoding="utf-8")
    EN = (Path(__file__).resolve().parent.parent / "app/web/i18n-en.js").read_text(encoding="utf-8")

    def block(self):
        js = self.JS[self.JS.index("async function viewHikmaClaim"):]
        return js[:js.index("\n}\n")]

    def test_the_block_screen_names_the_difference_before_regenerating(self):
        b = self.block()
        self.assertIn("/api/reports/hikma-claim/issued?branch=", b)
        self.assertIn('id="hkStale"', b)
        self.assertIn("c.changed", b)
        self.assertIn("c.figures_agree", b)
        self.assertIn("راجع الفرق قبل ما تعيد التوليد.", b)

    def test_the_issued_claims_are_listed_and_compared_one_at_a_time(self):
        b = self.block()
        self.assertIn("المطالبات المسجلة للفرع (", b)
        self.assertIn("drawIssued", b)
        self.assertIn("data-cmp", b)
        self.assertIn("افتح وأعد التوليد", b)
        self.assertIn("setDmy($(\"#hkF\"), c.from)", b)          # opening the period goes through the block screen

    def test_the_new_labels_have_english(self):
        for ar in ("قارن", "افتح وأعد التوليد", "آخر تسجيل", "مفيش مطالبات مسجلة للفرع ده.", "مش ممكن تتقارن دلوقتي."):
            self.assertIn(f'"{ar}":', self.EN)


if __name__ == "__main__":
    unittest.main()
