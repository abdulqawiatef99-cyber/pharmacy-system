"""Review full-2026-12-04, M-050 (P2): writing off an item that has no recorded cost produced value 0 and sent
no notification at all, so the owner never heard about the loss. A write-off with no cost now reaches the
owner as a stock_loss, saying the cost is not recorded. Fails on develop 3670561."""
import unittest
from decimal import Decimal

from app.catalog import service as cat
from app.inventory import adjust as adj, service as inv
from tests.helpers import DBTestCase


class TestUnknownCostWriteOff(DBTestCase):
    def setUp(self):
        super().setUp()
        self.item = cat.create_item(self.db, self.ctx, {"name_en": "Synthetic no-cost item", "location": "A1"})

    def stock(self, qty, cost=None):
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=self.item, qty_delta=qty, batch_id=None,
                              movement_type="opening", unit_cost=Decimal(cost) if cost is not None else None)

    def notices(self):
        return self.db.all("SELECT title FROM notifications WHERE org_id=? AND kind='stock_loss' ORDER BY id",
                           (self.ctx.org_id,))

    def test_a_write_off_without_a_cost_reaches_the_owner_with_no_value(self):
        self.stock(5)                                    # opening stock, no cost recorded
        r = adj.adjust(self.db, self.ctx, self.item, qty_delta=-3, reason="lost")
        self.assertEqual(r["value"], 0)
        rows = self.notices()
        self.assertEqual(len(rows), 1)
        self.assertIn("بدون تكلفة مسجلة", rows[0]["title"])
        self.assertIn("3 وحدة", rows[0]["title"])

    def test_a_write_off_with_a_cost_still_sends_one_notice_with_its_value(self):
        self.stock(5, cost="2")
        r = adj.adjust(self.db, self.ctx, self.item, qty_delta=-2, reason="damaged")
        self.assertEqual(r["value"], -400)
        rows = self.notices()
        self.assertEqual(len(rows), 1)
        self.assertIn("4.00 ج بالتكلفة", rows[0]["title"])


if __name__ == "__main__":
    unittest.main()
