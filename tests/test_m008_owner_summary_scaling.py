"""M-008: the owner shift summary must not be quadratic in the catalog size (synthetic data only)."""
import time
import uuid

from app.core import accounts
from app.reports import owner_summary
from app.sales.cash import CashDrawer
from tests.helpers import DBTestCase


class TestOwnerSummaryScaling(DBTestCase):
    def _fill(self, start, end, now):
        org, br = self.ctx.org_id, self.ctx.branch_id
        with self.db.transaction():
            for n in range(start, end):
                iid = uuid.uuid4().hex
                self.db.execute("INSERT INTO items (id, org_id, name_en, name_norm, dedupe_key, pack_size, status, public_price)"
                                " VALUES (?,?,?,?,?,?,?,?)", (iid, org, f"Item{n:05d}", f"item{n:05d}", f"item{n:05d}", 1, "active", 1000))
                if n % 3 == 0:      # a third sold in the last 30 days and now out of stock
                    self.db.execute("INSERT INTO stock_movements (id, org_id, branch_id, item_id, qty_delta, movement_type, created_at)"
                                    " VALUES (?,?,?,?,?,?,?)", (uuid.uuid4().hex, org, br, iid, -1, "sale", now))

    def test_summary_scales_and_lists_first_15_sold_out_items(self):
        CashDrawer(self.db).open(self.ctx, 0)
        CashDrawer(self.db).close(self.ctx, 0, note="تقفيل تجربة", float_ack=True)
        sid = self.db.one("SELECT id FROM cash_shifts WHERE org_id=? ORDER BY rowid DESC", (self.ctx.org_id,))["id"]
        now = accounts.iso(accounts.utcnow())
        times, done = {}, 0
        for N in (5000, 20000):
            self._fill(done, N, now)
            done = N
            t = time.perf_counter()
            text = owner_summary.shift_summary(self.db, self.ctx, sid)
            times[N] = time.perf_counter() - t
        print("\n[M-008] shift_summary ms:", {k: round(v * 1000) for k, v in times.items()})
        # the 15 alphabetically first items that sold and are out of stock: Item00000, 00003, ... 00042
        blob = str(text)
        for n in range(0, 45, 3):
            self.assertIn(f"Item{n:05d}", blob)
        self.assertNotIn("Item00045", blob)
        self.assertLess(times[20000], 1.0, f"{times[20000] * 1000:.0f} ms at 20,000 items")
        self.assertLess(times[20000] / times[5000], 8.0, f"grows faster than linearly: {times}")
