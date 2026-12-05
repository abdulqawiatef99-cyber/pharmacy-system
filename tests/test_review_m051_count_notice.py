"""Review full-2026-12-04, M-051 (P2): approving a stocktake writes stock off through adjustment movements, and
no notification was ever sent, so the owner could lose stock without hearing about it - a hand adjustment of the
same kind does notify (app/inventory/adjust.py). The approval now sends one stock_loss for the write-offs it
posts. Fails on develop 3670561."""
import unittest
from decimal import Decimal

from app.catalog import service as cat
from app.inventory import service as inv
from app.inventory.counting import Counting
from tests.helpers import DBTestCase


class TestCountApprovalNotice(DBTestCase):
    def setUp(self):
        super().setUp()
        self.cnt = Counting(self.db)
        self.a = cat.create_item(self.db, self.ctx, {"name_en": "Synthetic counted item", "location": "A1"})
        self.b = cat.create_item(self.db, self.ctx, {"name_en": "Synthetic exact item", "location": "B2"})
        with self.db.transaction():
            for item, qty in ((self.a, 5), (self.b, 4)):
                inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=qty, batch_id=None,
                                  movement_type="opening", unit_cost=Decimal("2"))

    def notices(self):
        return self.db.all("SELECT title FROM notifications WHERE org_id=? AND kind='stock_loss' ORDER BY id",
                           (self.ctx.org_id,))

    def test_approving_a_stocktake_tells_the_owner_what_was_written_off(self):
        sid = self.cnt.create(self.ctx, title="جرد ديسمبر")
        self.cnt.record(self.ctx, sid, item_id=self.a, qty=2)          # 3 short
        self.cnt.record(self.ctx, sid, item_id=self.b, qty=4)          # exact
        self.assertEqual(self.notices(), [])
        self.cnt.approve(self.ctx, sid, shortage_reason="lost")
        rows = self.notices()
        self.assertEqual(len(rows), 1)
        self.assertIn("جرد ديسمبر", rows[0]["title"])
        self.assertIn("3 وحدة", rows[0]["title"])
        self.assertIn("(6.00 ج بالتكلفة)", rows[0]["title"])
        self.assertNotIn("للسطور اللي ليها تكلفة", rows[0]["title"])     # every line has a cost      # positive, as a hand adjustment shows it
        self.assertNotIn("-6.00", rows[0]["title"])
        self.assertIn("شطب سطر —", rows[0]["title"])

    def test_two_shortage_lines_say_saytarayn_and_one_figure(self):
        sid = self.cnt.create(self.ctx, title="جرد سطرين")
        self.cnt.record(self.ctx, sid, item_id=self.a, qty=3)          # 2 short
        self.cnt.record(self.ctx, sid, item_id=self.b, qty=2)          # 2 short
        self.cnt.approve(self.ctx, sid, shortage_reason="lost")
        rows = self.notices()
        self.assertEqual(len(rows), 1)
        self.assertIn("شطب سطرين", rows[0]["title"])
        self.assertIn("4 وحدة", rows[0]["title"])
        self.assertIn("(8.00 ج بالتكلفة)", rows[0]["title"])
        self.assertNotIn("للسطور اللي ليها تكلفة", rows[0]["title"])

    def test_a_surplus_line_is_not_counted_as_a_write_off(self):
        sid = self.cnt.create(self.ctx, title="جرد مختلط")
        self.cnt.record(self.ctx, sid, item_id=self.a, qty=2)          # 3 short
        self.cnt.record(self.ctx, sid, item_id=self.b, qty=6)          # 2 extra, "found"
        self.cnt.approve(self.ctx, sid, shortage_reason="lost")
        rows = self.notices()
        self.assertEqual(len(rows), 1)
        self.assertIn("شطب سطر —", rows[0]["title"])                   # the shortage only
        self.assertIn("3 وحدة", rows[0]["title"])

    def test_zeroing_the_uncounted_tells_the_owner_too(self):
        sid = self.cnt.create(self.ctx, title="جرد بتصفير")
        self.cnt.record(self.ctx, sid, item_id=self.a, qty=5)          # counted and exact
        v = self.cnt.variances(self.ctx, sid)                          # b was never counted
        self.cnt.approve(self.ctx, sid, zero_uncounted=True, zero_reason="lost",
                         reason="مش على الرف خالص", uncounted_item_ids=[u["item_id"] for u in v["uncounted_with_stock"]],
                         uncounted_confirmation=v["uncounted_confirmation"])
        rows = self.notices()
        self.assertEqual(len(rows), 1)
        self.assertIn("شطب سطر —", rows[0]["title"])
        self.assertIn("4 وحدة", rows[0]["title"])

    def test_a_line_with_no_cost_keeps_the_value_of_the_others(self):
        with self.db.transaction():
            c = cat.create_item(self.db, self.ctx, {"name_en": "Synthetic no-cost item", "location": "C3"})
            inv.post_movement(self.db, self.ctx, item_id=c, qty_delta=4, batch_id=None,
                              movement_type="opening", unit_cost=None)
        sid = self.cnt.create(self.ctx, title="جرد بتكلفة وناقص")
        self.cnt.record(self.ctx, sid, item_id=self.a, qty=2)          # 3 short, cost known: 6.00
        self.cnt.record(self.ctx, sid, item_id=c, qty=1)               # 3 short, no cost
        self.cnt.approve(self.ctx, sid, shortage_reason="lost")
        title = self.notices()[0]["title"]
        self.assertIn("(6.00 ج بالتكلفة للسطور اللي ليها تكلفة، ومش شامل 1 بدون تكلفة مسجلة)", title)
        self.assertIn("6 وحدة", title)

    def test_no_line_has_a_cost_so_no_figure_is_printed(self):
        # three units left the shelf and nothing is on record: «0.00» would be a false figure, not a total
        with self.db.transaction():
            c = cat.create_item(self.db, self.ctx, {"name_en": "Synthetic no-cost item", "location": "C3"})
            inv.post_movement(self.db, self.ctx, item_id=c, qty_delta=4, batch_id=None,
                              movement_type="opening", unit_cost=None)
        sid = self.cnt.create(self.ctx, title="جرد بدون تكلفة")
        self.cnt.record(self.ctx, sid, item_id=c, qty=1)               # 3 short, no cost on record
        self.cnt.approve(self.ctx, sid, shortage_reason="lost")
        title = self.notices()[0]["title"]
        self.assertIn("(بدون تكلفة مسجلة)", title)
        self.assertIn("3 وحدة", title)
        self.assertNotIn("0.00", title)

    def test_a_stocktake_with_no_shortage_sends_nothing(self):
        sid = self.cnt.create(self.ctx, title="جرد مطابق")
        self.cnt.record(self.ctx, sid, item_id=self.a, qty=5)
        self.cnt.record(self.ctx, sid, item_id=self.b, qty=4)
        self.cnt.approve(self.ctx, sid)
        self.assertEqual(self.notices(), [])


if __name__ == "__main__":
    unittest.main()
