"""The report of what does not sell asks the ledger for the sales of its period and for the items that are left, not for every movement:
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

    def test_the_ledger_is_never_walked_item_after_item(self):
        with QueryRecorder(self.db) as seen:
            deadstock_program.report(self.db, self.ctx, days=90)
        asked = [q for q in seen.selects() if "FROM stock_movements m" in q]
        self.assertEqual(len(asked), 3)
        found = []
        for q in asked:
            plan = [r[3] for r in self.db.conn.execute("EXPLAIN QUERY PLAN " + q).fetchall()]
            found += [p for p in plan if p.startswith(("SEARCH m ", "SCAN m", "SEARCH e ", "SCAN e"))]
        self.assertEqual(found, ["SEARCH m USING INDEX ix_moves_type_time (org_id=? AND movement_type=? AND created_at>?)",
                                 "SEARCH e USING INDEX ix_moves_item_type (org_id=? AND item_id=? AND movement_type=?)",
                                 "SEARCH m USING INDEX ix_moves_item_type (org_id=? AND item_id=? AND movement_type=?)",
                                 "SEARCH m USING INDEX ix_moves_item_type (org_id=? AND item_id=? AND movement_type=?)"])

    def test_a_return_dated_before_the_period_still_undoes_its_sale(self):
        """The computer's clock was put back between the sale and its return: the sale is still not a sale."""
        with self.db.transaction():
            for n, (item, qty, kind, days) in enumerate(((0, -2, "sale", 3), (0, 2, "sale_return", 200), (1, -2, "sale", 3), (1, 1, "sale_return", 200))):
                self.db.execute("INSERT INTO stock_movements (id, org_id, branch_id, item_id, batch_id, qty_delta, movement_type, ref_type, ref_id, created_at)"
                                " VALUES (?,?,?,?,?,?,?,'sale',?,strftime('%Y-%m-%dT%H:%M:%fZ','now',?))",
                                (f"m{n}", self.ctx.org_id, self.ctx.branch_id, self.items[item], self.lots[item], qty, kind, f"s{item}", f"-{days} days"))
        report = deadstock_program.report(self.db, self.ctx, days=90)
        self.assertEqual({r["item_id"]: r["last_sale"] for r in report["rows"]}, {self.items[0]: None, self.items[2]: None})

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
