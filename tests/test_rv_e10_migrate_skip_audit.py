"""Review e-backup 10: PHARM_MIGRATE_WITHOUT_BACKUP=1 skips the backup before a database update. A printed
warning is lost with the window: the skip must stay in the audit log (and nothing is recorded otherwise)."""
import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest import mock

import app.db as dbmod
import manage
from app import config
from app.core import accounts, audit, security
from app.db import Database

security.set_cost(2 ** 10)


class TestMigrateWithoutBackupIsAudited(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pharm-e10-"))
        data = self.tmp / "data"
        self.s = replace(config.load(), data_dir=data, db_path=data / "pharmacy.db", upload_dir=data / "uploads",
                         backup_dir=None)
        self.out = io.StringIO()
        db = self.open(create=True)
        accounts.create_organization(db, name="صيدلية تجربة", owner_username="owner", owner_full_name="O",
                                     owner_password="Owner-Pass-2026")
        db.close()
        mig = self.tmp / "mig"                       # a new installer: one more migration
        shutil.copytree(dbmod.MIGRATIONS_DIR, mig)
        (mig / "9999_new.sql").write_text("SELECT 1;\n", encoding="utf-8")
        migrate, pending = Database.migrate, Database.pending_migrations
        for p in (mock.patch.object(Database, "migrate", lambda db, directory=mig: migrate(db, directory)),
                  mock.patch.object(Database, "pending_migrations", lambda db, directory=mig: pending(db, directory))):
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def open(self, **kw):
        with redirect_stdout(self.out), redirect_stderr(self.out):
            return manage._db(self.s, **kw)

    def rows(self, db):
        return db.all("SELECT * FROM audit_log WHERE action='system.migrate_without_backup'")

    def test_skipped_backup_is_in_the_audit_log(self):
        with mock.patch.dict(os.environ, {"PHARM_MIGRATE_WITHOUT_BACKUP": "1"}):
            db = self.open(create=True)
        try:
            self.assertIsNotNone(db.one("SELECT 1 FROM schema_migrations WHERE version='9999_new'"))
            self.assertFalse(self.s.backup_path.exists() and list(self.s.backup_path.glob("*.zip")))
            rows = self.rows(db)
            self.assertEqual(len(rows), 1)
            org = db.one("SELECT id FROM organizations")["id"]
            self.assertEqual(rows[0]["org_id"], org)
            after = json.loads(rows[0]["after_json"])
            self.assertIn("9999_new", after["pending"])
            self.assertIn("9999_new", after["applied"])
            self.assertEqual(audit.verify_chain(db), [])
            self.assertIn("system.migrate_without_backup", audit.ACTION_LABELS)
        finally:
            db.close()
        db = self.open()                             # next start: nothing pending, nothing recorded again
        try:
            self.assertEqual(len(self.rows(db)), 1)
        finally:
            db.close()

    def test_skip_is_recorded_even_when_a_later_migration_fails(self):
        # Codex P1 on #550: the skip must be in the audit log even when the update does not finish. Since the
        # audit of 2026-12-10 (U2) the pending migrations are one transaction, so the batch is rolled back
        # whole: nothing is applied, and the record says so instead of naming a migration that is not there.
        mig = self.tmp / "mig2"
        shutil.copytree(dbmod.MIGRATIONS_DIR, mig)
        (mig / "9998_ok.sql").write_text("UPDATE organizations SET name = 'changed';\n", encoding="utf-8")
        (mig / "9999_bad.sql").write_text("UPDATE no_such_table SET x = 1;\n", encoding="utf-8")
        migrate, pending = dbmod.Database.migrate, dbmod.Database.pending_migrations
        with mock.patch.dict(os.environ, {"PHARM_MIGRATE_WITHOUT_BACKUP": "1"}), \
                mock.patch.object(Database, "migrate", lambda db, directory=mig: migrate(db, directory)), \
                mock.patch.object(Database, "pending_migrations", lambda db, directory=mig: pending(db, directory)):
            with self.assertRaises(BaseException):
                self.open(create=True)
        db = Database(self.s.db_path)
        try:
            self.assertIsNone(db.one("SELECT 1 FROM schema_migrations WHERE version='9998_ok'"),
                              "half of a failed batch stayed applied")
            rows = self.rows(db)
            self.assertEqual(len(rows), 1)
            after = json.loads(rows[0]["after_json"])
            self.assertEqual(after["applied"], [])
            self.assertIn("9998_ok", after["pending"])
            self.assertIn("9999_bad", after["pending"])
            self.assertEqual(audit.verify_chain(db), [])
        finally:
            db.close()
        self.assertFalse(any(self.s.data_dir.glob("migrate_without_backup*.json")))

    def test_skip_kept_aside_when_the_audit_log_cannot_take_it_yet(self):
        # the audit row cannot be written (e.g. the old audit table): the record waits in the data folder and
        # goes into the audit log at the next start
        with mock.patch.dict(os.environ, {"PHARM_MIGRATE_WITHOUT_BACKUP": "1"}), \
                mock.patch("app.core.audit.record", side_effect=RuntimeError("old audit table")):
            self.open(create=True).close()
        self.assertTrue((self.s.data_dir / "migrate_without_backup.json").exists())
        db = self.open()
        try:
            rows = self.rows(db)
            self.assertEqual(len(rows), 1)
            self.assertIn("9999_new", json.loads(rows[0]["after_json"])["applied"])
        finally:
            db.close()
        self.assertFalse((self.s.data_dir / "migrate_without_backup.json").exists())

    def test_smart_update_copy_is_not_recorded_as_without_backup(self):
        # #550: smart update migrates a COPY after the verified backup of the live data; that copy becomes the
        # live database, so a "migrated without a backup" audit row in it would be false
        from app.core import smart_update
        env = smart_update._candidate_env(self.tmp / "iso", None)
        self.assertNotIn("PHARM_MIGRATE_WITHOUT_BACKUP", env)
        clean = {k: v for k, v in os.environ.items() if k != "PHARM_MIGRATE_WITHOUT_BACKUP"}
        clean["PHARM_MIGRATE_COPY"] = env["PHARM_MIGRATE_COPY"]
        with mock.patch.dict(os.environ, clean, clear=True):
            db = self.open(create=True)
        try:
            self.assertIsNotNone(db.one("SELECT 1 FROM schema_migrations WHERE version='9999_new'"))
            self.assertEqual(self.rows(db), [])
            self.assertFalse((self.s.data_dir / "migrate_without_backup.json").exists())
        finally:
            db.close()

    def test_normal_update_records_no_skip(self):
        env = {k: v for k, v in os.environ.items() if k != "PHARM_MIGRATE_WITHOUT_BACKUP"}
        with mock.patch.dict(os.environ, env, clear=True):
            db = self.open(create=True)
        try:
            self.assertEqual(self.rows(db), [])
            self.assertEqual(len(list(self.s.backup_path.glob("*-pre-migrate.zip"))), 1)
        finally:
            db.close()


if __name__ == "__main__":
    unittest.main()
