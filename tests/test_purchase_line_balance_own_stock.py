"""The balance beside a purchase invoice line is the pharmacy's own sellable stock.

The purchase screen is where the pharmacist decides how many boxes to buy. Its balance was the raw sum of every
balance row of the branch: the Hikma hospital store's lots (0039: never the pharmacy's stock, value or cost) and
the expired lots were counted as if they could be sold. On a shelf holding 240 sellable units, 120 expired ones
and the hospital's 96, the line said 456, while the item card and the purchases plan both say 240.

Owner rules: 0039 (a hospital lot is not the pharmacy's stock) and review M-009 (what can be sold is the
pharmacy's own lots, not expired ones).
"""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from app.catalog import service as catalog
from app.inventory import hospital_store, service as inventory
from app.purchasing.service import Purchasing
from tests.helpers import DBTestCase

FUTURE = (date.today() + timedelta(days=700)).isoformat()
PAST = (date.today() - timedelta(days=30)).isoformat()


class TestPurchaseLineBalanceIsThePharmacySellableStock(DBTestCase):
    def setUp(self):
        super().setUp()
        self.item = catalog.create_item(
            self.db, self.ctx,
            {"name_en": "Panadol 500mg 24 tab", "pack_size": 24, "public_price": 4000, "is_drug": 1},
            force=True)
        self.p = Purchasing(self.db)
        self.invoice = self.p.create_manual(self.ctx)
        # 240 sellable units, 120 expired ones, and 96 units that belong to the Hikma hospital's own store
        with self.db.transaction():
            good = inventory.get_or_create_batch(self.db, self.ctx, self.item, "GOOD", FUTURE)
            old = inventory.get_or_create_batch(self.db, self.ctx, self.item, "OLD", PAST)
            for batch, qty in ((good, 240), (old, 120)):
                inventory.post_movement(self.db, self.ctx, item_id=self.item, qty_delta=qty,
                                        movement_type="opening", batch_id=batch, unit_cost=Decimal("1.500000"))
        hospital_store.set_enabled(self.db, self.ctx, True)
        hospital_store.post_opening(self.db, self.ctx, [{"item_id": self.item, "units": 96,
                                                         "expiry_date": FUTURE, "batch_no": "HK1",
                                                         "pack_cost": 3600}],
                                    hospital_store.new_ref(), note="opening")

    def _line(self) -> dict:
        invoice = self.p.get(self.ctx, self.invoice)
        return invoice["lines"][0] if invoice["lines"] else None

    def test_the_line_does_not_count_the_hospitals_stock(self):
        self.p.add_line(self.ctx, self.invoice, {"raw_name": "Panadol", "item_id": self.item, "qty": 1,
                                                 "public_price": 4000, "discount_bp": 2000,
                                                 "batch_no": "NEW", "expiry_date": FUTURE}, None)
        line = self._line()
        self.assertEqual(line["stock_qty"], 240, "the balance must be what the pharmacy can sell (M-009, 0039)")
        self.assertEqual(line["expired_qty"], 120)
        self.assertEqual(line["on_hand_qty"], 360)

    def test_the_scan_shows_the_same_balance(self):
        catalog.add_barcode(self.db, self.ctx, self.item, "6221001")
        found = self.p.scan_item(self.ctx, self.invoice, "6221001")["items"]
        self.assertEqual([x["stock_qty"] for x in found], [240])
