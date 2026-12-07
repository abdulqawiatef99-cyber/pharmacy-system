"""Track 10 (2026-12-06) money finding 2: the stock value panel summed cost as `avg_cost or 0`, so an item with
no recorded cost was worth nothing on the screen that answers "how much is on my shelves", and nothing on the
panel said so - while every other money screen prints "بدون تكلفة". The panel now says how many items and units
it valued at zero. The numbers themselves do not change: this adds a warning, it does not re-value anything.

Owner 05/12/2026 18:32: «الصنف اللي ملوش تكلفة مايتحسبش صفر في التكلفة وهو داخل في العدد وسعر الجمهور؛ يتعرض
منفصل (X صنف من غير تكلفة) ويتشال من حساب الربح المتوقع». So the panel now also says how much of the public-price
value stands on those items, how much of it the cost figure can answer for, and the expected profit of that part
alone - 190.00 of shelf with 90.00 of it costless is 80.00 of expected profit, not 170.00.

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


class TestTheCostlessShelfIsShownApartAndKeptOutOfTheProfit(DBTestCase):
    """Owner 05/12/2026 18:32. Three items on the shelf: one with a cost, two without. The two keep their place in
    the item count and in the public-price value, and they are the money the cost figure cannot answer for."""

    def _stock(self, name, qty, price, cost):
        item = cat.create_item(self.db, self.ctx, {"name_en": name, "pack_size": 1, "public_price": price})
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, item, name[:6],
                                        (date.fromisoformat(today()) + timedelta(days=20)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=qty, batch_id=b, movement_type="purchase",
                              unit_cost=Decimal(cost) if cost is not None else None)
        return item

    def test_three_items_one_priced_and_two_costless(self):
        self._stock("PRICED", 1, 10000, "20")
        self._stock("NOCOST50", 1, 5000, None)
        self._stock("NOCOST40", 1, 4000, None)
        s = rep.stock_report(self.db, self.ctx)
        self.assertEqual(sum(c["items"] for c in s["value_by_category"]), 3)   # the count still holds all three
        self.assertEqual(s["value_cost"], 2000)        # 20.00: the priced item alone, nothing added as zero
        self.assertEqual(s["value_retail"], 19000)     # 190.00: every item at its public price
        self.assertEqual(s["value_no_cost_items"], 2)
        self.assertEqual(s["value_no_cost_qty"], 2)
        self.assertEqual(s["value_no_cost_retail"], 9000)     # 90.00 standing on items with no cost
        self.assertEqual(s["value_retail_priced"], 10000)     # 100.00 the cost figure can answer for
        self.assertEqual(s["value_profit_expected"], 8000)    # 80.00, not the 170.00 retail minus cost reads
        # 190.00 against 20.00 is 9.5 of markup, which is not a margin this shelf has; the priced item alone is
        # 100.00 against 20.00, 5.0
        self.assertEqual(Decimal(s["value_retail"]) / Decimal(s["value_cost"]), Decimal("9.5"))
        self.assertEqual(Decimal(s["value_retail_priced"]) / Decimal(s["value_cost"]), Decimal("5"))

    def test_a_shelf_where_every_item_has_a_cost_carries_nothing_apart(self):
        self._stock("ALLCOST1", 2, 3000, "10")
        self._stock("ALLCOST2", 1, 5000, "25")
        s = rep.stock_report(self.db, self.ctx)
        self.assertEqual(s["value_no_cost_items"], 0)
        self.assertEqual(s["value_no_cost_retail"], 0)
        self.assertEqual(s["value_retail_priced"], s["value_retail"])
        self.assertEqual(s["value_profit_expected"], s["value_retail"] - s["value_cost"])

    def test_a_zero_cost_written_by_the_import_is_no_cost(self):
        # the E-Stock import posts a line the pharmacy accepted as zero-cost at 0.00 (accept_zero_cost), and
        # app/inventory/service.py stores that as the item's average cost: the panel cannot answer with a 0.00,
        # so the item is costless here - a 70.00 item must not read as 70.00 of expected profit
        item = self._stock("ZEROCOST", 1, 7000, "0")
        stored = self.db.one("SELECT avg_cost FROM item_costs WHERE item_id=?", (item,))
        self.assertEqual(Decimal(stored["avg_cost"]), 0)   # the state the import leaves behind: a stored zero
        s = rep.stock_report(self.db, self.ctx)
        self.assertEqual(s["value_cost"], 0)
        self.assertEqual(s["value_no_cost_items"], 1)
        self.assertEqual(s["value_no_cost_retail"], 7000)
        self.assertEqual(s["value_retail_priced"], 0)
        self.assertEqual(s["value_profit_expected"], 0)

    def test_the_three_figures_go_to_whoever_may_see_cost_and_to_no_one_else(self):
        self._stock("NOCOST4", 1, 5000, None)
        keys = ("value_no_cost_retail", "value_retail_priced", "value_profit_expected")
        owner = rep.stock_report(self.db, self.ctx)          # the owner's own report carries all three
        for key in keys:
            self.assertIn(key, owner)
        people.add_user(self.db, self.ctx, username="asst2", full_name="A", password=PW, role_code="assistant")
        assistant = self.login("asst2", PW)
        s = rep.stock_report(self.db, assistant)
        for key in keys:
            self.assertNotIn(key, s)
