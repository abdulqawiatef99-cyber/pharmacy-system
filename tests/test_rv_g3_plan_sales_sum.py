"""Review g-speed 3: the purchase plan's sales history is summed per item and month in the database.

Same answer as reading every movement (checked in Cairo time across month edges, with returns), and the
program's sales come back as one row per item and month, not one per movement."""
import os
import random
import time
import unittest
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from unittest import mock

from app.catalog import service as cat
from app.db import new_id
from app.procurement import demand
from tests.helpers import DBTestCase

TODAY = date(2026, 11, 22)


def _reference(rows, ms):
    """The old way: every movement read, its local month taken in Python."""
    keep, acc = set(ms), {}
    for item, ref, kind, qty, at in rows:
        mo = demand._local(at)[:7]
        if mo not in keep:
            continue
        c = acc.setdefault(item, {}).setdefault(mo, [0, set()])
        c[0] -= qty
        if kind == "sale":
            c[1].add(ref)
    return {i: {m: {"units": max(c[0], 0), "events": len(c[1])} for m, c in per.items()} for i, per in acc.items()}


class PlanSalesSummed(DBTestCase):
    def setUp(self):
        # Cairo time (UTC+2/+3) where the clock can be set; Windows has no tzset and keeps the PC's own zone,
        # which the same comparison still checks
        self._tz = os.environ.get("TZ")
        if hasattr(time, "tzset"):
            os.environ["TZ"] = "Africa/Cairo"
            time.tzset()
        super().setUp()
        demand._cache.clear()
        self.items = [cat.create_item(self.db, self.ctx, {"name_en": f"Sumcheck {i}", "public_price": 1000})
                      for i in range(4)]
        rnd, self.rows = random.Random(7), []
        start = datetime(2025, 10, 20, tzinfo=timezone.utc)
        for n in range(600):
            # many movements a few hours either side of a local month edge (Cairo is UTC+2 / +3)
            at = start + timedelta(days=rnd.randrange(0, 410), hours=rnd.choice([-3, -2, -1, 0, 1, 2, 21, 22, 23]),
                                   minutes=rnd.randrange(60))
            if rnd.random() < 0.5:
                at = at.replace(day=1, hour=rnd.choice([21, 22, 23, 0, 1]))
            kind = "sale_return" if rnd.random() < 0.15 else "sale"
            ref = f"S{rnd.randrange(150)}"
            qty = rnd.randrange(1, 6) * (1 if kind == "sale_return" else -1)
            self.rows.append((rnd.choice(self.items), ref, kind, qty, at.strftime("%Y-%m-%dT%H:%M:%S.000Z")))
        with self.db.transaction():
            for item, ref, kind, qty, at in self.rows:
                self.db.execute(
                    "INSERT INTO stock_movements (id, org_id, branch_id, item_id, qty_delta, movement_type, ref_type,"
                    " ref_id, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                    (new_id(), self.ctx.org_id, self.ctx.branch_id, item, qty, kind, "sale", ref, at))

    def tearDown(self):
        super().tearDown()
        if not hasattr(time, "tzset"):
            return
        if self._tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self._tz
        time.tzset()

    def test_same_months_as_reading_every_movement(self):
        got = demand.monthly(self.db, self.ctx, months=12, today=TODAY)
        want = _reference(self.rows, got["months"])
        self.assertEqual(got["items"], want)
        self.assertTrue(any(len(per) > 6 for per in want.values()))

    def test_one_row_per_item_and_month_not_per_movement(self):
        real, seen = self.db.all, []

        def spy(sql, args=()):
            out = real(sql, args)
            if "stock_movements" in sql:
                seen.append(len(out))
            return out
        with mock.patch.object(self.db, "all", side_effect=spy):
            demand.monthly(self.db, self.ctx, months=12, today=TODAY)
        self.assertTrue(seen)
        self.assertLessEqual(max(seen), len(self.items) * 12)


if __name__ == "__main__":
    unittest.main()
