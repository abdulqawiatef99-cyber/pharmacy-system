"""Shelf cost after a customer return and after a void (owner 05/12/2026, 18:32): the units that come back go
on the shelf at the cost they left it with, through the same moving weighted average a purchase uses.

The shelf cost (`item_costs.avg_cost`) is the pharmacy's cost of the units on the shelf. A purchase reweighs
it: (old cost x units before + this layer's cost x its units) / units after. A return and a void are the same
kind of addition, so they must reweigh it the same way, at the cost the units were sold at (the moving average
on the sale's allocation). Before this, a return or a void put the units back and left the shelf cost where it
was: four units bought at 10.00 coming back onto a shelf of sixteen at 22.50 left 22.500000 instead of 20.00,
so every later sale, profit figure and stock value carried the wrong cost.

Synthetic data only: invented items, invented prices.
"""
from __future__ import annotations

import unittest
from datetime import date, timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.inventory import service as inv
from app.sales.cash import CashDrawer
from app.sales.service import Sales
from tests.helpers import DBTestCase

T = date.today()


def buy(db, ctx, item, qty, cost, batch="B1"):
    """A purchase layer of `qty` base units at `cost` EGP per base unit, through the one stock writer."""
    with db.transaction():
        b = inv.get_or_create_batch(db, ctx, item, batch, (T + timedelta(days=400)).isoformat())
        inv.post_movement(db, ctx, item_id=item, qty_delta=qty, batch_id=b, movement_type="purchase",
                          unit_cost=Decimal(cost))
    return b


def shelf_cost(db, ctx, item):
    r = db.one("SELECT avg_cost FROM item_costs WHERE org_id=? AND branch_id=? AND item_id=?",
               (ctx.org_id, ctx.branch_id, item))
    return r["avg_cost"] if r else None


def on_shelf(db, ctx, item):
    return inv.stock_for_item(db, ctx, item)["total_qty"]


class ShelfCostCase(DBTestCase):
    def setUp(self):
        super().setUp()
        self.s = Sales(self.db)
        CashDrawer(self.db).open(self.ctx, 200000)

    def item(self, price=3000, name="Shelf Cost Tab"):
        return cat.create_item(self.db, self.ctx, {"name_en": name, "pack_size": 1, "public_price": price})

    def sell(self, item, units):
        sid = self.s.create(self.ctx)
        d = self.s.add_line(self.ctx, sid, item, units=units)
        f = self.s.safety_check(self.ctx, sid)
        return self.s.complete(self.ctx, sid, payments=[{"method": "cash", "amount": d["total"]}],
                               safety_decisions={i: "ok" for i in range(len(f))},
                               confirm_below_cost=True)

    def return_units(self, sale, line_id, units):
        return self.s.return_items(self.ctx, sale["id"], {line_id: units}, refund_method="cash",
                                   reason="العميل رجع الكمية")


class TestReturnReweighsTheShelfCost(ShelfCostCase):
    """The owner's numbers, as the evidence: four units back at 10.00 onto sixteen at 22.50."""

    def test_four_units_back_at_10_00_take_22_500000_down_to_20_00(self):
        item = self.item()
        buy(self.db, self.ctx, item, 4, "10.00", batch="B1")
        sale = self.sell(item, 4)                     # the whole first lot leaves at its 10.00 cost
        self.assertEqual(on_shelf(self.db, self.ctx, item), 0)
        buy(self.db, self.ctx, item, 16, "22.50", batch="B2")   # the shelf restocked higher
        self.assertEqual((on_shelf(self.db, self.ctx, item), shelf_cost(self.db, self.ctx, item)),
                         (16, "22.500000"))

        self.return_units(sale, sale["lines"][0]["id"], 4)

        # (16 x 22.50 + 4 x 10.00) / 20 = 20.00: what the four units really cost, not the 22.50 they never cost
        self.assertEqual(on_shelf(self.db, self.ctx, item), 20)
        self.assertEqual(shelf_cost(self.db, self.ctx, item), "20.000000")

    def test_the_owners_big_numbers_966_67(self):
        item = self.item(price=150000, name="Shelf Cost Big")
        buy(self.db, self.ctx, item, 2, "900.00", batch="B1")
        sale = self.sell(item, 2)
        buy(self.db, self.ctx, item, 1, "1100.00", batch="B2")
        self.assertEqual((on_shelf(self.db, self.ctx, item), shelf_cost(self.db, self.ctx, item)),
                         (1, "1100.000000"))

        self.return_units(sale, sale["lines"][0]["id"], 2)

        # (1 x 1100.00 + 2 x 900.00) / 3 = 966.666666... -> 966.666667, the 966.67 the owner reads
        self.assertEqual(on_shelf(self.db, self.ctx, item), 3)
        self.assertEqual(shelf_cost(self.db, self.ctx, item), "966.666667")

    def test_a_partial_return_reweighs_only_what_came_back(self):
        item = self.item(name="Shelf Cost Partial")
        buy(self.db, self.ctx, item, 10, "12.00", batch="B1")
        sale = self.sell(item, 4)
        buy(self.db, self.ctx, item, 5, "30.00", batch="B2")     # (6 x 12 + 5 x 30) / 11 = 20.181818
        self.assertEqual(shelf_cost(self.db, self.ctx, item), "20.181818")

        self.return_units(sale, sale["lines"][0]["id"], 1)

        # (11 x 20.181818 + 1 x 12.00) / 12 = 19.50: the three units that never came back keep their weight
        self.assertEqual(on_shelf(self.db, self.ctx, item), 12)
        self.assertEqual(shelf_cost(self.db, self.ctx, item), "19.500000")


class TestVoidReweighsTheShelfCost(ShelfCostCase):
    def test_a_void_puts_the_units_back_at_their_cost_like_a_return(self):
        item = self.item(name="Shelf Cost Void")
        buy(self.db, self.ctx, item, 3, "12.00", batch="B1")
        sale = self.sell(item, 2)
        buy(self.db, self.ctx, item, 4, "20.00", batch="B2")     # (1 x 12 + 4 x 20) / 5 = 18.40
        self.assertEqual((on_shelf(self.db, self.ctx, item), shelf_cost(self.db, self.ctx, item)),
                         (5, "18.400000"))

        self.s.void(self.ctx, sale["id"], "العميل لغى الفاتورة قبل ما يمشي")

        # (5 x 18.40 + 2 x 12.00) / 7 = 16.571428...
        self.assertEqual(on_shelf(self.db, self.ctx, item), 7)
        self.assertEqual(shelf_cost(self.db, self.ctx, item), "16.571429")


class TestReturnWithNoKnownCost(ShelfCostCase):
    """A unit whose cost was never known (untracked stock, an E-Stock invoice) cannot reweigh anything:
    the return must not invent a cost or crash, and the shelf cost stays as it was."""

    def test_a_return_with_no_cost_leaves_the_shelf_cost_alone(self):
        item = self.item(name="Shelf Cost Unknown")
        with self.db.transaction():                   # a lot with no cost at all: no item_costs row
            b = inv.get_or_create_batch(self.db, self.ctx, item, "B1", (T + timedelta(days=400)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=4, batch_id=b,
                              movement_type="opening")
        self.assertIsNone(shelf_cost(self.db, self.ctx, item))
        sale = self.sell(item, 2)

        self.return_units(sale, sale["lines"][0]["id"], 2)

        self.assertEqual(on_shelf(self.db, self.ctx, item), 4)
        self.assertIsNone(shelf_cost(self.db, self.ctx, item))
        self.assertEqual(inv.verify_balances(self.db, self.ctx.org_id), [])


if __name__ == "__main__":
    unittest.main()
