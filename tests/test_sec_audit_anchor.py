"""#229: the newest rows of the audit chain can be deleted without breaking it (nothing after them remains to
break). Every backup records the chain head, and the next run compares the live chain against it. These tests
prove the anchor is written, that a deletion or an edit at the end is seen, and that nothing else is flagged.
"""
import json
import os
import zipfile
from pathlib import Path
from dataclasses import replace

from starlette.testclient import TestClient

from app import config
from app.api.app import create_app
from app.core import audit, backup
from app.purchasing.service import Purchasing
from tests.helpers import DBTestCase, OWNER_PW

H = {"X-Requested-With": "pharm"}


class TestAuditAnchor(DBTestCase):
    def _dirs(self):
        up, dest = self.tmp / "up", self.tmp / "backups"
        up.mkdir(exist_ok=True)
        dest.mkdir(exist_ok=True)
        return up, dest

    def _backup(self, **kw):
        up, dest = self._dirs()
        return backup.create(self.db, up, dest, **kw), dest

    def _manifest(self, path):
        with zipfile.ZipFile(path) as z:
            return json.loads(z.read("manifest.json"))

    def _raw(self, sql, params=()):
        """What someone with the database file can do: the append-only triggers are the program's own guard,
        and a person who opens the file drops them first."""
        for trigger in ("audit_log_no_update", "audit_log_no_delete"):
            self.db.conn.execute(f"DROP TRIGGER IF EXISTS {trigger}")
        self.db.conn.execute(sql, params)
        self.db.conn.commit()

    def test_every_backup_records_the_chain_head(self):
        head = audit.head(self.db)
        self.assertIsNotNone(head)
        out, _ = self._backup()
        self.assertEqual(self._manifest(out)["audit_head"], head)

    def test_nothing_is_flagged_when_the_chain_is_untouched(self):
        _, dest = self._backup()
        self.assertIsNone(backup.audit_anchor_mismatch(self.db, dest))
        with self.db.transaction():                 # more rows after a backup are normal
            audit.record(self.db, self.ctx, "test.after_backup", "system", None)
        self.assertIsNone(backup.audit_anchor_mismatch(self.db, dest))

    def test_rows_deleted_from_the_end_are_seen_against_the_last_backup(self):
        _, dest = self._backup()
        last = audit.head(self.db)["seq"]
        self._raw("DELETE FROM audit_log WHERE seq=?", (last,))
        m = backup.audit_anchor_mismatch(self.db, dest)
        self.assertIsNotNone(m)
        self.assertEqual(m["seq"], last)
        self.assertIsNone(m["found"])
        self.assertIn(str(last), backup.audit_anchor_message(m))

    def test_a_rewritten_last_row_is_seen(self):
        """The case verify_chain() cannot see: the newest row is edited and its own row_hash rewritten with it,
        so the chain stays valid from GENESIS (no later row exists to break). The backup holds the old hash."""
        _, dest = self._backup()
        last = audit.head(self.db)["seq"]
        self._raw("UPDATE audit_log SET action='changed', row_hash=? WHERE seq=?", ("0" * 64, last))
        m = backup.audit_anchor_mismatch(self.db, dest)
        self.assertIsNotNone(m)
        self.assertEqual(m["seq"], last)
        self.assertIsNotNone(m["found"])

    def test_an_older_backup_without_an_anchor_is_not_flagged(self):
        _, dest = self._dirs()
        with zipfile.ZipFile(dest / "pharmacy-backup-20260101-010101.zip", "w") as z:
            z.writestr("manifest.json", json.dumps({"format": 2, "counts": {}}))
        self.assertIsNone(backup.audit_anchor_mismatch(self.db, dest))

    def test_the_next_backup_keeps_the_evidence(self):
        _, dest = self._backup()
        last = audit.head(self.db)["seq"]
        self._raw("DELETE FROM audit_log WHERE seq=?", (last,))
        m = backup.audit_anchor_mismatch(self.db, dest)
        up, _ = self._dirs()
        out = backup.create(self.db, up, dest, audit_anchor_missing=m)
        self.assertEqual(self._manifest(out)["audit_anchor_missing"], m)

    def test_a_backup_in_another_folder_does_not_count(self):
        _, dest = self._backup()
        last = audit.head(self.db)["seq"]
        self._raw("DELETE FROM audit_log WHERE seq=?", (last,))
        other = self.tmp / "empty-folder"
        other.mkdir(exist_ok=True)
        self.assertIsNone(backup.audit_anchor_mismatch(self.db, other))


class TestPrintablePagesAreNotCached(DBTestCase):
    def test_printable_pages_say_no_store(self):
        s = replace(config.load(), upload_dir=self.tmp / "up", anthropic_api_key=None, data_dir=self.tmp,
                    backup_dir=self.tmp / "backups")
        c = TestClient(create_app(self.db, s, Purchasing(self.db, s)))
        self.assertEqual(c.post("/api/auth/login", json={"username": "owner", "password": OWNER_PW},
                                headers=H).status_code, 200)
        for path in ("/receipt/x", "/return-receipt/x", "/shift-report/x"):
            self.assertEqual(c.get(path, headers=H).headers.get("cache-control"), "no-store", path)


