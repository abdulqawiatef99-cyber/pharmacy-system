"""Review b-stock 9: the daily expiry notices count only the pharmacy's own lots. A hospital-owned lot
(E-Stock's store 2, batches.owner='hospital') is not on the pharmacy's shelf."""
from datetime import timedelta
from decimal import Decimal

from app.core import daily, notify
from app.inventory import service as inv
from tests.test_cashier_acceptance import Base, T


class TestDailyHospitalLots(Base):
    def lot(self, no, days, owner):
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, self.pan, no, (T + timedelta(days=days)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=self.pan, qty_delta=4, batch_id=b, movement_type="purchase",
                              unit_cost=Decimal("15"))
            self.db.execute("UPDATE batches SET owner=? WHERE id=?", (owner, b))

    def notices(self, kind):
        return [n for n in notify.listing(self.db, self.ctx)["items"] if n["kind"] == kind]

    def test_hospital_lots_raise_no_expiry_notice(self):
        self.lot("H-OLD", -3, "hospital")
        self.lot("H-SOON", 12, "hospital")
        self.assertEqual(daily.run(self.db, T), 0)
        self.assertEqual(self.notices("expired_stock"), [])
        self.assertEqual(self.notices("expiry_soon"), [])

    def test_counts_only_the_pharmacy_lots(self):
        self.lot("P-OLD", -3, "pharmacy")
        self.lot("H-OLD", -5, "hospital")
        self.lot("H-OLD2", -6, "hospital")
        daily.run(self.db, T)
        n = self.notices("expired_stock")
        self.assertEqual(len(n), 1)
        self.assertTrue(n[0]["title"].startswith("1 "), n[0]["title"])
