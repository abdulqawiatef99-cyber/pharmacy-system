"""Track 10 (2026-12-06) money finding 3: a write-off on an item with no recorded cost reaches the owner, but the
matching surplus does not - +3 "found" on a cost-less item left stock at 8, value 0, and nobody was told. Units
that look free on the shelf and cost nothing on the books. The surplus now notifies too. No figure changes.

Synthetic data only."""
from datetime import date, timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.inventory import adjust, service as inv
from tests.helpers import DBTestCase, today


class Base(DBTestCase):
    def setUp(self):
        super().setUp()
        self.item = cat.create_item(self.db, self.ctx, {"name_en": "No Cost Item", "pack_size": 1,
                                                       "public_price": 2000})
        self.priced = cat.create_item(self.db, self.ctx, {"name_en": "Priced Item", "pack_size": 1,
                                                         "public_price": 2000})

    def stock(self, item, qty, cost):
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, item, f"B{qty}",
                                        (date.fromisoformat(today()) + timedelta(days=300)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=qty, batch_id=b,
                              movement_type="purchase", unit_cost=Decimal(cost) if cost is not None else None)

    def notes(self):
        return [dict(r) for r in self.db.all(
            "SELECT kind, severity, title FROM notifications WHERE org_id=? ORDER BY created_at", (self.ctx.org_id,))]


class TestASurplusOnAnItemWithNoCostIsReported(Base):
    def test_found_three_on_a_cost_less_item_reaches_the_owner(self):
        self.stock(self.item, 5, None)
        adjust.adjust(self.db, self.ctx, self.item, qty_delta=3, reason="found")
        n = self.notes()
        self.assertEqual(len(n), 1)
        self.assertEqual(n[0]["kind"], "stock_surplus")
        self.assertEqual(n[0]["severity"], "warning")
        self.assertIn("+3", n[0]["title"])
        self.assertIn("بدون تكلفة", n[0]["title"])
        # and the figures are exactly what they were: the stock moved, the value did not
        self.assertEqual(inv.stock_for_item(self.db, self.ctx, self.item)["total_qty"], 8)

    def test_a_write_off_on_the_same_item_still_notifies_as_before(self):
        self.stock(self.item, 5, None)
        adjust.adjust(self.db, self.ctx, self.item, qty_delta=-2, reason="lost")
        self.assertEqual([(x["kind"], x["severity"]) for x in self.notes()], [("stock_loss", "warning")])

    def test_a_surplus_on_a_priced_item_stays_quiet(self):
        self.stock(self.priced, 5, "10")
        adjust.adjust(self.db, self.ctx, self.priced, qty_delta=3, reason="found")
        self.assertEqual(self.notes(), [])

    def test_a_write_off_on_a_priced_item_still_notifies(self):
        self.stock(self.priced, 5, "10")
        adjust.adjust(self.db, self.ctx, self.priced, qty_delta=-2, reason="lost")
        self.assertEqual([(x["kind"], x["severity"]) for x in self.notes()], [("stock_loss", "warning")])