class TestAutoBackupReportsIt(DBTestCase):
    """The automatic backup is the only thing that runs by itself: it is where the owner must hear about it."""

    def test_a_lost_audit_row_is_reported_to_the_owner(self):
        from app.core import notify
        from app.core.autobackup import AutoBackup

        ab = AutoBackup(self.db, self.tmp / "uploads", self.tmp / "backups", self.tmp / "state")
        self.assertTrue(ab.run()["last_ok"])
        last = audit.head(self.db)["seq"]
        for trigger in ("audit_log_no_update", "audit_log_no_delete"):
            self.db.conn.execute(f"DROP TRIGGER IF EXISTS {trigger}")
        self.db.conn.execute("DELETE FROM audit_log WHERE seq=?", (last,))
        self.db.conn.commit()
        st = ab.run(force=True)
        self.assertTrue(st["last_ok"], st)
        rows = self.db.all("SELECT title, body FROM notifications WHERE kind='backup' ORDER BY created_at")
        self.assertTrue(any("سجل العمليات" in r["title"] for r in rows), rows)
        self.assertTrue(self.db.one("SELECT 1 FROM audit_log WHERE action='audit.anchor_lost'"))

class TestRestoreIsNotAWipe(DBTestCase):
    """Review of the anchor patch: the owner restoring an older backup must never read as a damaged audit trail,
    and two backups written in the same second must be ordered by when they were written."""

    def _dirs(self):
        up, dest = self.tmp / "up", self.tmp / "backups"
        up.mkdir(exist_ok=True)
        dest.mkdir(exist_ok=True)
        return up, dest

    def _backup(self, **kw):
        up, dest = self._dirs()
        return backup.create(self.db, up, dest, **kw), dest

    def _manifest(self, path):
        with zipfile.ZipFile(path) as z:
            return json.loads(z.read("manifest.json"))

    def _raw(self, sql, params=()):
        for trigger in ("audit_log_no_update", "audit_log_no_delete"):
            self.db.conn.execute(f"DROP TRIGGER IF EXISTS {trigger}")
        self.db.conn.execute(sql, params)
        self.db.conn.commit()

    def test_a_restore_of_an_older_backup_raises_no_false_alarm(self):
        first, dest = self._backup()                     # B1: the owner's safety copy
        b1_head = self._manifest(first)["audit_head"]["seq"]
        with self.db.transaction():                      # the day goes on: more rows
            for i in range(3):
                audit.record(self.db, ctx=self.ctx, action=f"test.after_b1.{i}", entity_type="system")
        second, _ = self._backup()                       # B2: a longer chain
        self.assertGreater(self._manifest(second)["audit_head"]["seq"], b1_head)
        # the owner rolls back to B1: the live chain is shorter than the anchor outside it, on purpose
        self._raw("DELETE FROM audit_log WHERE seq>?", (b1_head,))
        backup._restore_done(Path(self.db.path), {})     # what a completed restore does: drop the journal, mark it
        self.assertIsNone(backup.audit_anchor_mismatch(self.db, dest))
        after, _ = self._backup()                        # the next backup re-anchors on the restored head
        self.assertEqual(self._manifest(after)["audit_head"]["seq"], b1_head)
        self.assertIsNone(backup.audit_anchor_mismatch(self.db, dest))
        self.assertEqual(self.db.one("SELECT count(*) c FROM audit_log WHERE action='audit.anchor_lost'")["c"], 0)

    def test_a_deletion_after_a_restore_is_still_seen(self):
        first, dest = self._backup()
        self._raw("DELETE FROM audit_log WHERE seq=?", (audit.head(self.db)["seq"],))
        backup._restore_done(Path(self.db.path), {})
        self.assertIsNone(backup.audit_anchor_mismatch(self.db, dest))   # the restore itself is forgiven
        self._backup()                                                    # re-anchored on the restored head
        self._raw("DELETE FROM audit_log WHERE seq=?", (audit.head(self.db)["seq"],))
        self.assertIsNotNone(backup.audit_anchor_mismatch(self.db, dest))  # a wipe after it is not

    def test_two_backups_in_the_same_second_read_the_newer_one(self):
        _, dest = self._dirs()
        older = dest / "pharmacy-backup-20261205-010000-auto.zip"
        newer = dest / "pharmacy-backup-20261205-010000-1-auto.zip"      # the name sorts FIRST as text
        for path, seq, when in ((older, 2, 1000), (newer, 7, 1001)):
            with zipfile.ZipFile(path, "w") as z:
                z.writestr("manifest.json", json.dumps({"audit_head": {"seq": seq, "hash": "0" * 64}}))
            os.utime(path, (when, when))
        self.assertEqual(backup.newest_manifest(dest)["audit_head"]["seq"], 7)
        os.utime(older, (1002, 1002))                                    # and the real time still wins
        self.assertEqual(backup.newest_manifest(dest)["audit_head"]["seq"], 2)
