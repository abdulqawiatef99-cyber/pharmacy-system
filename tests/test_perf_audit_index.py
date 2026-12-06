"""M-053 / M-023: the audit log and the idempotency keys are not read whole by the day health's newest-row read,
the voids count and the clean-up of replay records. Fails on a database without migration 0056."""
import re
import tempfile
import unittest
from pathlib import Path

from app.db import Database
from app.reports import dayhealth


def _plan(db, sql, params):
    return [r[3] for r in db.conn.execute("EXPLAIN QUERY PLAN " + sql, params)]


class AuditIndexPlans(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "t.db")
        self.db.migrate()

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def _ins(self, org, at, action="x"):
        self.db.conn.execute("INSERT INTO audit_log(id,org_id,action,at) VALUES (?,?,?,?)", (f"{org}{at}", org, action, at))

    def test_newest_row_reads_the_end_of_the_time_index(self):
        plan = _plan(self.db, "SELECT at a FROM audit_log INDEXED BY ix_audit_at WHERE org_id=? ORDER BY at DESC LIMIT 1", ("o",))
        self.assertTrue(any("ix_audit_at" in p for p in plan), plan)
        self.assertFalse(any("TEMP B-TREE" in p for p in plan), plan)

    def test_newest_row_is_max_at_of_the_pharmacy_even_if_the_clock_went_back(self):
        # a later row with an earlier time (clock set back) must not hide the real maximum
        self._ins("o1", "2026-12-04T12:00:00.000Z")
        self._ins("o1", "2026-12-04T11:00:00.000Z")
        self._ins("o2", "2026-12-05T00:00:00.000Z")
        self.db.conn.commit()
        row = self.db.one("SELECT at a FROM audit_log INDEXED BY ix_audit_at WHERE org_id=? ORDER BY at DESC LIMIT 1", ("o1",))
        self.assertEqual(row["a"], self.db.one("SELECT max(at) a FROM audit_log WHERE org_id=?", ("o1",))["a"])
        self.assertEqual(row["a"], "2026-12-04T12:00:00.000Z")
        self.assertIn("ORDER BY at DESC LIMIT 1", Path(dayhealth.__file__).read_text(encoding="utf-8"))

    def test_period_reads_are_bounded_by_time(self):
        for sql in ("SELECT count(*) n FROM audit_log WHERE org_id=? AND action='sale.void' AND at>=? AND at<?",
                    "SELECT a.at FROM audit_log a WHERE a.org_id=? AND a.action='item.update' AND a.at>=? AND a.at<?"):
            plan = _plan(self.db, sql, ("o", "a", "b"))
            self.assertTrue(any("ix_audit_org_action_at" in p and "at>" in p for p in plan), plan)

    def test_idempotency_prune_does_not_scan(self):
        plan = _plan(self.db, "DELETE FROM idempotency_keys WHERE created_at < datetime('now', ?)", ("-7 days",))
        self.assertFalse(any(re.match(r"SCAN idempotency_keys", p) for p in plan), plan)

    def test_entity_lookups_keep_their_own_index(self):
        plan = _plan(self.db, "SELECT 1 FROM audit_log WHERE org_id=? AND entity_type=? AND entity_id=?", ("o", "x", "y"))
        self.assertTrue(any("ix_audit_org_entity" in p for p in plan), plan)


if __name__ == "__main__":
    unittest.main()
