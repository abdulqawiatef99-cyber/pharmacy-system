"""Track 10 (2026-12-06) money finding 2: the stock value panel summed cost as `avg_cost or 0`, so an item with
no recorded cost was worth nothing on the screen that answers "how much is on my shelves", and nothing on the
panel said so - while every other money screen prints "بدون تكلفة". The panel now says how many items and units
it valued at zero. The numbers themselves do not change: this adds a warning, it does not re-value anything.

Synthetic data only."""
from datetime import date, timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.inventory import service as inv
from app.reports import service as rep
from app.core import people
from tests.helpers import DBTestCase, today

PW = "Staff-Pass-2026"


class TestThePanelSaysWhatItCouldNotValue(DBTestCase):
    def _stock(self, name, qty, cost):
        item = cat.create_item(self.db, self.ctx, {"name_en": name, "pack_size": 1, "public_price": 2000})
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, item, name[:6],
                                        (date.fromisoformat(today()) + timedelta(days=20)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=qty, batch_id=b, movement_type="purchase",
                              unit_cost=Decimal(cost) if cost is not None else None)
        return item

    def test_two_items_without_a_cost_are_counted_out_loud(self):
        self._stock("KNOWN", 10, "10")
        self._stock("NOCOST1", 10, None)
        self._stock("NOCOST2", 10, None)
        s = rep.stock_report(self.db, self.ctx)
        # the numbers are what they were: cost 10 x 10.00 = 100.00, retail 3 x 10 x 20.00 = 600.00
        self.assertEqual(s["value_cost"], 10000)
        self.assertEqual(s["value_retail"], 60000)
        # and the screen can now say that 200.00 of the shelf was valued at nothing
        self.assertEqual(s["value_no_cost_items"], 2)
        self.assertEqual(s["value_no_cost_qty"], 20)

    def test_a_shelf_where_every_item_has_a_cost_says_nothing(self):
        self._stock("ALLCOST", 5, "4")
        s = rep.stock_report(self.db, self.ctx)
        self.assertEqual(s["value_no_cost_items"], 0)
        self.assertEqual(s["value_no_cost_qty"], 0)

    def test_the_warning_is_not_shown_to_whoever_may_not_see_cost(self):
        self._stock("NOCOST3", 3, None)
        people.add_user(self.db, self.ctx, username="asst1", full_name="A", password=PW, role_code="assistant")
        assistant = self.login("asst1", PW)
        self.assertNotIn("value_no_cost_items", rep.stock_report(self.db, assistant))
