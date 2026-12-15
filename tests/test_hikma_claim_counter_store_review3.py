"""Plan item 9, the builder's own check before the PR (16/12/2026): its probes, kept as tests. Synthetic data only.

F1: an invoice an issued claim already read is read the way that claim read it. A wallet transfer counts for what came
in only if that claim carried the counter line (it was issued with the switch on, and its snapshot says so); today's
switch decides only for an invoice no claim has read yet.

F2: a claim that carried the line keeps where its own put-back window started (`counter_store.from` in its snapshot).
A fresh read of an issued claim (a regeneration, or «قارن») stops its window only where a later carrying claim's window
began, so in plain use (A, then B putting back 16.00, then C) B keeps its 16.00. A snapshot without `from` is read
from the other claims as they are stored.
"""
import json
from datetime import timedelta

from app.reports import hikma_claim as hk
from app.sales import attachments
from app.sales.service import local_day_bounds
from tests import test_hikma_claim_counter_store as t1
from tests import test_hikma_claim_counter_store_review2 as t2
from tests.helpers import today

JAN, d = t2.JAN, t2.d


class Case(t1.CounterStoreCase):
    # the helpers only, not the classes: a class imported or subclassed here runs its tests here again
    _transfer_sale = t1.TestWalletNotReceived._transfer_sale
    _proof = t1.TestWalletNotReceived._proof
    _at, _issue, _ret = t2.Round2._at, t2.Round2._issue, t2.Round2._ret

    def _not_received(self, sid):
        """«الفلوس ماوصلتش», written by the reviewer the way the transfers screen writes it."""
        self._proof(sid, "pending")
        att = self.db.one("SELECT id FROM sale_attachments WHERE sale_id=?", (sid,))["id"]
        attachments.review(self.db, self.ctx, att, False, note="الفلوس ماوصلتش")

    def _wallet_claim_a(self):
        """A transfer invoice of 2 units on JAN, marked «ماوصلتش», and claim A issued for JAN."""
        x = self._transfer_sale()
        self._at(x["id"], JAN)
        self._not_received(x["id"])
        a = hk.claim(self.db, self.ctx, "shibin", d(JAN), d(JAN))
        hk.issue(self.db, self.ctx, "shibin", d(JAN), d(JAN), expected=a["fingerprint"])
        return x, a

    def _return_one(self, x):
        self.s.return_items(self.ctx, x["id"], {x["lines"][0]["id"]: 1}, refund_method="credit", reason="رجع")


class WalletAsItsClaimReadIt(Case):
    def test_a_claim_issued_off_then_the_switch_turned_on(self):
        """A was issued with the switch off: the «ماوصلتش» transfer still settled the invoice, so A left it out. The
        owner turns the switch on and one unit is returned in B's days. A charged nothing for it, so B reverses
        nothing (it took 17.39 off B: the hospital credited for goods it never paid for on a claim)."""
        x, a = self._wallet_claim_a()
        self.assertEqual((a["paid_at_counter"], a["due"]), (x["total"], 0))
        self.turn_on()
        self._return_one(x)
        b = hk.claim(self.db, self.ctx, "shibin", d(JAN + timedelta(days=1)), today())
        self.assertEqual((b["previous_returns"]["due"], b["due"]), (0, 0))

    def test_a_claim_issued_on_then_the_switch_turned_off(self):
        """The other way: A was issued with the switch on and charged the «ماوصلتش» invoice (34.77 for 2 units). The
        switch is turned off and one unit is returned in B's days. A charged it, so B reverses that unit exactly as
        A charged it: 34.77 less the 17.38 the remaining unit is claimed at (it used to reverse nothing)."""
        self.turn_on()
        x, a = self._wallet_claim_a()
        self.assertEqual((a["paid_at_counter"], a["due"]), (0, 3477))
        hk.set_counter_line(self.db, self.ctx, False)
        self._return_one(x)
        b = hk.claim(self.db, self.ctx, "shibin", d(JAN + timedelta(days=1)), today())
        self.assertEqual((b["previous_returns"]["due"], b["due"]), (1739, -1739))

    def test_an_invoice_no_claim_read_follows_todays_switch(self):
        """The period's own invoices are read now, by today's switch, as before: on, «ماوصلتش» is billed."""
        self.turn_on()
        x = self._transfer_sale()
        self._not_received(x["id"])
        r = hk.claim(self.db, self.ctx, "shibin", today(), today())
        self.assertEqual((r["paid_at_counter"], r["pharmacy"]["value"]), (0, x["total"]))


