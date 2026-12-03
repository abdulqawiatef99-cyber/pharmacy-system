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
