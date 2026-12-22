"""Hikma claim: days with the hospital's invoices are never left between two issued claims.

A claim could be issued starting days after the one before it ended. The invoices on the days in between were in
no claim, and no new claim could reach them afterwards (a period before the last issued claim is refused), so
they were billed only if somebody noticed. The claim now reports the gap and issuing it is refused while the gap
holds invoices; a gap with no invoices changes nothing. Synthetic data only."""
from datetime import date, timedelta

from app.core.errors import Conflict
from app.core.messages import day_read
from app.db import new_id
from app.reports import hikma_claim as hk
from tests.helpers import today
from tests.test_sales import SalesCase


class TestClaimGap(SalesCase):
    def setUp(self):
        super().setUp()
        self.cust = new_id()              # E-Stock customer code 50 = the Shibin branch by default
        with self.db.transaction():
            self.db.execute("INSERT INTO customers (id, org_id, name, credit_limit, notes) VALUES (?,?,?,?,?)",
                            (self.cust, self.ctx.org_id, "مستشفى تجربة شبين", 10_000_000, "كود إي ستوك: 50"))

    def sell(self, units):
        sid = self.s.create(self.ctx, self.cust)
        d = self.s.add_line(self.ctx, sid, self.pan, units=units)
        return self.s.complete(self.ctx, sid, on_credit=d["total"], safety_decisions=self.ack_all(sid))

    def day(self, back):
        return (date.fromisoformat(today()) - timedelta(days=back)).isoformat()

    def sell_on(self, back):
        d = self.sell(1)
        with self.db.transaction():      # noon UTC: the same local day in every time zone the suite runs in
            self.db.execute("UPDATE sales SET completed_at=? WHERE id=?", (f"{self.day(back)}T12:00:00.000000Z", d["id"]))
        return d

    def issue(self, first, last):
        r = hk.claim(self.db, self.ctx, "shibin", self.day(first), self.day(last))
        return hk.issue(self.db, self.ctx, "shibin", r["from"], r["to"], expected=r["fingerprint"])

    def claims(self):
        return self.db.one("SELECT count(*) n FROM hikma_claims WHERE org_id=?", (self.ctx.org_id,))["n"]

    def test_gap_with_an_invoice_is_reported_and_refused_at_issue(self):
        self.sell_on(15)
        self.issue(20, 10)
        self.sell_on(8)                                    # after the issued claim, before the next one's first day
        self.sell_on(3)
        r = hk.claim(self.db, self.ctx, "shibin", self.day(7), self.day(1))
        self.assertEqual(r["gap"], {"from": self.day(9), "to": self.day(8), "invoices": 1, "returns": 0})
        with self.assertRaises(Conflict) as e:
            hk.issue(self.db, self.ctx, "shibin", r["from"], r["to"], expected=r["fingerprint"])
        self.assertEqual(e.exception.code, "claim_gap")
        self.assertIn(day_read(self.day(9)), str(e.exception))       # the day to start the period from
        self.assertEqual(self.claims(), 1)                 # nothing recorded
        # the period started the day after the claim before it: no gap, both invoices in, and it is recorded
        whole = hk.claim(self.db, self.ctx, "shibin", self.day(9), self.day(1))
        self.assertIsNone(whole["gap"])
        self.assertEqual(whole["invoices"], 2)
        self.issue(9, 1)
        self.assertEqual(self.claims(), 2)

    def test_gap_without_invoices_is_reported_and_allowed(self):
        self.sell_on(15)
        self.issue(20, 10)
        self.sell_on(3)
        r = hk.claim(self.db, self.ctx, "shibin", self.day(7), self.day(1))
        self.assertEqual(r["gap"], {"from": self.day(9), "to": self.day(8), "invoices": 0, "returns": 0})
        self.issue(7, 1)
        self.assertEqual(self.claims(), 2)

    def test_first_claim_and_back_to_back_claims_have_no_gap(self):
        self.sell_on(15)
        first = hk.claim(self.db, self.ctx, "shibin", self.day(20), self.day(10))
        self.assertIsNone(first["gap"])
        self.issue(20, 10)
        self.assertIsNone(hk.claim(self.db, self.ctx, "shibin", self.day(9), self.day(1))["gap"])
