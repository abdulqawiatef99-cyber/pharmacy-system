"""M-013: the per-shift sales count of the shift closings report must use a shift index (no planner statistics,
ADR-017), and the report must give the same numbers with or without that index. Synthetic data only."""
import json
import shutil
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from app.catalog import service as cat
from app.core import accounts
from app.reports import owner
from app.sales.cash import sale_counted_on_shift
from tests.helpers import OWNER_PW, fresh_database

SHIFTS, PER = 6, 40


class TestM013(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="m013-"))
        cls.db = fresh_database(cls.tmp / "t.db")
        accounts.create_organization(cls.db, name="صيدلية الاختبار", owner_username="owner",
                                     owner_full_name="Owner", owner_password=OWNER_PW)
        tok = accounts.login(cls.db, "owner", OWNER_PW)["token"]
        cls.ctx = accounts.resolve_session(cls.db, tok)
        cat.create_item(cls.db, cls.ctx, {"name_en": "Item", "pack_size": 1, "public_price": 1000})
        c = cls.db.conn
        c.execute("PRAGMA foreign_keys=OFF")
        o, b, u = cls.ctx.org_id, cls.ctx.branch_id, cls.ctx.user_id
        reg = c.execute("SELECT id FROM registers WHERE org_id=? LIMIT 1", (o,)).fetchone()[0]
        today = date.today()
        for s in range(SHIFTS):
            day = today - timedelta(days=SHIFTS - 1 - s)
            closed = f"{day}T14:00:00.000Z"
            c.execute("INSERT INTO cash_shifts (id,org_id,branch_id,status,opening_cash,opened_by,opened_at,expected_cash,"
                      "counted_cash,difference,closed_by,closed_at,float_left,register_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (f"sh{s}", o, b, "closed", 10000, u, f"{day}T06:00:00.000Z", 10000, 10000, 0, u, closed, 10000, reg))
            for k in range(PER):
                st = "voided" if k % 7 == 0 else "completed"      # some voided after the close: still counted
                c.execute("INSERT INTO sales (id,org_id,branch_id,sale_no,status,subtotal,discount_total,total,paid_cash,"
                          "created_by,created_at,completed_at,shift_id,voided_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                          (f"s{s}-{k}", o, b, s * PER + k + 1, st, 1000, 0, 1000, 1000, u, f"{day}T09:00:00.000Z",
                           f"{day}T09:00:00.000Z", f"sh{s}", f"{day}T15:00:00.000Z" if st == "voided" else None))
        c.commit()
        c.execute("PRAGMA foreign_keys=ON")
        cls.d1 = (today - timedelta(days=SHIFTS)).isoformat()
        cls.d2 = today.isoformat()

    @classmethod
    def tearDownClass(cls):
        cls.db.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_per_shift_sales_count_uses_the_shift_index(self):
        sql = ("SELECT (SELECT count(*) FROM sales x WHERE x.shift_id=c.id AND x.org_id=c.org_id AND "
               f"{sale_counted_on_shift('c.closed_at')}) n FROM cash_shifts c WHERE c.org_id=? AND c.status='closed'")
        p = " | ".join(r[3] for r in self.db.conn.execute("EXPLAIN QUERY PLAN " + sql, (self.ctx.org_id,)))
        self.assertIn("ix_sales_shift", p)
        self.assertNotIn("ix_sales_customer", p)

    def test_no_planner_statistics_added(self):
        n = self.db.conn.execute("SELECT count(*) FROM sqlite_master WHERE name LIKE 'sqlite_stat%'").fetchone()[0]
        self.assertEqual(n, 0)

    def test_report_numbers_identical_without_the_index(self):
        with_idx = json.dumps(owner.shift_closings(self.db, self.ctx, self.d1, self.d2), sort_keys=True, default=str)
        self.assertIn('"sales_n"', with_idx)
        self.db.conn.execute("DROP INDEX ix_sales_shift_org")
        try:
            without = json.dumps(owner.shift_closings(self.db, self.ctx, self.d1, self.d2), sort_keys=True, default=str)
        finally:
            self.db.conn.execute("CREATE INDEX ix_sales_shift_org ON sales(shift_id, org_id)")
        self.assertEqual(with_idx, without)


if __name__ == "__main__":
    unittest.main()
