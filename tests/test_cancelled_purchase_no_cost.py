"""A cancelled purchase leaves no cost behind on boxes that had none.

The move from the old program writes 0.00 for the stock it accepted with no cost, and a box found on the shelf may have no cost at all. A
purchase that arrives gives the item an average; when it is cancelled the arithmetic of the average has nothing to give back to such boxes,
and they kept the cost of an invoice that is no more: in the stock's value, in the cost of what is sold after it, and so in the profit.
Invented items and prices only.
"""
from __future__ import annotations

import random
import unittest
from datetime import date, timedelta
from decimal import Decimal

from app.catalog import repack
from app.inventory import adjust, service as inv
from app.reports import service as reports
from tests.helpers import today
from tests.test_cost_layers import FAR, Case, month_year

D = Decimal
SOON = date.today() + timedelta(days=200)                       # leaves the shelf before what is bought (FAR)


class NoCost(Case):
    def setUp(self):
        super().setUp()
        self.x = self.item("Nocostin Tab")

    def opening(self, units, cost, *, item=None, lot="OLD", owner="pharmacy"):
        """What the move wrote: `cost` None is an empty cost, 0 is the 0.00 of a line that was accepted without one."""
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, item or self.x, lot, SOON.isoformat(), owner=owner)
            inv.post_movement(self.db, self.ctx, item_id=item or self.x, qty_delta=units, batch_id=b, movement_type="opening",
                              unit_cost=None if cost is None else D(cost))

    def found(self, units):
        adjust.adjust(self.db, self.ctx, self.x, qty_delta=units, new_batch={"batch_no": "F1", "expiry": month_year(SOON)}, reason="found")

    def cancel(self, invoice):
        self.p.cancel(self.ctx, invoice, "الفاتورة غلط", None)

    def shelf(self):
        r = reports.stock_report(self.db, self.ctx)
        return r["value_cost"], r["value_no_cost_items"], r["value_no_cost_qty"]