class PutBackWindow(Case):
    def _plain_use(self):
        """Switch on throughout. A carries -48.00 (3 units); one unit returned in B's days, B puts back 16.00; C (later
        days, nothing moved) puts back 0."""
        self.turn_on()
        x = self.sell(3, cash=6000)
        self._at(x["id"], JAN)
        self._issue(JAN, JAN)
        self._ret(x, JAN + timedelta(days=5))
        b = self._issue(JAN + timedelta(days=1), JAN + timedelta(days=10))
        c = self._issue(JAN + timedelta(days=11), JAN + timedelta(days=20))
        self.assertEqual((b["counter_store"]["back"], c["counter_store"]["back"]), (1600, 0))
        return b, c

    def _fresh_b(self):
        """B read again: the regeneration's own read, and «قارن» (which makes that same read)."""
        b1, b2 = d(JAN + timedelta(days=1)), d(JAN + timedelta(days=10))
        bid = self.db.one("SELECT id FROM hikma_claims WHERE date_from=?", (b1,))["id"]
        fresh = hk.claim(self.db, self.ctx, "shibin", b1, b2, regen=bid)
        return fresh, hk.issued_claims(self.db, self.ctx, "shibin", b1, b2)["compare"]

    def _forget_from(self):
        """Every snapshot as one written before `from` was kept."""
        with self.db.transaction():
            for r in self.db.all("SELECT id, snapshot FROM hikma_claims WHERE org_id=?", (self.ctx.org_id,)):
                snap = json.loads(r["snapshot"])
                if isinstance(snap.get("counter_store"), dict):
                    snap["counter_store"].pop("from", None)
                    self.db.execute("UPDATE hikma_claims SET snapshot=? WHERE id=?",
                                    (json.dumps(snap, ensure_ascii=False), r["id"]))

    def test_a_fresh_read_of_a_carrying_claim_keeps_its_put_back(self):
        """C's window started at B's end, so B read again still puts back 16.00 and «قارن» says B is unchanged
        (it put back 0 and showed B «اتغيرت» by -16.00, and regenerating B lost the 16.00)."""
        self._plain_use()
        fresh, cmp = self._fresh_b()
        self.assertEqual(fresh["counter_store"]["back"], 1600)
        self.assertEqual((cmp["comparable"], cmp["changed"], cmp["delta"]), (True, False, 0))

    def test_each_carrying_claim_keeps_where_its_window_started(self):
        self._plain_use()
        starts = [json.loads(r["snapshot"])["counter_store"]["from"] for r in self.db.all(
            "SELECT snapshot FROM hikma_claims WHERE org_id=? ORDER BY date_from", (self.ctx.org_id,))]
        self.assertEqual(starts, ["", local_day_bounds(JAN)[1], local_day_bounds(JAN + timedelta(days=10))[1]])

    def test_a_snapshot_without_from_is_read_from_the_claims_as_stored(self):
        """Plain use, every `from` dropped: C's start is read as the end of the last claim before it that carried the
        line, as stored - B's end - so B still keeps its 16.00."""
        self._plain_use()
        self._forget_from()
        fresh, cmp = self._fresh_b()
        self.assertEqual((fresh["counter_store"]["back"], cmp["changed"]), (1600, False))

    def test_a_snapshot_without_from_keeps_round_twos_case(self):
        """Round 2's case with every `from` dropped: A on; B issued off (carried nothing) with a return in its days;
        C on puts that return back (its window started at A's end). B regenerated on puts nothing back again."""
        self.turn_on()
        x = self.sell(2, cash=4000)
        self._at(x["id"], JAN)
        self._issue(JAN, JAN)
        hk.set_counter_line(self.db, self.ctx, False)
        self._ret(x, JAN + timedelta(days=5))
        self._issue(JAN + timedelta(days=1), JAN + timedelta(days=10))
        self.turn_on()
        c = self._issue(JAN + timedelta(days=11), JAN + timedelta(days=20))
        self._forget_from()
        fresh, _ = self._fresh_b()
        self.assertEqual((c["counter_store"]["back"], fresh["counter_store"]["back"]), (1600, 0))
