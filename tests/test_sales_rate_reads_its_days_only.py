"""The daily rate of an item reads the days it asks for, not all the item's years (23/12/2026): after three years an open purchase
invoice of 100 lines read 124,000 movements again at every change, 0.28 s on a quick machine, a second and a half on the counter's."""
import random
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal

from app.catalog import service as catalog
from app.core.clock import local_today, pharmacy_tz
from app.db import new_id
from app.inventory import service as inventory
from app.inventory.counting import Counting
from app.procurement.service import Procurement
from tests.test_api import APICase
from tests.test_perf_queries import QueryRecorder


class TestSalesRateReadsItsDaysOnly(APICase):
    def moves(self, items, rows):
        """Each row at noon of its own day by the pharmacy's clock: «91 days ago» of the universal one, summer time then, was the 90th day here from 23:00 to 24:00."""
        noon = lambda days: datetime.combine(local_today() - timedelta(days=days), time(12), tzinfo=pharmacy_tz()).astimezone(timezone.utc)      # noqa: E731
        with self.db.transaction():
            for item, lot, days, qty, kind in rows:
                self.db.execute("INSERT INTO stock_movements (id, org_id, branch_id, item_id, batch_id, qty_delta, movement_type, created_at)"
                                " VALUES (?,?,?,?,?,?,?,?)", (new_id(), self.ctx.org_id, self.ctx.branch_id, items[item], lot, qty, kind,
                                noon(days).strftime("%Y-%m-%dT%H:%M:%S.000Z")))

    def setUp(self):
        super().setUp()
        self.items = [catalog.create_item(self.db, self.ctx, {"name_en": f"Rate Probe {i}", "pack_size": 1, "public_price": 1000}) for i in range(6)]
        with self.db.transaction():
            self.hospital = inventory.get_or_create_batch(self.db, self.ctx, self.items[1], "H", "2030-01-01")
            self.db.execute("UPDATE batches SET owner='hospital' WHERE id=?", (self.hospital,))

    def test_the_same_figures_whatever_the_order_the_rows_were_written_in(self):
        rnd = random.Random(23)
        rows = [(rnd.randrange(5), None, rnd.choice([1, 30, 89, 91, 400, 900]), -rnd.randint(1, 9), "sale") for _ in range(300)]
        rows += [(rnd.randrange(5), None, rnd.choice([2, 200]), rnd.randint(1, 3), "sale_return") for _ in range(30)] + [(1, self.hospital, 3, -50, "sale")]
        rnd.shuffle(rows)                          # an older day written after a newer one, as an import does
        self.moves(self.items, rows)
        want = {i: max(0, -sum(q for n, lot, days, q, _ in rows if n == i and lot is None and days <= 90)) / 90 for i in range(6)}
        p = Procurement(self.db)
        many = p._usage_many(self.ctx, self.items, 90)
        for i, item in enumerate(self.items):
            self.assertAlmostEqual(many[item]["daily"], want[i])
            self.assertEqual(p._usage(self.ctx, item, 90), many[item])

    def test_an_items_older_years_are_not_read(self):
        self.moves(self.items, [(0, None, 500, -1, "sale")] * 40 + [(0, None, 5, -1, "sale")] * 3)
        p = Procurement(self.db)
        with QueryRecorder(self.db) as seen:
            p._usage_many(self.ctx, self.items, 90)
        q = next(q for q in seen.selects() if "FROM stock_movements m" in q)
        plan = [r[3] for r in self.db.conn.execute("EXPLAIN QUERY PLAN " + q).fetchall()]
        self.assertTrue(any(line.startswith("SEARCH m ") and "rowid>?" in line for line in plan), plan)

    def test_the_days_count_finds_the_differences_by_what_wrote_them(self):
        """«جرد يومي صغير» picks what had a difference in the last 90 days: a few hundred rows, found among all the years of the branch."""
        self.moves(self.items, [(0, None, 5, -1, "sale")] * 30)
        with QueryRecorder(self.db) as seen:
            Counting(self.db).daily_pick(self.ctx, 3)
        q = next(q for q in seen.selects() if "ref_type='count_session'" in q)
        plan = [r[3] for r in self.db.conn.execute("EXPLAIN QUERY PLAN " + q).fetchall()]
        self.assertTrue(any("ix_moves_ref" in line and "ref_type=?" in line for line in plan), plan)
