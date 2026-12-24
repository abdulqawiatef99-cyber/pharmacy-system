"""No cost, no margin: a profit is never worked out of a cost of 0.00, which is what the move from the old program writes for stock it
accepted without one (`inventory.service.no_cost`).

The owner's own sale line said «تكلفة 0.00 · ربح 50.00» of such a box, its card «ربح 100%», the alternatives and the small change offered it
first for its margin, and the best sellers gave its whole price as profit. Each of these places has its word for a cost that is not known, and
said it of an empty one only. Invented names and prices.
"""
from __future__ import annotations

import unittest
from decimal import Decimal

from app.catalog import alternatives, card, service as cat
from app.inventory import layers, service as inv
from app.reports import cost_per_lot
from app.reports.service import sales_report
from app.sales import change_fill
from tests.helpers import today
from tests.test_cost_layers import FAR, Case


class TestNoMargin(Case):
    def three(self, tag, price=5000, units=4, dear=Decimal(30)):
        out = {}
        for name, cost in (("Emptied", None), ("Zeroed", Decimal(0)), ("Paided", dear)):
            i = cat.create_item(self.db, self.ctx, {"name_en": f"{name} {tag} 5mg 1 tab", "pack_size": 1, "public_price": price}, force=True)
            with self.db.transaction():
                b = inv.get_or_create_batch(self.db, self.ctx, i, "L1", FAR.isoformat())
                inv.post_movement(self.db, self.ctx, item_id=i, qty_delta=units, batch_id=b, movement_type="opening", unit_cost=cost)
            out[name] = i
        return out

    def line(self, item, units=2):
        """(cost, a unit's, profit, the boxes it takes, the boxes beside its lot) on the owner's own invoice."""
        sid = self.s.create(self.ctx)
        self.s.add_line(self.ctx, sid, item, units=units)
        l = self.s.get(self.ctx, sid)["lines"][0]
        self.s.discard(self.ctx, sid)
        return l["cost"], l["cost_unit"], l["margin"], l.get("cost_lots"), [b.get("boxes") for b in l["item"].get("batches") or ()]

    def test_the_owners_sale_line(self):
        items = self.three("line")
        self.assertEqual({n: self.line(i)[:3] for n, i in items.items()},
                         {"Emptied": (None, None, None), "Zeroed": (None, None, None), "Paided": (6000, 3000, 4000)})

    def test_the_owners_sale_line_with_the_cost_of_each_box_open(self):
        self.open_now()
        items = self.three("own")
        got = {n: self.line(i) for n, i in items.items()}
        self.assertEqual({n: x[:3] for n, x in got.items()}, {"Emptied": (None, None, None), "Zeroed": (None, None, None), "Paided": (6000, 3000, 4000)})
        self.assertEqual({n: x[3] for n, x in got.items()}, {"Emptied": [], "Zeroed": [], "Paided": [{"qty": 2, "cost_pack": 3000, "discount_bp": 4000}]})
        self.assertEqual([len(b) for x in got.values() for b in x[4]], [0, 0, 1])
        said = {n: cost_per_lot.of_item(self.db, self.ctx, i) for n, i in items.items()}                       # the item's card
        self.assertEqual({n: [(b["cost_pack"], b["discount_bp"]) for lot in x.values() for b in lot] for n, x in said.items()},
                         {"Emptied": [(None, None)], "Zeroed": [(None, None)], "Paided": [(3000, 4000)]})
        self.assertTrue(layers.on(self.db, self.ctx.org_id))

    def test_a_line_that_takes_a_box_with_a_cost_and_one_without(self):
        self.open_now()
        i = self.three("both", units=1)["Zeroed"]
        self.buy(i, 1, 4000, price=5000)
        self.assertEqual(self.line(i)[:3], (None, None, None))

    def test_the_card(self):
        said = {n: card.card(self.db, self.ctx, i) for n, i in self.three("card").items()}
        self.assertEqual({n: (c.get("avg_cost_pack"), c.get("margin_pct")) for n, c in said.items()},
                         {"Emptied": (None, None), "Zeroed": (None, None), "Paided": (3000, 40.0)})

    def test_the_alternatives(self):
        items = self.three("alt")
        rows = [dict(r) for r in self.db.all("SELECT * FROM items WHERE id IN (?,?,?) ORDER BY name_en DESC", tuple(items.values()))]
        ranked = alternatives.rank(self.db, self.ctx, rows)
        self.assertEqual([(r["name_en"].split()[0], r["margin_bp"]) for r in ranked], [("Paided", 4000), ("Emptied", None), ("Zeroed", None)])

    def test_the_small_change(self):
        """Three things for five pounds that expire in one month: the one whose profit is known is offered first."""
        self.three("change", price=500, dear=Decimal(3))
        self.assertEqual([r["name_en"].split()[0] for r in change_fill.suggestions(self.db, self.ctx, 500)["items"]], ["Paided", "Emptied", "Zeroed"])

    def test_the_best_sellers(self):
        for i in self.three("best").values():
            self.sell(i, 1)
        self.assertEqual({r["name_en"].split()[0]: r.get("profit") for r in sales_report(self.db, self.ctx, today(), today())["top_items"]},
                         {"Emptied": None, "Zeroed": None, "Paided": 2000})


if __name__ == "__main__":
    unittest.main()
