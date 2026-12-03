"""Review e7: the automatic backup's "no changes" check missed edits that leave no audit row and change none of
the counted tables (a stocktake count, a feedback status, a hand edit from another process). A power cut after
such edits lost them: the next run said "no_changes"."""
import sqlite3
from decimal import Decimal

from app.catalog import service as cat
from app.core import feedback
from app.core.autobackup import AutoBackup
from app.inventory import service as inv
from app.inventory.counting import Counting
from tests.helpers import DBTestCase


class TestUnauditedEditsAreBackedUp(DBTestCase):
    def setUp(self):
        super().setUp()
        self.item = cat.create_item(self.db, self.ctx, {"name_en": "Panadol 500mg 24 tab"})
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=self.item, qty_delta=10, movement_type="opening",
                              unit_cost=Decimal("2"))
        self.ab = AutoBackup(self.db, self.tmp / "uploads", self.tmp / "backups", self.tmp / "state")
        self.assertTrue(self.ab.run()["last_ok"])
        self.assertEqual(self.ab.run().get("skipped"), "no_changes")       # at rest

    def audit_head(self):
        return self.db.one("SELECT coalesce(max(seq),0) s FROM audit_log")["s"]

    def test_a_stocktake_count_is_backed_up(self):
        counting = Counting(self.db)
        sid = counting.create(self.ctx, title="جرد")
        self.assertNotIn("skipped", self.ab.run())                         # the new count session
        head = self.audit_head()
        counting.record(self.ctx, sid, item_id=self.item, qty=7)
        self.assertEqual(self.audit_head(), head)                          # no audit row for a count line
        out = self.ab.run()
        self.assertNotEqual(out.get("skipped"), "no_changes")             # before: skipped, the count lost
        self.assertTrue(out["last_ok"], out)
        self.assertEqual(self.ab.run().get("skipped"), "no_changes")      # and then it rests again

    def test_a_feedback_status_is_backed_up(self):
        fid = feedback.add(self.db, self.ctx, "suggestion", "زودوا خانة الملاحظات")["id"]
        self.assertNotIn("skipped", self.ab.run())
        head = self.audit_head()
        feedback.set_status(self.db, self.ctx, fid, "done", "تم")
        self.assertEqual(self.audit_head(), head)
        self.assertNotEqual(self.ab.run().get("skipped"), "no_changes")

    def test_a_change_from_another_process_is_backed_up(self):
        other = sqlite3.connect(self.db.path, isolation_level=None)
        try:
            other.execute("UPDATE items SET name_en='Panadol Extra' WHERE id=?", (self.item,))
        finally:
            other.close()
        self.assertNotEqual(self.ab.run().get("skipped"), "no_changes")

    def test_the_backups_own_warning_does_not_force_another_backup(self):
        # the run's own notification and audit row are not changes to back up (they were counted before too)
        st = self.ab.state()
        self.ab._clean = self.db.change_marker()
        self.ab._notify_once(st, "x_notified", "warning", "تجربة", "تجربة", hours=24, audit_action="backup.test",
                             audit_after={})
        self.assertEqual(self.ab._clean, self.db.change_marker())
        # someone else wrote first: the marker stays behind, so the next run backs up
        before = self.ab._clean
        cat.create_item(self.db, self.ctx, {"name_en": "Brufen 400mg 30 tab"})
        self.ab._notify_once(st, "y_notified", "warning", "تجربة", "تجربة", hours=24)
        self.assertEqual(self.ab._clean, before)
