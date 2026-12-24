"""A box a customer gave back, or whose sale was cancelled, is again of the purchase that brought it.

`lot_receipts` (app/purchasing/service.py) read it as a delivery of nobody's: after one box sold and given back, with every box of the purchase on the
shelf, the purchase could not be cancelled («الكمية غير متاحة في المخزون (ربما بيعت)») and one box of it could not go back to its supplier. Now its units
go back to the receipts that very sale took them from, as their cost does (app/inventory/layers.py). Invented items, suppliers and prices only.
"""
from __future__ import annotations

import random

from app.core.errors import Conflict
from app.inventory import service as inv
from app.procurement import returns
from app.purchasing.service import lot_receipts
from tests.test_cost_layers import Case
from tests.test_expired_returns import Expired


class BackCase(Case):
    def lot(self, item):
        return self.db.one("SELECT id FROM batches WHERE org_id=? AND item_id=?", (self.ctx.org_id, item))["id"]

    def shelf(self, item):
        return self.db.one("SELECT coalesce(sum(qty),0) q FROM stock_balances WHERE org_id=? AND item_id=?", (self.ctx.org_id, item))["q"]

    def owes(self, supplier):
        return self.db.one("SELECT coalesce(sum(amount),0) a FROM supplier_ledger WHERE org_id=? AND supplier_id=?", (self.ctx.org_id, supplier))["a"]

    def receipts(self, item):
        """[(the purchase, or None: goods no invoice brought; units still its own; of them, on the shelf)], in the order they came."""
        return [(r["ref_id"], r["left"], r["on_shelf"]) for r in lot_receipts(self.db, self.ctx, self.ctx.branch_id, item, self.lot(item))]

    def cancel_purchase(self, invoice):
        return self.p.cancel(self.ctx, invoice, "الفاتورة اتكتبت غلط", self.p.get(self.ctx, invoice)["invoice"]["version"])

    def to_supplier(self, supplier, invoice, units):
        line = self.p.get(self.ctx, invoice)["lines"][0]["id"]
        return returns.create_from_invoice(self.db, self.ctx, supplier, invoice,
                                           [{"purchase_line_id": line, "paid_units": units, "bonus_units": 0, "reason": "damaged"}])

    def undo(self, sale, units=None):
        """The sale cancelled, or `units` of its first line given back."""
        if units is None:
            return self.s.void(self.ctx, sale["id"], "غلط في الصنف")
        return self.s.return_items(self.ctx, sale["id"], {sale["lines"][0]["id"]: units}, refund_method="cash", reason="رجعه العميل")


class TestTheBoxCameBack(BackCase):
    WAYS = (("cancelled", None), ("given back", 1))

    def test_the_purchase_can_be_cancelled(self):
        for how, units in self.WAYS:
            with self.subTest(how=how):
                it = self.item(f"Zan {how} Tab")
                before = self.owes(self.sup)
                i = self.buy(it, 7, 8000)
                self.undo(self.sell(it, 1), units)
                self.assertEqual((self.shelf(it), self.receipts(it)), (7, [(i, 7, 7)]))
                self.cancel_purchase(i)
                self.assertEqual((self.shelf(it), self.owes(self.sup)), (0, before))

    def test_all_of_it_can_go_back_to_its_supplier_and_no_more(self):
        for how, units in self.WAYS:
            with self.subTest(how=how):
                it = self.item(f"Wexor {how} Tab")
                before = self.owes(self.sup)
                i = self.buy(it, 7, 8000)
                self.undo(self.sell(it, 1), units)
                self.to_supplier(self.sup, i, 7)
                self.assertEqual((self.shelf(it), self.owes(self.sup), self.receipts(it)), (0, before, [(i, 0, 0)]))
                with self.assertRaises(Conflict):
                    self.to_supplier(self.sup, i, 1)

    def test_the_last_box_follows_the_others_to_its_supplier(self):
        it = self.item()
        i = self.buy(it, 7, 8000)
        sale = self.sell(it, 1)
        self.to_supplier(self.sup, i, 6)
        self.assertEqual(self.receipts(it), [(i, 1, 0)])
        with self.assertRaises(Conflict):                      # it is with the customer
            self.to_supplier(self.sup, i, 1)
        self.undo(sale, 1)
        self.to_supplier(self.sup, i, 1)
        self.assertEqual((self.shelf(it), self.receipts(it)), (0, [(i, 0, 0)]))

    def test_it_is_sold_first_again(self):
        it = self.item()
        old, new = self.buy(it, 2, 8000), self.buy(it, 2, 8000, supplier=self.sup2)
        sale = self.sell(it, 3)
        self.undo(sale, 3)
        self.assertEqual(self.receipts(it), [(old, 2, 2), (new, 2, 2)])
        self.sell(it, 1)
        self.assertEqual(self.receipts(it), [(old, 2, 1), (new, 2, 2)])


