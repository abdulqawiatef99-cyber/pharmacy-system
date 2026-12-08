"""Codex P1 on PR 718 (08/12/2026): the large-difference note prints its money from integer piasters by // and %,
never through a float, so every piaster of a large value shows exactly."""
from decimal import Decimal

from app.catalog import service as cat
from app.inventory import service as inv
from app.inventory.counting import Counting
from tests.helpers import DBTestCase


class TestLargeDifferenceMoneyText(DBTestCase):
    def test_the_value_is_printed_to_the_exact_piaster(self):
        cnt = Counting(self.db)
        item = cat.create_item(self.db, self.ctx, {"name_en": "Costly 1 vial", "location": "A1"})
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=1, movement_type="opening",
                              unit_cost=Decimal("12345678.91"))
        sid = cnt.create(self.ctx, title="جرد")
        cnt.record(self.ctx, sid, item_id=item, qty=2)                 # +1 unit worth 12,345,678.91
        notes = [i for i in cnt.precheck(self.ctx, sid)["warnings"] if i["code"] == "large_difference"]
        self.assertEqual(len(notes), 1)
        self.assertIn("قيمته 12,345,678.91 ج", notes[0]["message"])
