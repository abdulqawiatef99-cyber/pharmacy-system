"""Plan item 9, Instinct's two independent reviewers on dc36ff45 (16/12/2026): their probes, kept as tests. Synthetic
data only.

P1: what a claim that carried the counter line read is kept with it. Its snapshot lists the invoices it left out as
paid at the counter (`counter_store.settled`), and a later claim reads an invoice of that claim from the list, not from
the transfer proof's row, which a second review rewrites in place.
"""
import json
from datetime import timedelta

from app.reports import hikma_claim as hk
from app.sales import attachments
from tests import test_hikma_claim_counter_store as t1
from tests import test_hikma_claim_counter_store_review2 as t2
from tests.helpers import today

JAN, d = t2.JAN, t2.d


class Case(t1.CounterStoreCase):
    # the helpers only, not the classes: a class imported or subclassed here runs its tests here again
    _transfer_sale = t1.TestWalletNotReceived._transfer_sale
    _proof = t1.TestWalletNotReceived._proof
    _at, _issue, _ret = t2.Round2._at, t2.Round2._issue, t2.Round2._ret

    def _pending_proof(self, sid):
        self._proof(sid, "pending")
        return self.db.one("SELECT id FROM sale_attachments WHERE sale_id=?", (sid,))["id"]

    def _reviewed_after_the_claim(self, att, ok, amount=None):
        """A second review of the same proof, written after the claim the way the transfers screen writes it. A test
        runs inside one millisecond, so its time is moved a minute on: at the pharmacy it comes days later."""
        attachments.review(self.db, self.ctx, att, ok, note=None if ok else "الفلوس ماوصلتش", amount=amount)
        with self.db.transaction():
            self.db.execute("UPDATE sale_attachments SET reviewed_at=strftime('%Y-%m-%dT%H:%M:%fZ','now','+1 minute')"
                            " WHERE id=?", (att,))

    def _return_one(self, x):
        self.s.return_items(self.ctx, x["id"], {x["lines"][0]["id"]: 1}, refund_method="credit", reason="رجع")

    def _claim_b(self):
        return hk.claim(self.db, self.ctx, "shibin", d(JAN + timedelta(days=1)), today())


class WhatTheClaimRead(Case):
    def test_a_proof_reviewed_again_after_the_claim(self):
        """Their probe: switch on; a transfer invoice of 2 units, 38.00; its proof reviewed «ok, 19.00» before claim A,
        so A charges the invoice whole (34.77); the same proof reviewed «ماوصلتش» after A; one unit returned in B's
        days. A charged it, so B reverses that unit: 17.39. It reversed nothing: A's reading was rebuilt from the
        proof's row as it stands today, and that row no longer says what A saw."""
        self.turn_on()
        x = self._transfer_sale()
        self._at(x["id"], JAN)
        att = self._pending_proof(x["id"])
        attachments.review(self.db, self.ctx, att, True, amount=1900)
        a = self._issue(JAN, JAN)
        self.assertEqual((a["pharmacy"]["value"], a["paid_at_counter"], a["due"]), (3800, 0, 3477))
        self._reviewed_after_the_claim(att, False)
        self._return_one(x)
        b = self._claim_b()
        self.assertEqual((b["previous_returns"]["due"], b["due"]), (1739, -1739))

    def test_a_proof_confirmed_before_the_claim_and_questioned_after_it(self):
        """The other way: the proof confirmed in full before A, so A left the invoice out as paid; the same proof
        reviewed «ماوصلتش» after A; one unit returned in B's days. A charged nothing for it, so B reverses nothing."""
        self.turn_on()
        x = self._transfer_sale()
        self._at(x["id"], JAN)
        att = self._pending_proof(x["id"])
        attachments.review(self.db, self.ctx, att, True)
        a = self._issue(JAN, JAN)
        self.assertEqual((a["paid_at_counter"], a["due"]), (x["total"], 0))
        self._reviewed_after_the_claim(att, False)
        self._return_one(x)
        b = self._claim_b()
        self.assertEqual((b["previous_returns"]["due"], b["due"]), (0, 0))

    def test_the_claim_keeps_the_invoices_it_left_out(self):
        """A cash invoice (paid in full: left out) and a transfer invoice with «ماوصلتش» (charged) on A's day: A's
        snapshot lists the first only."""
        self.turn_on()
        cash = self.sell(1, cash=2000)
        x = self._transfer_sale()
        for sid in (cash["id"], x["id"]):
            self._at(sid, JAN)
        attachments.review(self.db, self.ctx, self._pending_proof(x["id"]), False, note="الفلوس ماوصلتش")
        self._issue(JAN, JAN)
        snap = json.loads(self.db.one("SELECT snapshot FROM hikma_claims WHERE date_from=?", (d(JAN),))["snapshot"])
        self.assertEqual(snap["counter_store"]["settled"], [cash["id"]])

    def test_a_claim_issued_off_keeps_no_list(self):
        """Off, the snapshot is the old one: nothing is added to it."""
        self.sell(1, cash=2000)
        with self.db.transaction():
            self.db.execute("UPDATE sales SET completed_at=? WHERE org_id=?", (d(JAN) + "T10:00:00.000Z",
                                                                             self.ctx.org_id))
        self._issue(JAN, JAN)
        snap = json.loads(self.db.one("SELECT snapshot FROM hikma_claims WHERE date_from=?", (d(JAN),))["snapshot"])
        self.assertNotIn("counter_store", snap)

    def test_a_carrying_claim_without_the_list_is_read_as_before(self):
        """A snapshot written before the list was kept: its invoices are read as before, from the proof as it stood at
        the claim's moment (the review before A is kept, so the return is reversed)."""
        self.turn_on()
        x = self._transfer_sale()
        self._at(x["id"], JAN)
        attachments.review(self.db, self.ctx, self._pending_proof(x["id"]), True, amount=1900)
        self._issue(JAN, JAN)
        with self.db.transaction():
            row = self.db.one("SELECT id, snapshot FROM hikma_claims WHERE date_from=?", (d(JAN),))
            snap = json.loads(row["snapshot"])
            snap["counter_store"].pop("settled")
            self.db.execute("UPDATE hikma_claims SET snapshot=? WHERE id=?", (json.dumps(snap), row["id"]))
        self._return_one(x)
        b = self._claim_b()
        self.assertEqual((b["previous_returns"]["due"], b["due"]), (1739, -1739))
