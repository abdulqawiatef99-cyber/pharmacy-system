"""Full review 15/12/2026 (sales and money, P1-2 and P2-1), plan item 9.

P1-2: an invoice sold from the hospital's own store («مخزن المستشفى») and paid in full at the counter left the claim
whole (#807), and the hospital's share of the money the pharmacy took - the cost of its goods plus its half of the
margin - showed nowhere. Recommendation «ب» (no rule change): the claim carries a line «مبيعات من مخزن المستشفى
اتدفعت عند الكاشير: حق المستشفى», negative, equal to the value less the pharmacy's half of the margin. A return of
such an invoice in a later claim puts back what it takes off, the way a return reverses any carried line.

P2-1: a wallet transfer marked «الفلوس ماوصلتش» counted as paid at the counter, so its invoice left the claim and the
money was neither received nor billed. Only a confirmed transfer counts now.

Both change an existing money figure, so both are off until the owner turns them on (OWNER_RULES section 6).
Synthetic data only.
"""
from datetime import timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.core.errors import Forbidden
from app.db import new_id
from app.inventory import service as inv
from app.reports import hikma_claim as hk
from app.sales import attachments, channels
from tests.helpers import today
from tests.test_sales import TODAY, SalesCase


class CounterStoreCase(SalesCase):
    def setUp(self):
        super().setUp()
        self.cust = new_id()
        with self.db.transaction():
            self.db.execute("INSERT INTO customers (id, org_id, name, credit_limit, notes) VALUES (?,?,?,?,?)",
                            (self.cust, self.ctx.org_id, "مستشفى تجربة شبين", 10_000_000, "كود إي ستوك: 50"))
        # the review's own case: a hospital lot at 12.00 a unit, sold at 20.00 a unit
        self.item = cat.create_item(self.db, self.ctx, {"name_en": "Probe Hospital Vial", "public_price": 2000})
        with self.db.transaction():
            self.lot = inv.get_or_create_batch(self.db, self.ctx, self.item, "H1",
                                               (TODAY + timedelta(days=400)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=self.item, qty_delta=10, batch_id=self.lot,
                              movement_type="purchase", unit_cost=Decimal("12"))

    def turn_on(self):
        hk.set_counter_line(self.db, self.ctx, True)

    def sell(self, units, cash=0, credit=None):
        sid = self.s.create(self.ctx, self.cust)
        d = self.s.add_line(self.ctx, sid, self.item, units=units)
        if credit is None:
            credit = d["total"] - cash
        kw = {}
        out = self.s.complete(self.ctx, sid, paid_cash=cash, on_credit=credit, **kw,
                              safety_decisions=self.ack_all(sid))
        with self.db.transaction():          # the lot is the hospital's (the way tests/test_u3_3_hikma_claim.py marks it)
            self.db.execute("UPDATE batches SET owner='hospital' WHERE id=?", (self.lot,))
        return out


class TestHospitalStoreCash(CounterStoreCase):
    def test_review_probe_hospital_cash_is_owed_to_the_hospital(self):
        """The review's probe: 2 units = 40.00, cost 24.00, paid cash. The hospital is owed 32.00 (24.00 + 8.00)."""
        self.turn_on()
        self.sell(2, cash=4000)
        r = hk.claim(self.db, self.ctx, "shibin", today(), today())
        cs = r["counter_store"]
        self.assertTrue(cs["applied"])
        self.assertEqual((cs["value"], cs["cost"], cs["due"]), (4000, 2400, 3200))
        self.assertEqual(r["due"], -3200)                     # the claim says the pharmacy owes the hospital 32.00
        self.assertEqual(r["paid_at_counter"], 4000)
        self.assertEqual([(l["qty"], l["value"]) for l in cs["lines"]], [(2, 4000)])

    def test_off_by_default_shows_the_figure_and_changes_nothing(self):
        self.sell(2, cash=4000)
        r = hk.claim(self.db, self.ctx, "shibin", today(), today())
        self.assertFalse(r["counter_store"]["applied"])
        self.assertEqual(r["counter_store"]["due"], 3200)     # shown so the screen can warn
        self.assertEqual(r["due"], 0)                         # the claim itself as before

    def test_a_credit_invoice_is_untouched(self):
        self.turn_on()
        self.sell(2)
        r = hk.claim(self.db, self.ctx, "shibin", today(), today())
        self.assertEqual(r["counter_store"]["due"], 0)
        self.assertEqual(r["hospital"]["value"], 4000)
        self.assertEqual(r["due"], 800)                       # half of the 16.00 margin, as always

    def test_a_pharmacy_lot_cash_invoice_adds_no_line(self):
        self.turn_on()
        sid = self.s.create(self.ctx, self.cust)
        d = self.s.add_line(self.ctx, sid, self.pan, units=1)
        self.s.complete(self.ctx, sid, paid_cash=d["total"], on_credit=0, safety_decisions=self.ack_all(sid))
        r = hk.claim(self.db, self.ctx, "shibin", today(), today())
        self.assertEqual((r["counter_store"]["due"], r["due"]), (0, 0))

    def test_same_period_return_takes_its_units_out(self):
        self.turn_on()
        d = self.sell(2, cash=4000)
        self.s.return_items(self.ctx, d["id"], {d["lines"][0]["id"]: 1}, refund_method="cash", reason="رجع وحدة")
        r = hk.claim(self.db, self.ctx, "shibin", today(), today())
        self.assertEqual(r["counter_store"]["due"], 1600)     # one unit: 12.00 + 4.00

    def test_what_was_sold_at_a_discount_keeps_its_price_before_it(self):
        """The hospital's copy says an item's discount between its price and its total (owner, 23/12/2026): these lines came without the
        value before it, so 40.00 of goods sold for 36.00 stood there unexplained (Codex on 940)."""
        self.turn_on()
        for _ in range(2):
            sid = self.s.create(self.ctx, self.cust)
            d = self.s.add_line(self.ctx, sid, self.item, units=2)
            d = self.s.update_line(self.ctx, sid, d["lines"][0]["id"], discount_amount=400)
            self.s.complete(self.ctx, sid, paid_cash=d["total"], safety_decisions=self.ack_all(sid))
        with self.db.transaction():
            self.db.execute("UPDATE batches SET owner='hospital' WHERE id=?", (self.lot,))
        r = hk.claim(self.db, self.ctx, "shibin", today(), today())
        self.assertEqual([(l["qty"], l["gross"], l["value"]) for l in r["counter_store"]["lines"]], [(4, 8000, 7200)])

    def test_issue_keeps_the_line_and_the_row_agrees(self):
        self.turn_on()
        self.sell(2, cash=4000)
        day = (TODAY - timedelta(days=1)).isoformat()
        with self.db.transaction():
            self.db.execute("UPDATE sales SET completed_at=? WHERE org_id=?", (day + "T10:00:00.000Z", self.ctx.org_id))
        r = hk.claim(self.db, self.ctx, "shibin", day, day)
        saved = hk.issue(self.db, self.ctx, "shibin", day, day, expected=r["fingerprint"])["saved"]
        self.assertEqual(saved["total"], -3200)
        self.assertTrue(hk._row_figures_agree(saved))

    def test_a_later_return_puts_back_what_the_line_took(self):
        self.turn_on()
        d = self.sell(2, cash=4000)
        jan = TODAY - timedelta(days=40)
        with self.db.transaction():
            self.db.execute("UPDATE sales SET completed_at=? WHERE id=?", (jan.isoformat() + "T10:00:00.000Z", d["id"]))
        r1 = hk.claim(self.db, self.ctx, "shibin", jan.isoformat(), jan.isoformat())
        hk.issue(self.db, self.ctx, "shibin", jan.isoformat(), jan.isoformat(), expected=r1["fingerprint"])
        self.assertEqual(r1["due"], -3200)
        self.s.return_items(self.ctx, d["id"], {d["lines"][0]["id"]: 1}, refund_method="cash", reason="رجع وحدة")
        start = (jan + timedelta(days=1)).isoformat()
        r2 = hk.claim(self.db, self.ctx, "shibin", start, today())
        self.assertEqual(r2["counter_store"]["back"], 1600)   # the returned unit is not owed to the hospital any more
        self.assertEqual(r2["due"], 1600)

    def test_a_later_return_reverses_nothing_when_the_line_was_off(self):
        d = self.sell(2, cash=4000)
        jan = TODAY - timedelta(days=40)
        with self.db.transaction():
            self.db.execute("UPDATE sales SET completed_at=? WHERE id=?", (jan.isoformat() + "T10:00:00.000Z", d["id"]))
        r1 = hk.claim(self.db, self.ctx, "shibin", jan.isoformat(), jan.isoformat())
        hk.issue(self.db, self.ctx, "shibin", jan.isoformat(), jan.isoformat(), expected=r1["fingerprint"])
        self.turn_on()                                         # turned on after that claim: it carried no line
        self.s.return_items(self.ctx, d["id"], {d["lines"][0]["id"]: 1}, refund_method="cash", reason="رجع وحدة")
        r2 = hk.claim(self.db, self.ctx, "shibin", (jan + timedelta(days=1)).isoformat(), today())
        self.assertEqual((r2["counter_store"]["back"], r2["due"]), (0, 0))

    def test_only_the_owner_turns_it_on(self):
        from app.core import people
        from tests.test_estock_history import PW
        people.add_user(self.db, self.ctx, username="mgr1", full_name="مدير", password=PW, role_code="manager")
        mgr = self.login("mgr1", PW)
        with self.assertRaises(Forbidden):
            hk.set_counter_line(self.db, mgr, True)
        self.assertFalse(hk.counter_line_on(self.db, self.ctx.org_id))
        self.turn_on()
        self.assertTrue(hk.counter_line_on(self.db, self.ctx.org_id))
        hk.save_settings(self.db, self.ctx, "shibin", self.cust)   # saving a branch keeps the switch
        self.assertTrue(hk.counter_line_on(self.db, self.ctx.org_id))


class TestWalletNotReceived(CounterStoreCase):
    def _transfer_sale(self):
        channels.ensure_defaults(self.db)
        insta = {c["name"]: c["id"] for c in channels.listing(self.db, self.ctx)}["إنستاباي"]
        sid = self.s.create(self.ctx, self.cust)
        line = self.s.add_line(self.ctx, sid, self.pan, units=2)
        return self.s.complete(self.ctx, sid, payments=[{"method": "transfer", "amount": line["total"],
                                                          "channel_id": insta}],
                               safety_decisions=self.ack_all(sid))

    def _proof(self, sale_id, review, amount=None):
        fid = new_id()
        with self.db.transaction():
            self.db.execute("INSERT INTO source_files (id,org_id,sha256,filename,mime_type,size_bytes,storage_path,"
                            "uploaded_by) VALUES (?,?,?,?,?,?,?,?)",
                            (fid, self.ctx.org_id, fid, "proof.png", "image/png", 1, "synthetic", self.ctx.user_id))
            self.db.execute("INSERT INTO sale_attachments (id, org_id, sale_id, file_id, review, confirmed_amount,"
                            " created_by) VALUES (?,?,?,?,?,?,?)",
                            (new_id(), self.ctx.org_id, sale_id, fid, review, amount, self.ctx.user_id))

    def _not_received(self, sale_id):
        self._proof(sale_id, "problem")

    def test_review_probe_wallet_not_received_is_claimed(self):
        self.turn_on()
        d = self._transfer_sale()
        self._not_received(d["id"])
        self.assertEqual(attachments.transfer_state(self.db, self.ctx.org_id, d["id"], d["total"])["received"], 0)
        r = hk.claim(self.db, self.ctx, "shibin", today(), today())
        self.assertEqual(r["pharmacy"]["value"], d["total"])   # the claim asks for it again
        self.assertEqual(r["paid_at_counter"], 0)

    def test_a_confirmed_wallet_still_settles(self):
        self.turn_on()
        d = self._transfer_sale()
        self._proof(d["id"], "ok")
        r = hk.claim(self.db, self.ctx, "shibin", today(), today())
        self.assertEqual((r["pharmacy"]["value"], r["paid_at_counter"]), (0, d["total"]))

    def test_a_transfer_not_reviewed_yet_still_settles(self):
        """Not reviewed is not «ماوصلتش»: billing it again would charge the hospital twice the day it is confirmed."""
        self.turn_on()
        d = self._transfer_sale()
        r = hk.claim(self.db, self.ctx, "shibin", today(), today())
        self.assertEqual(r["paid_at_counter"], d["total"])

    def test_off_keeps_the_old_reading(self):
        d = self._transfer_sale()
        self._not_received(d["id"])
        r = hk.claim(self.db, self.ctx, "shibin", today(), today())
        self.assertEqual(r["paid_at_counter"], d["total"])