class TestWhatIsLeftHasNoCost(NoCost):
    def test_boxes_at_0_00(self):
        """57 boxes of the move, six bought at 20.04 and the invoice cancelled: each of the 57 stayed at 1.91, 108.79 that nobody paid.
        Whether it happened hung on the way the sixth decimal of the average had been rounded."""
        self.opening(57, 0)
        before = self.shelf()
        wrong = self.buy(self.x, 6, 2004)
        self.assertEqual(self.shelf_cost(self.x), "1.908571")
        self.cancel(wrong)
        self.assertEqual((self.shelf_cost(self.x), self.shelf()), ("0.000000", before))
        self.assertEqual(before, (0, 1, 57))
        self.assertEqual(self.costs(self.sell(self.x, 2)), [(2, "0.000000")])
        self.assertEqual(self.profit()["cost"], 0)

    def test_boxes_with_no_cost_at_all(self):
        """Three boxes found on the shelf and a purchase typed on the wrong item at 90.00: they were worth 270.00 for good."""
        self.found(3)
        self.assertIsNone(self.shelf_cost(self.x))
        wrong = self.buy(self.x, 6, 9000)
        self.assertEqual(self.shelf(), (81000, 0, 0))
        self.cancel(wrong)
        self.assertEqual((self.shelf_cost(self.x), self.shelf()), (None, (0, 1, 3)))
        self.buy(self.x, 6, 2010)                                # the right one gives them its own cost, and nothing of the other
        self.assertEqual(self.shelf_cost(self.x), "20.100000")

    def test_typed_again_is_as_typed_once(self):
        self.opening(57, 0)
        for net in (6400, 2004):
            self.cancel(self.buy(self.x, 6, net))
        self.buy(self.x, 6, 2004)
        self.assertEqual(self.shelf_cost(self.x), "1.908571")

    def test_some_were_sold_and_one_came_back_in_between(self):
        self.opening(57, 0)
        wrong = self.buy(self.x, 6, 2010)
        sale = self.sell(self.x, 10)
        self.s.return_items(self.ctx, sale["id"], {sale["lines"][0]["id"]: 1}, refund_method="cash", reason="رجع علبة")
        self.cancel(wrong)
        self.assertEqual((self.shelf_cost(self.x), self.shelf()), ("0.000000", (0, 1, 48)))
        self.assertEqual(self.costs(sale), [(10, "1.914286")])   # a sale already made is never costed again

    def test_a_box_found_in_between_brings_nothing_of_it(self):
        """What is found is valued at the average of the day, and that was the cancelled purchase's."""
        for cost, left in ((0, "0.000000"), (None, None)):
            with self.subTest(cost=cost):
                self.x = self.item(f"Foundin {cost} Tab")
                self.opening(3, cost)
                wrong = self.buy(self.x, 6, 2010)
                self.found(1)
                self.assertGreater(D(self.db.one("SELECT unit_cost FROM stock_movements WHERE item_id=? AND movement_type='adjustment'", (self.x,))["unit_cost"]), 0)
                self.cancel(wrong)
                self.assertEqual(self.shelf_cost(self.x), left)

    def test_two_lines_of_the_item_in_one_invoice(self):
        for cost, left in ((0, "0.000000"), (None, None)):
            with self.subTest(cost=cost):
                y = self.item(f"Twolines {cost} Tab")
                self.opening(5, cost, item=y)
                self.no += 1
                i = self.p.create_manual(self.ctx, supplier_id=self.sup)
                v = lambda: self.p.get(self.ctx, i)["invoice"]["version"]     # noqa: B023, E731
                self.p.update_header(self.ctx, i, {"invoice_no": f"T{self.no}", "invoice_date": today()}, v())
                for lot, net in (("A1", 3000), ("A2", 8000)):
                    self.p.add_line(self.ctx, i, {"item_id": y, "qty": 2, "public_price": 10000, "discount_bp": (10000 - net), "unit_net_price": net,
                                                  "line_total": 2 * net, "batch_no": lot, "expiry_date": month_year(FAR)}, v())
                for x in self.p.get(self.ctx, i)["issues"]:
                    if x["level"] == "error":
                        self.p.acknowledge(self.ctx, i, x["code"], "سعر تجربة", x["line_id"], v())
                self.p.approve(self.ctx, i, v())
                self.assertGreater(D(self.shelf_cost(y)), 0)
                self.cancel(i)
                self.assertEqual(self.shelf_cost(y), left)

    def test_a_free_delivery_after_the_dear_ones_were_sold(self):
        """The item had a cost once; what stands on the shelf now came for nothing. And the same boxes counted in strips since."""
        for strips in (1, 2):
            with self.subTest(strips=strips):
                self.x = self.item(f"Freein {strips} Tab")
                self.buy(self.x, 2, 5000, expiry=SOON - timedelta(days=60))
                self.opening(10, 0, lot="FREE")
                if strips > 1:
                    repack.correct_pack(self.db, self.ctx, self.x, strips, "العلبة شريطين")
                self.sell(self.x, 2 * strips)
                wrong = self.buy(self.x, 6, 2010, lot="L2")
                self.sell(self.x, 9 * strips)
                self.cancel(wrong)
                self.assertEqual(self.shelf_cost(self.x), "0.000000")

    def test_the_hospitals_boxes_give_it_no_cost(self):
        self.opening(4, 5, owner="hospital", lot="HK-1")
        self.opening(3, None)
        self.cancel(self.buy(self.x, 6, 2010))
        self.assertIsNone(self.shelf_cost(self.x))

    def test_another_branch_has_its_own_cost(self):
        with self.db.transaction():
            self.db.execute("INSERT INTO branches (id, org_id, name) VALUES ('br2',?,'فرع آخر')", (self.ctx.org_id,))
            inv.post_movement(self.db, self.ctx, item_id=self.x, qty_delta=3, movement_type="opening", unit_cost=D(7), branch_id="br2")
        self.opening(3, None)
        self.cancel(self.buy(self.x, 6, 2010))
        self.assertEqual([(r["branch_id"], r["avg_cost"]) for r in self.db.all("SELECT branch_id, avg_cost FROM item_costs WHERE item_id=?", (self.x,))],
                         [("br2", "7.000000")])

    def test_the_same_with_the_cost_of_each_box_open(self):
        self.open_now()
        for cost, left in ((0, "0.000000"), (None, None)):
            with self.subTest(cost=cost):
                y = self.item(f"Openin {cost} Tab")
                self.opening(5, cost, item=y)
                self.cancel(self.buy(y, 6, 2010))
                self.assertEqual(self.shelf_cost(y), left)
        self.sound()


