"""Codex audit 10/12/2026, S5 (P1): a hospital-only count entry exempts pharmacy stock from zeroing.

An item whose only counted line is a hospital-owned lot is still counted, so the item never reaches the
«uncounted items with stock» list — and «صفّر اللي ماتجردش» therefore leaves the pharmacy's own units of that
item on the shelf, which is exactly what the approver asked to zero.

Synthetic data only."""
from decimal import Decimal

from app.catalog import service as cat
from app.inventory import service as inv
from app.inventory.counting import Counting
from tests.helpers import DBTestCase


class HospitalLineCase(DBTestCase):
    def setUp(self):
        super().setUp()
        self.cnt = Counting(self.db)
        self.item = cat.create_item(self.db, self.ctx, {"name_en": "Panadol 500mg 24 tab", "pack_size": 1})
        with self.db.transaction():
            # 5 units of the pharmacy's own shelf, no lot
            inv.post_movement(self.db, self.ctx, item_id=self.item, qty_delta=5, batch_id=None,
                              movement_type="opening", unit_cost=Decimal("2"))
            # 4 units the Hikma hospital owns, in its own lot
            lot = inv.get_or_create_batch(self.db, self.ctx, self.item, "HK-H1", "2028-01-31")
            self.db.execute("UPDATE batches SET owner='hospital' WHERE id=?", (lot,))
            inv.post_movement(self.db, self.ctx, item_id=self.item, qty_delta=4, batch_id=lot,
                              movement_type="opening", unit_cost=Decimal("2"))
        self.lot = lot

    def pharmacy_stock(self):
        return self.db.one("SELECT coalesce(sum(sb.qty),0) q FROM stock_balances sb"
                           " LEFT JOIN batches b ON b.id=nullif(sb.batch_key,'')"
                           " WHERE sb.item_id=?" + inv.PHARMACY_OWNED, (self.item,))["q"]

    def hospital_stock(self):
        return self.db.one("SELECT coalesce(sum(qty),0) q FROM stock_balances WHERE batch_key=?",
                           (self.lot,))["q"]


class TestHospitalEntryDoesNotExemptTheShelf(HospitalLineCase):
    def test_the_item_stays_on_the_uncounted_list(self):
        sid = self.cnt.create(self.ctx, title="جرد", scope="full")
        self.cnt.record(self.ctx, sid, item_id=self.item, qty=4, batch_id=self.lot)   # the hospital lot only
        v = self.cnt.variances(self.ctx, sid)
        self.assertTrue([r for r in v["lines"] if r.get("skipped")])                 # the line is the hospital's
        listed = {u["item_id"]: u["system_qty"] for u in v["uncounted_with_stock"]}
        self.assertEqual(listed.get(self.item), 5)      # the pharmacy's own 5 units were never counted

    def test_zeroing_then_clears_the_pharmacy_and_leaves_the_hospital(self):
        sid = self.cnt.create(self.ctx, title="جرد", scope="full")
        self.cnt.record(self.ctx, sid, item_id=self.item, qty=4, batch_id=self.lot)
        v = self.cnt.variances(self.ctx, sid)
        self.cnt.approve(self.ctx, sid, zero_uncounted=True, zero_reason="lost", reason="مش على الرف خالص",
                         uncounted_item_ids=[u["item_id"] for u in v["uncounted_with_stock"]],
                         uncounted_confirmation=v["uncounted_confirmation"])
        self.assertEqual(self.pharmacy_stock(), 0)
        self.assertEqual(self.hospital_stock(), 4)      # the hospital's lot is never the pharmacy's to zero
