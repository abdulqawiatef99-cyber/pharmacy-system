"""Review b-stock 8: the hand adjustment checks the lot belongs to this pharmacy (org), like every other stock path.
A lot of another organization used to pass the first check and fail later with a wrong "not enough stock" message."""
from app.core.errors import NotFound
from app.db import new_id
from app.inventory import adjust
from tests.test_cashier_acceptance import Base, T


class TestAdjustBatchOrg(Base):
    def test_other_org_lot_is_not_this_item(self):
        other, lot = new_id(), new_id()
        with self.db.transaction():
            self.db.execute("INSERT INTO organizations (id, org_type, name) VALUES (?, 'pharmacy', 'Other pharmacy')", (other,))
            self.db.execute("INSERT INTO batches (id, org_id, item_id, batch_no, expiry_date) VALUES (?,?,?,?,?)",
                            (lot, other, self.pan, "X1", T.isoformat()))
        before = self.db.one("SELECT count(*) c FROM stock_movements")["c"]
        with self.assertRaises(NotFound) as e:
            adjust.adjust(self.db, self.ctx, self.pan, qty_delta=-1, batch_id=lot, reason="damaged")
        self.assertIn("التشغيلة لا تخص هذا الصنف", str(e.exception))
        self.assertEqual(self.db.one("SELECT count(*) c FROM stock_movements")["c"], before)
