"""What was sold before an item's pack was corrected, in the reports that add up quantities.

Ten boxes sold while the card said «box of 1» are 240 sachets once it says 24. The best sellers and the distribution
table added the ten to the sachets sold after it and read «16 sachets»: a quantity that never was, until the last of the
old sales left the period. Each sale keeps the pack it was sold in (`sale_allocations.pack_size`). Invented figures."""
from datetime import date, timedelta
from decimal import Decimal

from app.catalog import repack, service as cat
from app.inventory import service as inv
from app.sales.service import local_day_bounds
from tests.test_owner_plan_priority_1_2 import PlanCase


class TestAPackCorrectedAfterItsSales(PlanCase):
    def setUp(self):
        super().setUp()
        self.call("POST", "/api/cash/open", 201, json={"opening_cash": 100000})

    def item(self, pack, stock, price=24000):
        i = cat.create_item(self.db, self.ctx, {"name_en": f"Probe Sachet {pack}", "pack_size": pack, "public_price": price})
        with self.db.transaction():
            lot = inv.get_or_create_batch(self.db, self.ctx, i, "S1", self.expiry)
            inv.post_movement(self.db, self.ctx, item_id=i, qty_delta=stock, batch_id=lot, movement_type="purchase", unit_cost=Decimal("1"))
        return i

    def best(self, item, since=None, until=None):
        r = self.call("GET", f"/api/reports/sales?from={since or self.today}&to={until or since or self.today}")
        return next((x["qty"], x["revenue"]) for x in r["top_items"] if x["item_id"] == item)

    def table(self):
        t = self.call("GET", "/api/reports/distribution")["totals"]
        return t["sold_qty"], t["sold_value"]

    def test_boxes_before_it_and_sachets_after_it(self):
        item = self.item(1, 30)
        self.sell(item, packs=10)
        self.assertEqual((self.best(item), self.table()), ((10, 240000), (10, 240000)))
        repack.correct_pack(self.db, self.ctx, item, 24, "العلبة 24 كيس", base_unit_name="كيس")
        self.assertEqual((self.best(item), self.table()), ((240, 240000), (240, 240000)))
        self.sell(item, units=6)
        self.assertEqual((self.best(item), self.table()), ((246, 246000), (246, 246000)))

    def test_a_box_that_came_back_before_it_in_a_later_period(self):
        """Three sold two days ago and one back yesterday: the first day keeps its three, the two days have two."""
        item = self.item(1, 30)
        s = self.sell(item, packs=3)
        self.call("POST", f"/api/sales/{s['id']}/return", json={"lines": {s["lines"][0]["id"]: 1}, "refund_method": "cash", "reason": "اختبار"})
        days = [(date.fromisoformat(self.today) - timedelta(days=n)).isoformat() for n in (2, 1)]
        with self.db.transaction():
            for table, column, day in (("sales", "completed_at", days[0]), ("sale_returns", "created_at", days[1])):
                self.db.execute(f"UPDATE {table} SET {column}=?", (local_day_bounds(date.fromisoformat(day))[0],))
        repack.correct_pack(self.db, self.ctx, item, 24, "العلبة 24 كيس", base_unit_name="كيس")
        self.assertEqual((self.best(item, days[0]), self.best(item, *days)), ((72, 72000), (48, 48000)))

    def test_corrected_downwards(self):
        """A sachet of a box of 24, once the card says «box of 1», is a part of a unit: never written as nothing sold."""
        item = self.item(24, 49)
        self.sell(item, units=1)
        repack.correct_pack(self.db, self.ctx, item, 1, "بيتباع بالعلبة")
        self.assertEqual((self.best(item), self.table()), ((1, 1000), (1, 1000)))
