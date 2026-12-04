"""Review c13: the shortages list counts only sellable stock (not expired lots), and its 60-day sales are
this branch's sales net of returns."""
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

from app.catalog import card, service as cat
from app.inventory import service as inv
from app.procurement import suppliers as sup
from app.sales.cash import CashDrawer
from tests.test_cashier_acceptance import Base, T


class TestShortagesStockSold(Base):
    def row(self, item_id, ctx=None):
        return next((x for x in sup.shortages(self.db, ctx or self.ctx) if x["id"] == item_id), None)

    def test_expired_stock_is_not_on_hand(self):
        old = cat.create_item(self.db, self.ctx, {"name_en": "Synthetic Syrup 100ml", "pack_size": 1,
                                                  "public_price": 2000})
        cat.update_item(self.db, self.ctx, old, {"min_stock": 5})
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, old, "X1", (T - timedelta(days=3)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=old, qty_delta=10, batch_id=b,
                              movement_type="purchase", unit_cost=Decimal("10"))
        r = self.row(old)
        self.assertIsNotNone(r)                                  # ten expired units are not cover
        self.assertEqual((r["stock"], r["expired"]), (0, 10))
        self.assertIn("below_min", r["reasons"])

    def test_sales_net_of_returns(self):
        self.cd.open(self.ctx, 0)
        a = self.sell(units=2)
        self.s.return_items(self.ctx, a["id"], {a["lines"][0]["id"]: 2}, refund_method="cash", reason="مرتجع")
        b = self.sell(units=4)
        self.s.return_items(self.ctx, b["id"], {b["lines"][0]["id"]: 1}, refund_method="cash", reason="مرتجع")
        card.set_shortage(self.db, self.ctx, self.pan, True)
        self.assertEqual(self.row(self.pan)["sold_60d"], 3)     # 2 - 2 + 4 - 1

    def test_other_branch_sales_not_counted(self):
        with self.db.transaction():
            self.db.execute("INSERT INTO branches (id, org_id, name) VALUES ('br2', ?, 'فرع تاني')", (self.ctx.org_id,))
        there = replace(self.ctx, branch_id="br2")
        with self.db.transaction():
            bt = inv.get_or_create_batch(self.db, there, self.pan, "B2", (T + timedelta(days=400)).isoformat())
            inv.post_movement(self.db, there, item_id=self.pan, qty_delta=10, batch_id=bt,
                              movement_type="purchase", unit_cost=Decimal("15"), branch_id="br2")
        CashDrawer(self.db).open(there, 0)
        self.sell(ctx=there, units=4)
        card.set_shortage(self.db, self.ctx, self.pan, True)
        self.assertEqual(self.row(self.pan)["sold_60d"], 0)
        card.set_shortage(self.db, there, self.pan, True)
        self.assertEqual(self.row(self.pan, there)["sold_60d"], 4)


if __name__ == "__main__":
    import unittest
    unittest.main()
