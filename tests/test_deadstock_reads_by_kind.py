"""The report of what does not sell asks the ledger for its sales and its purchases, not for every movement of every item in turn:
three years of work took 22 s on the counter's machine (23/12/2026). More of its figures: tests/test_deadstock_program.py."""
from decimal import Decimal

from app.catalog import service as catalog
from app.inventory import service as inventory
from app.reports import deadstock_program
from tests.test_api import APICase
from tests.test_perf_queries import QueryRecorder


class TestDeadstockReadsByKind(APICase):
    def setUp(self):
        super().setUp()
        self.items = [catalog.create_item(self.db, self.ctx, {"name_en": f"Shelf Probe {i}", "pack_size": 1, "public_price": 1000}) for i in range(3)]
        self.lots = []
        with self.db.transaction():
            for item in self.items:
                self.lots.append(inventory.get_or_create_batch(self.db, self.ctx, item, "B", "2030-01-01"))
                inventory.post_movement(self.db, self.ctx, item_id=item, qty_delta=9, batch_id=self.lots[-1], movement_type="purchase",
                                        unit_cost=Decimal("5"))

    def test_the_ledger_is_read_by_the_kind_of_movement(self):
        with QueryRecorder(self.db) as seen:
            deadstock_program.report(self.db, self.ctx, days=90)
        asked = [q for q in seen.selects() if "FROM stock_movements m" in q]
        self.assertEqual(len(asked), 2)
        for q in asked:
            plan = [r[3] for r in self.db.conn.execute("EXPLAIN QUERY PLAN " + q).fetchall()]
            self.assertEqual([p for p in plan if p.startswith(("SEARCH m ", "SCAN m"))],
                             ["SEARCH m USING INDEX ix_moves_type_time (org_id=? AND movement_type=?)"], q)

    def test_sold_in_the_period_and_what_came_back_whole(self):
        """Sold: off the list. Sold and all of it back, by a return or a cancelled invoice: it did not sell. A return of something else
        does not undo a sale."""
        def move(item, qty, kind, ref_type, ref):
            inventory.post_movement(self.db, self.ctx, item_id=self.items[item], qty_delta=qty, batch_id=self.lots[item], movement_type=kind,
                                    ref_type=ref_type, ref_id=ref)
        with self.db.transaction():
            for item, ref in ((0, "s1"), (1, "s2"), (2, "s3")):
                move(item, -2, "sale", "sale", ref)
            move(1, 2, "sale_return", "sale", "s2")
            move(2, 2, "sale_return", "estock_return", "s3")
        report = deadstock_program.report(self.db, self.ctx, days=90)
        self.assertEqual({r["item_id"]: r["last_sale"] for r in report["rows"]}, {self.items[1]: None})
