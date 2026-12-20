"""Independent review of plan item 9, second round (15/12/2026): probes kept as tests. Synthetic data only."""
from datetime import timedelta

from app.reports import hikma_claim as hk
from tests.helpers import today
from tests.test_hikma_claim_counter_store import CounterStoreCase
from tests.test_sales import TODAY

JAN = TODAY - timedelta(days=40)


def d(x):
    return x.isoformat()


class Round2(CounterStoreCase):
    def _at(self, sid, day):
        with self.db.transaction():
            self.db.execute("UPDATE sales SET completed_at=? WHERE id=?", (d(day) + "T10:00:00.000Z", sid))

    def _issue(self, a, b, regen=None, note=""):
        r = hk.claim(self.db, self.ctx, "shibin", d(a), d(b), regen=regen)
        hk.issue(self.db, self.ctx, "shibin", d(a), d(b), regen=regen, note=note, expected=r["fingerprint"])
        return r

    def _ret(self, sale, day, units=1):
        self.s.return_items(self.ctx, sale["id"], {sale["lines"][0]["id"]: units}, refund_method="cash", reason="رجع")
        with self.db.transaction():
            self.db.execute("UPDATE sale_returns SET created_at=? WHERE sale_id=? AND created_at>?",
                            (d(day) + "T10:00:00.000Z", sale["id"], d(JAN + timedelta(days=30))))

    def test_two_on_claims_put_back_once_each(self):
        self.turn_on()
        x = self.sell(3, cash=6000)
        self._at(x["id"], JAN)
        a = self._issue(JAN, JAN)
        self.assertEqual(a["counter_store"]["due"], 4800)
        self._ret(x, JAN + timedelta(days=5))
        b = self._issue(JAN + timedelta(days=1), JAN + timedelta(days=10))
        self._ret(x, JAN + timedelta(days=15))
        c = self._issue(JAN + timedelta(days=11), JAN + timedelta(days=20))
        e = hk.claim(self.db, self.ctx, "shibin", d(JAN + timedelta(days=21)), today())
        self.assertEqual((b["counter_store"]["back"], c["counter_store"]["back"], e["counter_store"]["back"]),
                         (1600, 1600, 0))

    def test_regen_of_carrying_claim_keeps_putback_consistent(self):
        self.turn_on()
        x = self.sell(2, cash=4000)
        self._at(x["id"], JAN)
        self._issue(JAN, JAN)
        self._ret(x, JAN + timedelta(days=5))
        b = self._issue(JAN + timedelta(days=1), JAN + timedelta(days=10))
        aid = self.db.one("SELECT id FROM hikma_claims WHERE date_from=?", (d(JAN),))["id"]
        a2 = self._issue(JAN, JAN, regen=aid, note="تصحيح")
        self.assertEqual(a2["counter_store"]["due"], 3200)       # A still charges the units it carried then
        b2 = hk.claim(self.db, self.ctx, "shibin", d(JAN + timedelta(days=1)), d(JAN + timedelta(days=10)),
                      regen=self.db.one("SELECT id FROM hikma_claims WHERE date_from=?",
                                        (d(JAN + timedelta(days=1)),))["id"])
        self.assertEqual((b["counter_store"]["back"], b2["counter_store"]["back"]), (1600, 1600))

    def test_off_claim_regenerated_on_after_a_later_on_claim(self):
        """A on (-32.00). Switch off; return of 1 unit in B's days; B issued off. Switch on; C issued and puts back
        16.00 (B carried nothing). Then B is regenerated (switch on): it puts back the same 16.00 again."""
        self.turn_on()
        x = self.sell(2, cash=4000)
        self._at(x["id"], JAN)
        self._issue(JAN, JAN)
        hk.set_counter_line(self.db, self.ctx, False)
        self._ret(x, JAN + timedelta(days=5))
        self._issue(JAN + timedelta(days=1), JAN + timedelta(days=10))
        self.turn_on()
        c = self._issue(JAN + timedelta(days=11), JAN + timedelta(days=20))
        self.assertEqual(c["counter_store"]["back"], 1600)
        bid = self.db.one("SELECT id FROM hikma_claims WHERE date_from=?", (d(JAN + timedelta(days=1)),))["id"]
        b2 = hk.claim(self.db, self.ctx, "shibin", d(JAN + timedelta(days=1)), d(JAN + timedelta(days=10)), regen=bid)
        self.assertEqual(b2["counter_store"]["back"] + c["counter_store"]["back"], 1600)

    def test_void_before_claim_issued_reverses_nothing(self):
        """An invoice of A's days voided after A's last day but before A was issued (a courier-out delivery may be
        cancelled on any day): A never carried it, so B must put nothing back."""
        self.turn_on()
        x = self.sell(2, cash=4000)
        with self.db.transaction():
            self.db.execute("UPDATE sales SET completed_at=?, status='voided', voided_at=? WHERE id=?",
                            (d(JAN) + "T10:00:00.000Z", d(JAN + timedelta(days=1)) + "T10:00:00.000Z", x["id"]))
        a = self._issue(JAN, JAN)
        self.assertEqual(a["counter_store"]["due"], 0)
        b = hk.claim(self.db, self.ctx, "shibin", d(JAN + timedelta(days=1)), today())
        self.assertEqual((b["counter_store"]["back"], b["due"]), (0, 0))

    def test_void_after_start_puts_back_once(self):
        self.turn_on()
        x = self.sell(2, cash=4000)
        self._at(x["id"], JAN)
        self._issue(JAN, JAN)
        with self.db.transaction():         # the claim was issued the next day, before the void (as on a real PC)
            self.db.execute("UPDATE hikma_claims SET created_at=? WHERE org_id=?",
                            (d(JAN + timedelta(days=1)) + "T09:00:00.000Z", self.ctx.org_id))
            self.db.execute("UPDATE sales SET status='voided', voided_at=? WHERE id=?",
                            (d(JAN + timedelta(days=5)) + "T10:00:00.000Z", x["id"]))
        b = self._issue(JAN + timedelta(days=1), JAN + timedelta(days=10))
        c = hk.claim(self.db, self.ctx, "shibin", d(JAN + timedelta(days=11)), today())
        self.assertEqual((b["counter_store"]["back"], c["counter_store"]["back"]), (3200, 0))
