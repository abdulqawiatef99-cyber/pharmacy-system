"""M-014: opening the day-health screen must not scan the whole database (PRAGMA quick_check / integrity_check)."""
from collections import namedtuple
from unittest import mock

from app.reports import dayhealth
from tests.helpers import DBTestCase

Usage = namedtuple("Usage", "total used free")
GB = 1024 ** 3


class TestM014NoFullScan(DBTestCase):
    def run_traced(self):
        stmts = []
        self.db.conn.set_trace_callback(stmts.append)
        try:
            out = dayhealth.pc_checks(self.db, self.tmp, org_id=self.ctx.org_id,
                                      disk=lambda p: Usage(100 * GB, 0, 50 * GB), system=("Windows", "10", "AMD64"))
        finally:
            self.db.conn.set_trace_callback(None)
        return out, stmts

    def test_pc_checks_run_no_full_database_scan(self):
        _, stmts = self.run_traced()
        bad = [s for s in stmts if "quick_check" in s.lower() or "integrity_check" in s.lower()]
        self.assertFalse(bad, f"full database scan on every open: {bad}")

    def test_sqlite_card_is_still_there_and_ok(self):
        out, _ = self.run_traced()
        card = {c["key"]: c for c in out}["sqlite"]
        self.assertEqual(card["status"], "ok")

    def test_sqlite_card_goes_bad_when_the_database_cannot_be_read(self):
        class Broken:
            def __init__(self, real): self.real = real
            def execute(self, sql, *a):
                if "sqlite_master" in sql:
                    raise RuntimeError("disk image is malformed")
                return self.real.execute(sql, *a)
            def __getattr__(self, n): return getattr(self.real, n)
        real = self.db.conn
        with mock.patch.object(type(self.db), "conn", new_callable=mock.PropertyMock, return_value=Broken(real)):
            out = dayhealth.pc_checks(self.db, self.tmp, org_id=self.ctx.org_id,
                                      disk=lambda p: Usage(100 * GB, 0, 50 * GB), system=("Windows", "10", "AMD64"))
        self.assertEqual({c["key"]: c for c in out}["sqlite"]["status"], "bad")