class TestWhatHasACostIsAsBefore(NoCost):
    def test_the_arithmetic_of_the_average(self):
        self.opening(10, 30)
        dear = self.buy(self.x, 10, 1000)
        self.cancel(dear)
        self.assertEqual(self.shelf_cost(self.x), "30.000000")
        cheap = self.buy(self.x, 10, 1000)
        self.sell(self.x, 9)                                     # nine at 20.00: 120.00 of the 300.00 are left to charge, on one box
        self.cancel(cheap)
        self.assertEqual(self.shelf_cost(self.x), "120.000000")

    def test_less_than_nothing_left_to_charge(self):
        """Eleven at 10.00 and ten at 90.00, ten sold at the average, the dear ones cancelled: the sum is below zero, and the average stays."""
        self.opening(11, 10)
        dear = self.buy(self.x, 10, 9000)
        self.sell(self.x, 10)
        self.cancel(dear)
        self.assertEqual(self.shelf_cost(self.x), "48.095238")

    def test_found_boxes_keep_the_cost_the_item_had(self):
        self.buy(self.x, 2, 5000)
        self.sell(self.x, 2)
        self.found(3)
        self.cancel(self.buy(self.x, 6, 2000, lot="L2"))
        self.assertEqual(self.shelf_cost(self.x), "50.000000")

    def test_found_boxes_beside_free_ones(self):
        """Three found at the 50.00 the item had, ten that came for nothing, six bought and cancelled after nine of the free ones were sold: the
        sum is below zero, but the three still have a cost, so the average stays as with any other (Codex on 1020)."""
        self.buy(self.x, 2, 5000)
        self.sell(self.x, 2)
        self.found(3)
        with self.db.transaction():                                  # the free ones leave first
            b = inv.get_or_create_batch(self.db, self.ctx, self.x, "FREE", (SOON - timedelta(days=90)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=self.x, qty_delta=10, batch_id=b, movement_type="opening", unit_cost=D(0))
        wrong = self.buy(self.x, 6, 9000, lot="L2")
        self.sell(self.x, 9)
        self.assertEqual(self.shelf_cost(self.x), "36.315790")
        self.cancel(wrong)
        self.assertEqual(self.shelf_cost(self.x), "36.315790")

    def test_an_old_invoice_given_back_has_its_own_cost(self):
        self.opening(3, None)
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=self.x, qty_delta=1, batch_id=self.lot(self.x, "OLD"), movement_type="sale_return",
                              unit_cost=D(7), ref_type="estock_sale_return", ref_id="S1", ref_line_id="1")
        self.cancel(self.buy(self.x, 6, 2010))
        self.assertEqual(self.shelf_cost(self.x), "7.000000")

    def test_a_purchase_cancelled_at_once_leaves_the_item_as_it_was(self):
        """Any item with something on its shelf, whatever it lived before."""
        rng = random.Random(2512)
        for n in range(40):
            y = self.item(f"Anyin {n} Tab")
            for k in range(rng.randint(1, 4)):
                what = rng.choice(("opening", "opening", "purchase", "sale"))
                if what == "opening":
                    self.opening(rng.randint(1, 30), rng.choice((None, 0, 0, "12.345678")), item=y, lot=f"O{k}")
                elif what == "purchase":
                    self.buy(y, rng.randint(1, 9), rng.randint(6200, 9100), lot=f"P{k}")
                elif held := inv.stock_for_item(self.db, self.ctx, y)["total_qty"]:
                    self.sell(y, rng.randint(1, held))
            held, before = inv.stock_for_item(self.db, self.ctx, y)["total_qty"], self.shelf_cost(y)
            if not held:
                continue
            boxes = rng.randint(1, 9)
            self.cancel(self.buy(y, boxes, rng.randint(6200, 9100), lot="WRONG"))
            after = self.shelf_cost(y)
            with self.subTest(item=n, held=held, before=before):
                if before is None or not D(before):
                    self.assertEqual(after, before)
                else:
                    self.assertLessEqual(abs(D(after) - D(before)) * held, D("0.000001") * (held + boxes))


if __name__ == "__main__":
    unittest.main()
