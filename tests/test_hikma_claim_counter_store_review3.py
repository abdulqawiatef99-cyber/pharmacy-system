"""Plan item 9, the builder's own check before the PR (16/12/2026): its probes, kept as tests. Synthetic data only.

F1: an invoice an issued claim already read is read the way that claim read it. A wallet transfer counts for what came
in only if that claim carried the counter line (it was issued with the switch on, and its snapshot says so); today's
switch decides only for an invoice no claim has read yet.
"""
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
