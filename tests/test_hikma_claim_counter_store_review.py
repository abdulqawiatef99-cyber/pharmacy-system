"""Independent review of plan item 9 (15/12/2026): its probes, kept as tests. Each failed on eeb00bc0. Synthetic data only."""
from datetime import timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.core.accounts import iso, parse_iso
from app.inventory import service as inv
from app.reports import hikma_claim as hk
from tests.helpers import today
from tests import test_hikma_claim_counter_store as t1
from tests.test_hikma_claim_counter_store import CounterStoreCase
from tests.test_sales import TODAY


class Probes(CounterStoreCase):
    def _at(self, sid, day):
        with self.db.transaction():
            self.db.execute("UPDATE sales SET completed_at=? WHERE id=?", (day.isoformat() + "T10:00:00.000Z", sid))

    def test_piastre_reversal_matches_claim(self):
        """Two settled hospital invoices at 20.01 (cost 12.00): the claim carries (4002+2400)/2 = 32.01. One is
        returned whole later; what is left is (2001+1200)/2 = 16.005 -> 16.01, so the put-back must be 16.00."""
        item = cat.create_item(self.db, self.ctx, {"name_en": "Probe Odd Vial", "public_price": 2001})
        with self.db.transaction():
            lot = inv.get_or_create_batch(self.db, self.ctx, item, "H2", (TODAY + timedelta(days=400)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=10, batch_id=lot,
                              movement_type="purchase", unit_cost=Decimal("12"))
        self.turn_on()
        jan = TODAY - timedelta(days=40)
        sales = []
        for _ in range(2):
            sid = self.s.create(self.ctx, self.cust)
            d = self.s.add_line(self.ctx, sid, item, units=1)
            out = self.s.complete(self.ctx, sid, paid_cash=d["total"], on_credit=0,
                                  safety_decisions=self.ack_all(sid))
            self._at(out["id"], jan)
            sales.append(out)
        with self.db.transaction():
            self.db.execute("UPDATE batches SET owner='hospital' WHERE id=?", (lot,))
        r1 = hk.claim(self.db, self.ctx, "shibin", jan.isoformat(), jan.isoformat())
        hk.issue(self.db, self.ctx, "shibin", jan.isoformat(), jan.isoformat(), expected=r1["fingerprint"])
        self.assertEqual(r1["counter_store"]["due"], 3201)
        x = sales[0]
        self.s.return_items(self.ctx, x["id"], {x["lines"][0]["id"]: 1}, refund_method="cash", reason="رجع")
        r2 = hk.claim(self.db, self.ctx, "shibin", (jan + timedelta(days=1)).isoformat(), today())
        # A's -3201 plus this put-back must equal the remaining invoice's -1601
        self.assertEqual(-3201 + r2["counter_store"]["back"], -1601)

    def test_void_of_counter_invoice_puts_back(self):
        self.turn_on()
        d = self.sell(2, cash=4000)
        jan = TODAY - timedelta(days=40)
        self._at(d["id"], jan)
        r1 = hk.claim(self.db, self.ctx, "shibin", jan.isoformat(), jan.isoformat())
        hk.issue(self.db, self.ctx, "shibin", jan.isoformat(), jan.isoformat(), expected=r1["fingerprint"])
        with self.db.transaction():
            self.db.execute("UPDATE sales SET completed_at=? WHERE id=?", (today() + "T10:00:00.000Z", d["id"]))
        self.s.void(self.ctx, d["id"], reason="إلغاء تجربة")
        self._at(d["id"], jan)
        r2 = hk.claim(self.db, self.ctx, "shibin", (jan + timedelta(days=1)).isoformat(), today())
        self.assertEqual((r2["counter_store"]["back"], r2["due"]), (3200, 3200))

    def test_a_cancel_right_after_the_claim_is_after_it(self):
        """The two moments are compared as text. The claim wrote its own to the millisecond («…42.323Z») and a cancel is
        written to the microsecond («…42.323903Z»), so one made in the same millisecond read as made before the claim, and
        what the claim had taken off was not put back. A test above met it once in about fifty runs."""
        self.turn_on()
        d = self.sell(2, cash=4000)
        jan = TODAY - timedelta(days=40)
        self._at(d["id"], jan)
        r1 = hk.claim(self.db, self.ctx, "shibin", jan.isoformat(), jan.isoformat())
        saved = hk.issue(self.db, self.ctx, "shibin", jan.isoformat(), jan.isoformat(), expected=r1["fingerprint"])["saved"]
        with self.db.transaction():
            self.db.execute("UPDATE sales SET completed_at=? WHERE id=?", (today() + "T10:00:00.000Z", d["id"]))
        self.s.void(self.ctx, d["id"], reason="إلغاء تجربة")
        with self.db.transaction():
            self.db.execute("UPDATE sales SET voided_at=? WHERE id=?",
                            (iso(parse_iso(saved["created_at"]) + timedelta(microseconds=1)), d["id"]))
        self._at(d["id"], jan)
        r2 = hk.claim(self.db, self.ctx, "shibin", (jan + timedelta(days=1)).isoformat(), today())
        self.assertEqual((r2["counter_store"]["back"], r2["due"]), (3200, 3200))

    def test_switch_off_between_loses_putback(self):
        """A (on) carries -32.00; return of 1 unit in B (issued with the switch off); C (on again) puts nothing back."""
        self.turn_on()
        d = self.sell(2, cash=4000)
        jan = TODAY - timedelta(days=40)
        self._at(d["id"], jan)
        r1 = hk.claim(self.db, self.ctx, "shibin", jan.isoformat(), jan.isoformat())
        hk.issue(self.db, self.ctx, "shibin", jan.isoformat(), jan.isoformat(), expected=r1["fingerprint"])
        hk.set_counter_line(self.db, self.ctx, False)
        self.s.return_items(self.ctx, d["id"], {d["lines"][0]["id"]: 1}, refund_method="cash", reason="رجع")
        with self.db.transaction():
            self.db.execute("UPDATE sale_returns SET created_at=? WHERE sale_id=?",
                            ((jan + timedelta(days=5)).isoformat() + "T10:00:00.000Z", d["id"]))
        b_from, b_to = (jan + timedelta(days=1)).isoformat(), (jan + timedelta(days=10)).isoformat()
        rb = hk.claim(self.db, self.ctx, "shibin", b_from, b_to)
        hk.issue(self.db, self.ctx, "shibin", b_from, b_to, expected=rb["fingerprint"])
        self.turn_on()
        rc = hk.claim(self.db, self.ctx, "shibin", (jan + timedelta(days=11)).isoformat(), today())
        self.assertEqual(rb["counter_store"]["back"] + rc["counter_store"]["back"], 1600)


class WalletProbe(CounterStoreCase):
    # the helpers only, not the class: importing or subclassing TestWalletNotReceived ran its 4 tests twice more
    _transfer_sale = t1.TestWalletNotReceived._transfer_sale
    _proof = t1.TestWalletNotReceived._proof
    _not_received = t1.TestWalletNotReceived._not_received

    def test_problem_marked_after_claim_then_returned(self):
        """Switch on. A transfer invoice is settled when claim A reads it (not reviewed), so A leaves it out.
        Afterwards the reviewer marks «ماوصلتش», and the customer returns 1 of the 2 units in the next period.
        A charged nothing for it, so the return must take nothing off claim B."""
        self.turn_on()
        d = self._transfer_sale()
        jan = TODAY - timedelta(days=40)
        with self.db.transaction():
            self.db.execute("UPDATE sales SET completed_at=? WHERE id=?", (jan.isoformat() + "T10:00:00.000Z", d["id"]))
        r1 = hk.claim(self.db, self.ctx, "shibin", jan.isoformat(), jan.isoformat())
        self.assertEqual(r1["paid_at_counter"], d["total"])
        hk.issue(self.db, self.ctx, "shibin", jan.isoformat(), jan.isoformat(), expected=r1["fingerprint"])
        self.s.return_items(self.ctx, d["id"], {d["lines"][0]["id"]: 1}, refund_method="credit", reason="رجع")
        self._not_received(d["id"])
        r2 = hk.claim(self.db, self.ctx, "shibin", (jan + timedelta(days=1)).isoformat(), today())
        self.assertEqual((r2["previous_returns"]["due"], r2["due"]), (0, 0))
