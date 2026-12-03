"""Review b7 (b-stock item 7): an item-level stocktake counts the pharmacy's shelf; a hospital-owned lot
is not in its system figure and is never written off by approving it."""
import unittest
from decimal import Decimal

from app.catalog import service as cat
from app.inventory import service as inv
from app.inventory.counting import Counting
from tests.helpers import DBTestCase


class StocktakeOwnerCase(DBTestCase):
    def setUp(self):
        super().setUp()
        self.cnt = Counting(self.db)
        self.hosp_only = cat.create_item(self.db, self.ctx, {"name_en": "Hospital Item 10 amp"})
        self.mixed = cat.create_item(self.db, self.ctx, {"name_en": "Mixed Item 20 tab"})
        with self.db.transaction():
            self.h1 = inv.get_or_create_batch(self.db, self.ctx, self.hosp_only, "H1", "2027-06-30")
            self.old = inv.get_or_create_batch(self.db, self.ctx, self.mixed, "OLD", "2027-01-31")
            self.new = inv.get_or_create_batch(self.db, self.ctx, self.mixed, "NEW", "2028-01-31")
            for item, batch in ((self.hosp_only, self.h1), (self.mixed, self.old), (self.mixed, self.new)):
                inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=10, batch_id=batch,
                                  movement_type="opening", unit_cost=Decimal("2"))
            self.db.execute("UPDATE batches SET owner='hospital' WHERE id IN (?,?)", (self.h1, self.old))

    def lots(self, item):
        return {b["batch_no"]: b["qty"] for b in inv.stock_for_item(self.db, self.ctx, item)["batches"]}

    def test_counting_zero_never_writes_off_hospital_stock(self):
        sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.ctx, sid, item_id=self.hosp_only, qty=0)
        line = self.cnt.variances(self.ctx, sid)["lines"][0]
        self.assertEqual((line["system_qty"], line["difference"]), (0, 0))
        self.cnt.approve(self.ctx, sid, shortage_reason="lost")
        self.assertEqual(self.lots(self.hosp_only), {"H1": 10})

    def test_item_level_shortage_comes_from_the_pharmacy_lot(self):
        sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.ctx, sid, item_id=self.mixed, qty=7)           # pharmacy has 10 (NEW)
        line = self.cnt.variances(self.ctx, sid)["lines"][0]
        self.assertEqual((line["system_qty"], line["difference"]), (10, -3))
        self.cnt.approve(self.ctx, sid, shortage_reason="lost")
        self.assertEqual(self.lots(self.mixed), {"OLD": 10, "NEW": 7})    # the hospital's earlier lot untouched
        self.assertEqual(inv.verify_balances(self.db, self.ctx.org_id), [])

    def test_zeroing_uncounted_leaves_hospital_lots(self):
        sid = self.cnt.create(self.ctx, title="جرد")
        v = self.cnt.variances(self.ctx, sid)
        self.assertEqual({u["item_id"]: u["system_qty"] for u in v["uncounted_with_stock"]}, {self.mixed: 10})
        self.cnt.approve(self.ctx, sid, zero_uncounted=True, zero_reason="lost", reason="مش على الرف خالص",
                         uncounted_item_ids=[u["item_id"] for u in v["uncounted_with_stock"]],
                         uncounted_confirmation=v["uncounted_confirmation"])
        self.assertEqual(self.lots(self.hosp_only), {"H1": 10})
        self.assertEqual(self.lots(self.mixed).get("OLD"), 10)
        self.assertFalse(self.lots(self.mixed).get("NEW"))

    def test_batch_level_count_of_a_hospital_lot_is_unchanged(self):
        # counting the hospital lot itself, by lot, still compares with that lot (left as it was)
        sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.ctx, sid, item_id=self.mixed, batch_id=self.old, qty=8)
        line = self.cnt.variances(self.ctx, sid)["lines"][0]
        self.assertEqual((line["system_qty"], line["difference"]), (10, -2))


if __name__ == "__main__":
    unittest.main()
