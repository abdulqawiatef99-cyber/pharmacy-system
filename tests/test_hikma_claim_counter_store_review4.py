"""Plan item 9, Instinct's two independent reviewers on dc36ff45 (16/12/2026): their probes, kept as tests. Synthetic
data only.

P1: what a claim that carried the counter line read is kept with it. Its snapshot lists the invoices it left out as
paid at the counter (`counter_store.settled`), and a later claim reads an invoice of that claim from the list, not from
the transfer proof's row, which a second review rewrites in place.
"""
import json
from datetime import timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.inventory import service as inv
from app.reports import hikma_claim as hk
from app.sales import attachments
from tests import test_hikma_claim_counter_store as t1
from tests import test_hikma_claim_counter_store_review2 as t2
from tests.helpers import today
from tests.test_sales import TODAY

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


class ReviewP2s(Case):
    def _free_lot_sold_in_cash(self):
        """A hospital lot loaded with no cost (0), one unit sold at 50.00 in cash on JAN."""
        item = cat.create_item(self.db, self.ctx, {"name_en": "Probe Free Vial", "public_price": 5000})
        with self.db.transaction():
            lot = inv.get_or_create_batch(self.db, self.ctx, item, "H0", (TODAY + timedelta(days=400)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=5, batch_id=lot, movement_type="purchase",
                              unit_cost=Decimal("0"))
        sid = self.s.create(self.ctx, self.cust)
        line = self.s.add_line(self.ctx, sid, item, units=1)
        sale = self.s.complete(self.ctx, sid, paid_cash=line["total"], on_credit=0, safety_decisions=self.ack_all(sid))
        with self.db.transaction():
            self.db.execute("UPDATE batches SET owner='hospital' WHERE id=?", (lot,))
        self._at(sale["id"], JAN)
        return sale

    def test_a_line_with_no_cost_is_counted_in_the_warning(self):
        """Reviewer P2: the line's item carried «من غير تكلفة», but the claim's own count of such lines left it out."""
        self._free_lot_sold_in_cash()
        off = hk.claim(self.db, self.ctx, "shibin", d(JAN), d(JAN))
        self.assertEqual((off["counter_store"]["due"], off["no_cost_lines"]), (2500, 0))     # off: not in the claim
        self.turn_on()
        on = hk.claim(self.db, self.ctx, "shibin", d(JAN), d(JAN))
        self.assertEqual([l["no_cost"] for l in on["counter_store"]["lines"]], [True])
        self.assertEqual((on["due"], on["no_cost_lines"]), (-2500, 1))

    def test_the_audit_row_of_a_regeneration_keeps_the_line_it_replaced(self):
        """Reviewer P2: the regeneration's audit row wrote the line in «after» but not in «before»."""
        self.turn_on()
        x = self.sell(2, cash=4000)
        self._at(x["id"], JAN)
        self._issue(JAN, JAN)
        aid = self.db.one("SELECT id FROM hikma_claims WHERE date_from=?", (d(JAN),))["id"]
        self._issue(JAN, JAN, regen=aid, note="تصحيح")
        row = self.db.one("SELECT before_json, after_json FROM audit_log WHERE action='hikma_claim.correct'"
                          " ORDER BY seq DESC LIMIT 1")
        before, after = json.loads(row["before_json"]), json.loads(row["after_json"])
        self.assertEqual(before["counter_store"], after["counter_store"])
        self.assertEqual(before["counter_store"]["due"], 3200)
