"""Review g4: the stock-health panel read every item (every column) and every dated lot in stock, then cut the
lists to `limit`. The counts need every item on a shelf, so those are still classified; what is no longer read:
items with nothing in stock, columns the panel does not use, and lots past the expiry window. Synthetic data only."""
from datetime import date, timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.inventory import service as inv
from app.procurement.service import Procurement
from tests.helpers import DBTestCase

TODAY = date(2026, 10, 24)


class _Rows:
    """Records each db.all statement with the number of rows it returned."""

    def __init__(self, db):
        self.db, self.seen = db, []

    def __enter__(self):
        all_ = self.db.all

        def rec(sql, *a, **k):
            r = all_(sql, *a, **k)
            self.seen.append((sql, len(r)))
            return r
        self.db.all = rec
        return self

    def __exit__(self, *exc):
        del self.db.all

    def rows(self, needle):
        return [n for sql, n in self.seen if needle in sql]


class TestStockHealthReads(DBTestCase):
    def setUp(self):
        super().setUp()
        self.p = Procurement(self.db, today=TODAY)
        self.empty = [cat.create_item(self.db, self.ctx, {"name_en": f"Empty Shelf {i}", "public_price": 500})
                      for i in range(12)]
        self.stocked = []
        with self.db.transaction():
            for i in range(5):
                it = cat.create_item(self.db, self.ctx, {"name_en": f"On Shelf {i}", "public_price": 900})
                self.stocked.append(it)
                for n, days in (("N", 10 + i), ("M", 100 + i), ("F", 400 + i)):     # near, mid, far
                    b = inv.get_or_create_batch(self.db, self.ctx, it, f"{n}{i}",
                                                (TODAY + timedelta(days=days)).isoformat())
                    inv.post_movement(self.db, self.ctx, item_id=it, qty_delta=3 + i, batch_id=b,
                                      movement_type="opening", unit_cost=Decimal("4"))
            plain = cat.create_item(self.db, self.ctx, {"name_ar": "صنف من غير صلاحية", "public_price": 700})
            inv.post_movement(self.db, self.ctx, item_id=plain, qty_delta=2, movement_type="opening",
                              unit_cost=Decimal("3"))
            self.stocked.append(plain)
        self.p.record_consumption(self.ctx, self.stocked[0], (TODAY - timedelta(days=30)).isoformat(),
                                  (TODAY - timedelta(days=1)).isoformat(), 30)

    def test_reads_only_stocked_items_and_lots_inside_the_window(self):
        with _Rows(self.db) as q:
            h = self.p.stock_health(self.ctx, expiry_days=180, limit=2)
        items = q.rows("FROM items WHERE")
        lots = q.rows("JOIN batches b ON b.id=sb.batch_key")
        self.assertEqual(len(items), 1)
        self.assertEqual(len(lots), 1)
        self.assertLessEqual(items[0], len(self.stocked))          # was every item: 12 empty ones too
        self.assertLessEqual(lots[0], 2 * 5)                       # near and mid lots; the far ones were read too
        self.assertFalse(any("SELECT * FROM items" in sql for sql, _ in q.seen))
        self.assertEqual(h["counts"], {"slow_movers": 5, "overstock": 0, "near_expiry": 10})
        self.assertEqual(len(h["near_expiry"]), 2)

    def test_same_answers_as_reading_everything(self):
        full = self.p.stock_health(self.ctx, expiry_days=10_000)
        for days in (0, 12, 180, 403, 10_000):
            with self.subTest(days=days):
                h = self.p.stock_health(self.ctx, expiry_days=days)
                # a later lot never changes an earlier lot's figures, so the window is the long list cut by date
                self.assertEqual(h["near_expiry"], [e for e in full["near_expiry"] if e["days_left"] <= days])
                self.assertEqual(h["slow_movers"], full["slow_movers"])
                self.assertEqual(h["overstock"], full["overstock"])
                cut = self.p.stock_health(self.ctx, expiry_days=days, limit=3)
                self.assertEqual(cut["counts"], h["counts"])
                for k in ("slow_movers", "overstock", "near_expiry"):
                    self.assertEqual(cut[k], h[k][:3])
        self.assertEqual({x["item_id"] for x in full["slow_movers"]}, set(self.stocked[1:]))
        self.assertIn("صنف من غير صلاحية", {x["label"] for x in full["slow_movers"]})

    def test_a_date_written_without_dashes_is_still_counted(self):
        it = self.stocked[1]
        with self.db.transaction():
            self.db.execute("INSERT INTO batches (id, org_id, item_id, batch_no, expiry_date) VALUES (?,?,?,?,?)",
                            ("odd-date", self.ctx.org_id, it, "ODD", (TODAY + timedelta(days=5)).strftime("%Y%m%d")))
            inv.post_movement(self.db, self.ctx, item_id=it, qty_delta=4, batch_id="odd-date",
                              movement_type="opening", unit_cost=Decimal("4"))
        h = self.p.stock_health(self.ctx, expiry_days=30)
        self.assertIn("ODD", {e["batch_no"] for e in h["near_expiry"]})


if __name__ == "__main__":
    import unittest
    unittest.main()
