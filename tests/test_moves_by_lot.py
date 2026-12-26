"""The cost of a hospital lot is asked by the lot alone, and the ledger is never read whole for it (0092, 26/12/2026). Synthetic data."""
import unittest
from decimal import Decimal

from app.inventory import hospital_store as hs, integrity, service as inv
from tests.test_hospital_store import Base
from tests.test_perf_queries import QueryRecorder


class TestALotByItsOwnIndex(Base):
    def setUp(self):
        super().setUp()
        self.on()
        self.load(units=6, cost="12", ref="first-load")

    def plans(self, rec):
        """[(the steps of its plan)] of each question that names a lot in the ledger."""
        asked = [s for s in dict.fromkeys(rec.selects()) if "FROM stock_movements" in s and "batch_id=" in s and "item_id=" not in s]
        self.assertTrue(asked)
        return [[r[3] for r in self.db.conn.execute("EXPLAIN QUERY PLAN " + s)] for s in asked]

    def assertByTheLot(self, rec):
        self.assertEqual(rec.full_scans(), [])
        for steps in self.plans(rec):
            self.assertTrue(any("USING INDEX ix_moves_lot (org_id=? AND batch_id=?)" in s for s in steps), steps)
            self.assertFalse(any("TEMP B-TREE" in s and "stock_movements" in s for s in steps), steps)

    def test_the_store_is_loaded_sold_from_and_looked_at(self):
        with QueryRecorder(self.db) as rec:
            self.load(units=4, cost="12", ref="second-load")                       # the same lot at the same cost: its cost is asked first
        self.assertByTheLot(rec)
        with QueryRecorder(self.db) as rec:
            self.hospital_sale(2)
        self.assertByTheLot(rec)
        with QueryRecorder(self.db) as rec:
            hs.stock(self.db, self.ctx)
        self.assertByTheLot(rec)

    def test_the_plan_is_the_same_once_the_ledger_has_been_counted(self):
        """ANALYZE gives SQLite figures of its own to choose by; a handful of lots and one pharmacy is where it could choose otherwise."""
        lot = self.db.one("SELECT batch_id FROM stock_movements WHERE ref_id='first-load'")["batch_id"]
        self.db.conn.execute("ANALYZE")
        with QueryRecorder(self.db) as rec:
            self.assertEqual(hs.lot_cost(self.db, self.ctx.org_id, lot), "12.000000")
        self.assertEqual([s for steps in self.plans(rec) for s in steps], ["SEARCH stock_movements USING INDEX ix_moves_lot (org_id=? AND batch_id=?)"])

    def test_a_question_about_the_whole_ledger_keeps_its_plan(self):
        """Walked lot by lot the ledger is read out of its order, and the check of the stock after each backup took a third longer. All of its questions, not the
        balances' alone: the one about a lot of another item took three times as long (the reader of #1057)."""
        with QueryRecorder(self.db) as rec:
            self.assertEqual(inv.verify_balances(self.db, self.ctx.org_id), [])
            self.assertTrue(integrity.check_all(self.db, "test")[self.ctx.org_id]["ok"])
        self.assertTrue(any("JOIN batches" in s for s in rec.selects()))
        asked = [s for s in dict.fromkeys(rec.selects()) if "FROM stock_movements" in s]
        self.assertTrue(asked)
        for s in asked:
            self.assertNotIn("ix_moves_lot", " ".join(r[3] for r in self.db.conn.execute("EXPLAIN QUERY PLAN " + s)), s)

    def test_the_answer_is_the_newest_receipt_of_that_lot(self):
        lot = self.db.one("SELECT batch_id FROM stock_movements WHERE ref_id='first-load'")["batch_id"]
        with self.db.transaction():
            for cost in (Decimal(13), None):                                       # a later receipt, then one with no cost known
                inv.post_movement(self.db, self.ctx, item_id=self.pan, qty_delta=1, movement_type="adjustment", batch_id=lot, unit_cost=cost)
        self.assertEqual(hs.lot_cost(self.db, self.ctx.org_id, lot), "13.000000")


if __name__ == "__main__":
    unittest.main()
