"""Hikma claim: a stored zero cost is "no cost", and the claim says so.

The cost of a sold unit is kept as text. "0.000000" is not an empty value, so a line whose cost was zero (an
item moved in without a purchase price, a hospital lot loaded at 0) passed as a real cost: the claim put the
whole selling price in the margin and showed no «من غير تكلفة» warning. Synthetic data only."""
from app.inventory import hospital_store as hs
from app.reports import hikma_claim as hk
from tests.helpers import today
from tests.test_hospital_store import Base, EXP


class TestZeroCostIsFlagged(Base):
    def claim(self):
        return hk.claim(self.db, self.ctx, "shibin", today(), today())

    def test_pharmacy_stock_with_a_stored_zero_cost_is_flagged(self):
        with self.db.transaction():
            self.db.execute("UPDATE item_costs SET avg_cost='0.000000' WHERE org_id=? AND item_id=?",
                            (self.ctx.org_id, self.pan))
        sid = self.s.create(self.ctx, self.cust)
        d = self.s.add_line(self.ctx, sid, self.pan, units=2)
        self.s.complete(self.ctx, sid, on_credit=d["total"], safety_decisions=self.ack_all(sid))
        r = self.claim()
        self.assertEqual(r["pharmacy"]["cost"], 0)
        self.assertEqual(r["no_cost_lines"], 1)
        self.assertTrue(r["pharmacy"]["lines"][0]["no_cost"])

    def test_hospital_lot_loaded_at_zero_is_flagged(self):
        self.on()
        hs.post_opening(self.db, self.ctx, [{"item_id": self.pan, "units": 6, "expiry_date": EXP, "batch_no": "Z0",
                                             "unit_cost": "0", "pack_price": None}], hs.new_ref())
        sid, d = self.hospital_sale(2)
        self.s.complete(self.ctx, sid, on_credit=d["total"], safety_decisions=self.ack_all(sid))
        r = self.claim()
        self.assertEqual(r["hospital"]["cost"], 0)
        self.assertEqual(r["no_cost_lines"], 1)
        self.assertTrue(r["hospital"]["lines"][0]["no_cost"])

    def test_a_real_cost_is_not_flagged(self):
        sid = self.s.create(self.ctx, self.cust)
        d = self.s.add_line(self.ctx, sid, self.pan, units=2)
        self.s.complete(self.ctx, sid, on_credit=d["total"], safety_decisions=self.ack_all(sid))
        r = self.claim()
        self.assertGreater(r["pharmacy"]["cost"], 0)
        self.assertEqual(r["no_cost_lines"], 0)