class TestTheExpired(Expired, BackCase):
    def test_an_expired_lot_stands_whole_under_its_invoice(self):
        """The box a customer gave back was offered apart, as goods with no invoice, which their supplier does not take."""
        it = self.item()
        i = self.buy(it, 7, 8000)
        self.undo(self.sell(it, 2), 2)
        self.expire(it)
        self.assertEqual([(w["qty"], w["invoice_id"], w["supplier_id"]) for w in self.board()["waiting"]], [(7, i, self.sup)])


class TestTwoDeliveriesInOneLot(BackCase):
    def test_each_box_goes_back_to_the_delivery_its_own_sale_took_it_from(self):
        """Five of the first supplier's sold, then one of the second's; the first sale is cancelled."""
        it = self.item()
        first, second = self.buy(it, 5, 8000), self.buy(it, 5, 8000, supplier=self.sup2)
        sale = self.sell(it, 5)
        self.sell(it, 1)
        self.undo(sale)
        self.assertEqual(self.receipts(it), [(first, 5, 5), (second, 5, 4)])
        with self.assertRaises(Conflict):                      # one box of the second purchase is sold: nine on the shelf do not make it whole
            self.cancel_purchase(second)
        with self.assertRaises(Conflict):
            self.to_supplier(self.sup2, second, 5)
        self.cancel_purchase(first)
        self.assertEqual((self.shelf(it), self.receipts(it)), (4, [(first, 0, 0), (second, 5, 4)]))

    def test_a_part_given_back_is_the_last_that_was_taken(self):
        it = self.item()
        first, second = self.buy(it, 2, 8000), self.buy(it, 2, 8000, supplier=self.sup2)
        sale = self.sell(it, 3)                                # two of the first, one of the second
        self.undo(sale, 1)
        self.assertEqual(self.receipts(it), [(first, 2, 0), (second, 2, 2)])
        self.undo(sale, 1)
        self.assertEqual(self.receipts(it), [(first, 2, 1), (second, 2, 2)])

    def test_what_a_count_finds_is_still_nobodys(self):
        it = self.item()
        i = self.buy(it, 3, 8000)
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=it, qty_delta=2, batch_id=self.lot(it), movement_type="adjustment", ref_type="count_session", ref_id="c1")
        self.assertEqual(self.receipts(it), [(i, 3, 3), (None, 2, 2)])

    def test_any_day_of_selling_and_giving_back_leaves_each_box_with_one_owner(self):
        """Two suppliers, one lot, eighty acts by chance: no receipt has more on the shelf than is still its own, all of them together are the shelf,
        and a purchase is cancelled only when every box of it is there."""
        chance, it, sales, bought = random.Random(41), self.item(), [], []
        for n in range(80):
            act = chance.choice(("buy", "sell", "sell", "sell", "back", "back", "cancel", "supplier", "undo purchase"))
            if act == "buy" or not bought:
                who = chance.choice((self.sup, self.sup2))
                bought.append([self.buy(it, chance.randint(1, 4), 8000, supplier=who), who])
            elif act == "sell" and self.shelf(it):
                sale = self.sell(it, chance.randint(1, min(4, self.shelf(it))))
                sales.append([sale, sale["lines"][0]["qty_base"], False])
            elif act in ("back", "cancel") and sales:
                s = chance.choice(sales)
                if act == "cancel" and not s[2]:
                    self.undo(s[0])
                    sales.remove(s)
                elif act == "back":
                    k = chance.randint(1, s[1])
                    self.undo(s[0], k)
                    s[1], s[2] = s[1] - k, True
                    if not s[1]:
                        sales.remove(s)
            elif act in ("supplier", "undo purchase"):
                b = chance.choice(bought)
                own = {r[0]: r for r in self.receipts(it)}[b[0]]
                if act == "supplier" and own[2]:
                    self.to_supplier(b[1], b[0], chance.randint(1, own[2]))
                elif act == "undo purchase":
                    if own[1] == own[2]:
                        self.cancel_purchase(b[0])
                        bought.remove(b)
                    else:
                        with self.assertRaises(Conflict):
                            self.cancel_purchase(b[0])
            now = self.receipts(it)
            self.assertTrue(all(0 <= on <= left for _, left, on in now), (n, act, now))
            self.assertEqual((sum(on for _, _, on in now), {r for r, _, _ in now if r is None}), (self.shelf(it), set()), (n, act, now))
