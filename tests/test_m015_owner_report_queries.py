"""M-015: owner discounts and returns reports must not issue one statement per row. Synthetic data only."""
import json
import shutil
import tempfile
import time
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from app.catalog import service as cat
from app.core import accounts
from app.reports import owner
from tests.helpers import OWNER_PW, fresh_database

N_SHIFTS, PER_SHIFT = 30, 1000          # 30,000 completed sales over 30 days
DAYS = 30


def seed(db, ctx, item_id):
    c = db.conn
    c.execute("PRAGMA foreign_keys=OFF")
    o, b, u = ctx.org_id, ctx.branch_id, ctx.user_id
    c.execute("BEGIN")
    today = date.today()
    n_line = 0
    sales, lines, allocs, shifts = [], [], [], []
    returns, audit = [], []
    for s in range(N_SHIFTS):
        day = today - timedelta(days=DAYS - 1 - s)
        opened, closed = f"{day}T06:00:00.000Z", f"{day}T14:00:00.000Z"
        sh = f"shift-{s}"
        shifts.append((sh, o, b, "closed", 10000, u, opened, 10000, 10000, 0, u, closed, 10000, 1))
        for k in range(PER_SHIFT):
            sid = f"sale-{s}-{k}"
            disc = 1 if k % 4 == 0 else 0
            sales.append((sid, o, b, s * PER_SHIFT + k + 1, "completed", 1000, 50 * disc, 950 if disc else 1000, 1000, u,
                          f"{day}T09:{k % 60:02d}:00.000Z", f"{day}T09:{k % 60:02d}:00.000Z", sh))
            lid = f"line-{s}-{k}"
            lines.append((lid, sid, o, 1, item_id, 1, 500 if disc else 0, 950 if disc else 1000, 50 * disc))
            allocs.append((f"al-{s}-{k}", lid, 1, 1000, "5.5"))
            if k % 10 == 0:            # a return on 10% of sales
                rid = f"ret-{s}-{k}"
                returns.append((rid, o, sid, 500, "cash", "اختبار", u, f"{day}T10:{k % 60:02d}:00.000Z"))
                audit.append((f"au-r-{s}-{k}", o, u, "sale.return", "sale", sid,
                              json.dumps({"return_id": rid, "refund": 500, "lines": {lid: 1}}), f"{day}T10:00:00.000Z"))
    c.executemany("INSERT INTO cash_shifts (id,org_id,branch_id,status,opening_cash,opened_by,opened_at,expected_cash,"
                  "counted_cash,difference,closed_by,closed_at,float_left,register_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", shifts)
    c.executemany("INSERT INTO sales (id,org_id,branch_id,sale_no,status,subtotal,discount_total,total,paid_cash,created_by,"
                  "created_at,completed_at,shift_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", sales)
    c.executemany("INSERT INTO sale_lines (id,sale_id,org_id,line_no,item_id,qty_base,discount_bp,line_total,discount_amount)"
                  " VALUES (?,?,?,?,?,?,?,?,?)", lines)
    c.executemany("INSERT INTO sale_allocations (id,sale_line_id,qty_base,unit_price,unit_cost) VALUES (?,?,?,?,?)",
                  [(a[0], a[1], a[2], a[3], a[4]) for a in allocs])
    c.executemany("INSERT INTO sale_returns (id,org_id,sale_id,total,refund_method,reason,created_by,created_at)"
                  " VALUES (?,?,?,?,?,?,?,?)", returns)
    c.executemany("INSERT INTO audit_log (id,org_id,user_id,action,entity_type,entity_id,after_json,at) VALUES (?,?,?,?,?,?,?,?)", audit)
    # filler audit history: 2-3 rows per sale, as the review measured
    base = datetime.now(timezone.utc) - timedelta(days=DAYS)
    c.executemany("INSERT INTO audit_log (id,org_id,user_id,action,entity_type,entity_id,at) VALUES (?,?,?,?,?,?,?)",
                  [(f"au-{i}", o, u, "sale.create", "sale", f"sale-{i}", (base + timedelta(seconds=i * 20)).strftime("%Y-%m-%dT%H:%M:%S.000Z"))
                   for i in range(60000)])
    c.execute("COMMIT")
    c.execute("PRAGMA foreign_keys=ON")


class Seeded(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="p4perf-"))
        cls.db = fresh_database(cls.tmp / "t.db")
        accounts.create_organization(cls.db, name="صيدلية الاختبار", owner_username="owner",
                                     owner_full_name="Owner", owner_password=OWNER_PW)
        tok = accounts.login(cls.db, "owner", OWNER_PW)["token"]
        cls.ctx = accounts.resolve_session(cls.db, tok)
        item = cat.create_item(cls.db, cls.ctx, {"name_en": "Perf Item", "pack_size": 1, "public_price": 1000})
        seed(cls.db, cls.ctx, item)
        cls.d1 = (date.today() - timedelta(days=DAYS - 1)).isoformat()
        cls.d2 = date.today().isoformat()

    @classmethod
    def tearDownClass(cls):
        cls.db.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def trace(self, fn):
        stmts = []
        self.db.conn.set_trace_callback(lambda s: stmts.append(s))
        t = time.perf_counter()
        try:
            out = fn()
        finally:
            self.db.conn.set_trace_callback(None)
        return out, stmts, (time.perf_counter() - t) * 1000

    def plan(self, sql, args=()):
        return " | ".join(r[3] for r in self.db.conn.execute("EXPLAIN QUERY PLAN " + sql, args))


class TestM015PerRowQueries(Seeded):
    def test_discounts_report_statement_count_is_bounded(self):
        _, st, ms = self.trace(lambda: owner.discounts_report(self.db, self.ctx, self.d1, self.d2))
        print(f"\ndiscounts_report: {len(st)} statements, {ms:.0f} ms")
        self.assertLess(len(st), 100)

    def test_returns_report_statement_count_is_bounded(self):
        _, st, ms = self.trace(lambda: owner.returns_report(self.db, self.ctx, self.d1, self.d2))
        print(f"\nreturns_report: {len(st)} statements, {ms:.0f} ms")
        self.assertLess(len(st), 100)


    def test_results_dump_for_comparison(self):
        """Prints a digest of both reports (the random user id masked), so the digest before and after the patch can be compared."""
        import hashlib
        a = owner.discounts_report(self.db, self.ctx, self.d1, self.d2)
        b = owner.returns_report(self.db, self.ctx, self.d1, self.d2)
        self.assertTrue(a["rows"] and b["rows"] and b["rows"][0]["items"])
        for name, x in (("discounts", a), ("returns", b)):
            print(f"\nDIGEST {name}", hashlib.sha256(json.dumps(x, sort_keys=True, default=str).replace(self.ctx.user_id, "U").encode()).hexdigest())
