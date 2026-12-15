"""A return to a supplier never takes the Hikma hospital's own stock.

A hospital-owned lot (migration 0039) is not the pharmacy's: it has no purchase invoice of the pharmacy's, so the
return used to pass as "stock without an invoice", take the hospital's units off its store and credit the
pharmacy's account at the supplier with their cost. Synthetic data only."""
from app.catalog import service as cat
from app.core.errors import Conflict
from app.inventory import hospital_store as hs
from app.procurement import returns, suppliers as sup
from tests.test_hospital_store import Base


class TestReturnNeverTakesHospitalStock(Base):
    def setUp(self):
        super().setUp()
        self.on()
        self.load(units=6, cost="12")
        self.sup = cat.create_supplier(self.db, self.ctx, name="مورد تجربة")
        self.lot = self.db.one("SELECT id FROM batches WHERE org_id=? AND owner='hospital'", (self.ctx.org_id,))["id"]

    def state(self):
        return (hs.item_qty(self.db, self.ctx, self.pan), sup.balance(self.db, self.ctx.org_id, self.sup),
                self.db.one("SELECT count(*) n FROM supplier_returns")["n"],
                self.db.one("SELECT count(*) n FROM stock_movements WHERE movement_type='supplier_return'")["n"])

    def test_hospital_lot_is_refused_and_nothing_moves(self):
        before = self.state()
        self.assertEqual(before[:2], (6, 0))
        for line in ({"item_id": self.pan, "batch_id": self.lot, "qty_base": 2, "reason": "expired"},
                     {"item_id": self.pan, "batch_id": self.lot, "qty_base": 2, "reason": "expired", "unit_value": 0}):
            with self.assertRaises(Conflict) as e:
                returns.create(self.db, self.ctx, self.sup, [line])
            self.assertEqual(e.exception.code, "hospital_lot")
            self.assertIn("مستشفى", str(e.exception))
        self.assertEqual(self.state(), before)

    def test_pharmacy_lot_of_the_same_item_still_goes_back(self):
        own = self.db.one("SELECT sb.batch_key b FROM stock_balances sb JOIN batches b ON b.id=sb.batch_key"
                          " WHERE sb.org_id=? AND sb.item_id=? AND sb.qty>0 AND b.owner='pharmacy' LIMIT 1",
                          (self.ctx.org_id, self.pan))["b"]
        # a whole box of 2 (owner 15/12/2026: a supplier takes back whole boxes only)
        r = returns.create(self.db, self.ctx, self.sup, [{"item_id": self.pan, "batch_id": own, "qty_base": 2,
                                                          "reason": "expired"}])
        self.assertEqual(r["return_no"], 1)
        self.assertEqual(hs.item_qty(self.db, self.ctx, self.pan), 6)       # the hospital's store is untouched
