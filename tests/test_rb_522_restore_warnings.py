"""Release blocker #522 (independent review 03/12, item 2).

Since #522 the program keeps writing backups while the live database has one stock-balance difference (it
used to fail every six hours), and each such backup is marked "written with a warning". The first-run screen
«استرجع بياناتي» refused every problem, so the newest backup on the PC — the one the owner would carry to a
new machine — was refused there, and the only way back was the command line.

The safest fix is to keep it restorable and ask the owner: the screen lists the warnings and restores the
file only after he confirms, and a damaged file (checksum, unreadable database, missing attachment) is still
refused before anything is written. The confirmation is bound to the file's sha256 so a different file put
in place afterwards cannot ride on it.

Synthetic data only; nothing here touches a real pharmacy's data.
"""
import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import unittest
import zipfile
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from unittest import mock

from starlette.testclient import TestClient

import launcher
from app import config
from app.api.app import create_app
from app.catalog import service as cat
from app.core import backup
from app.db import Database
from app.inventory import service as inv
from tests.helpers import DBTestCase

H = {"X-Requested-With": "pharm"}

FAKE_MANAGE = (
    'import json, os, sys\n'
    'open(os.environ["ARGV_OUT"], "w", encoding="utf-8").write(json.dumps(sys.argv[1:]))\n'
    'sys.exit(0)\n'
)


class TestFirstRunRestoreOfAWarnedBackup(DBTestCase):
    def setUp(self):
        super().setUp()
        self.up = self.tmp / "uploads"
        item = cat.create_item(self.db, self.ctx, {"name_en": "Panadol 500mg 24 tab", "pack_size": 2})
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=20, movement_type="opening",
                              unit_cost=Decimal("1"))
        c = sqlite3.connect(self.db.path)                       # bypass the app: one stock difference
        c.execute("UPDATE stock_balances SET qty = qty + 1")
        c.commit()
        c.close()
        self.warned = backup.create(self.db, self.up, self.tmp / "bk")
        info = backup.verify_archive(self.warned)
        assert info["warnings"], info                            # the fixture must really carry a warning
        assert not backup.blocking(info), info
        self.db.close()
        # a damaged backup: same archive, a manifest whose checksum no longer matches the database inside
        self.damaged = self.tmp / "damaged.zip"
        with zipfile.ZipFile(self.warned) as z, zipfile.ZipFile(self.damaged, "w") as w:
            manifest = json.loads(z.read("manifest.json"))
            manifest["db_sha256"] = "0" * 64
            for name in z.namelist():
                w.writestr(name, json.dumps(manifest) if name == "manifest.json" else z.read(name))
        self.data = self.tmp / "data"
        self.data.mkdir()
        self.fresh = Database(self.tmp / "fresh.db")
        self.fresh.migrate()
        app = create_app(self.fresh, replace(config.load(), upload_dir=self.tmp / "up", data_dir=self.data))
        self.c = TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50000))

    def tearDown(self):
        try:
            self.fresh.close()
        finally:
            super().tearDown()

    def post(self, archive: Path, accept: bool = False):
        body = {"accept_warnings": "1"} if accept else {}
        with mock.patch.dict(os.environ, {"PHARM_LAUNCHER": "1"}), mock.patch("threading.Timer") as timer:
            r = self.c.post("/api/setup/restore", files={"file": ("pharmacy-backup.zip", archive.read_bytes())},
                            data=body, headers=H)
        return r, timer

    def test_a_warned_backup_asks_the_owner_instead_of_being_refused(self):
        """Fails before the fix: the screen answered 422 «غير سليم» and the owner had no way back."""
        r, timer = self.post(self.warned)
        self.assertEqual(r.status_code, 409, r.text)
        body = r.json()["error"]
        self.assertEqual(body["code"], "restore_warnings")
        self.assertTrue(body["details"]["warnings"], body)
        self.assertIn("رصيده في المخزون مش مطابق", body["details"]["warnings"][0])
        self.assertFalse((self.data / "pending_restore.zip").exists())     # nothing kept for the next start
        self.assertFalse((self.data / backup.RESTORE_ACCEPTED).exists())
        timer.assert_not_called()                                          # no restart

    def test_the_owner_confirming_restores_the_same_file(self):
        """Fails before the fix: the confirmation could not reach a restore at all."""
        r, timer = self.post(self.warned, accept=True)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["restarting"])
        timer.assert_called_once()
        pending = self.data / "pending_restore.zip"
        self.assertTrue(pending.exists())
        marker = json.loads((self.data / backup.RESTORE_ACCEPTED).read_text(encoding="utf-8"))
        self.assertEqual(marker["sha256"], hashlib.sha256(self.warned.read_bytes()).hexdigest())
        self.assertTrue(marker["warnings"])

    def test_a_confirmation_marker_that_cannot_be_written_still_restarts(self):
        """A failed marker write used to end in a 500 with the restart timer never started."""
        real = Path.write_text

        def write_text(path, *a, **k):
            if path.name == backup.RESTORE_ACCEPTED:
                raise PermissionError("locked")
            return real(path, *a, **k)
        with mock.patch.object(Path, "write_text", write_text):
            r, timer = self.post(self.warned, accept=True)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["restarting"])
        timer.assert_called_once()
        self.assertTrue((self.data / "pending_restore.zip").exists())

    def test_a_clean_backup_restores_without_any_confirmation(self):
        """Codex P1 on #591: a backup with no warning at all must restore as it did before, no question asked."""
        clean_db = Database(self.tmp / "clean.db")
        clean_db.migrate()
        clean = backup.create(clean_db, self.tmp / "clean-up", self.tmp / "clean-bk")
        clean_db.close()
        self.assertFalse(backup.verify_archive(clean)["problems"])
        r, timer = self.post(clean)
        self.assertEqual(r.status_code, 200, r.text)
        timer.assert_called_once()
        self.assertTrue((self.data / "pending_restore.zip").exists())
        # nothing is asked, but the upload is recorded as the owner's go-ahead for this very file (sha-bound), so the
        # launcher can run it again if an earlier copy of the same bytes was refused and could not be moved away
        marker = json.loads((self.data / backup.RESTORE_ACCEPTED).read_text(encoding="utf-8"))
        self.assertEqual(marker["sha256"], hashlib.sha256((self.data / "pending_restore.zip").read_bytes()).hexdigest())
        self.assertEqual(marker["warnings"], [])

    def test_a_damaged_backup_is_still_refused_even_when_confirmed(self):
        r, timer = self.post(self.damaged, accept=True)
        self.assertEqual(r.status_code, 422, r.text)
        self.assertEqual(r.json()["error"]["code"], "validation_failed")
        self.assertFalse((self.data / "pending_restore.zip").exists())
        self.assertFalse((self.data / backup.RESTORE_ACCEPTED).exists())
        timer.assert_not_called()

    def test_the_confirmed_backup_really_restores_with_its_warning(self):
        """What the screen promises: the same file comes back, difference and all, into an empty folder."""
        target = self.tmp / "new" / "pharmacy.db"
        r = backup.restore(self.warned, target, self.tmp / "new" / "up", self.tmp / "pre", accept_warnings=True)
        self.assertTrue(r["manifest"]["warnings"])
        db = Database(target)
        try:
            self.assertEqual(db.one("SELECT qty FROM stock_balances")["qty"], 21)   # 20 + the difference
        finally:
            db.close()


class TestLauncherPassesTheOwnersConfirmation(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.h, self.program = self.tmp / "home", self.tmp / "program"
        (self.h / "data").mkdir(parents=True)
        self.program.mkdir()
        (self.program / "manage.py").write_text(FAKE_MANAGE, encoding="utf-8")
        self.out = self.tmp / "argv.json"
        self.pending = self.h / "data" / "pending_restore.zip"
        self.marker = self.h / "data" / launcher.RESTORE_ACCEPTED

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_restore(self):
        with mock.patch.dict(os.environ, {"ARGV_OUT": str(self.out)}):
            ok = launcher.run_pending_restore(self.program, self.h, dict(os.environ), 0)
        self.assertTrue(ok)
        return json.loads(self.out.read_text(encoding="utf-8"))

    def test_one_marker_name_for_the_screen_and_the_launcher(self):
        self.assertEqual(launcher.RESTORE_ACCEPTED, backup.RESTORE_ACCEPTED)

    def test_the_owner_confirmation_reaches_the_restore_command(self):
        """Fails before the fix: the launcher never passed --accept-warnings."""
        data = b"a backup the owner confirmed"
        self.pending.write_bytes(data)
        self.marker.write_text(json.dumps({"sha256": hashlib.sha256(data).hexdigest()}), encoding="utf-8")
        argv = self.run_restore()
        self.assertIn("--accept-warnings", argv)
        self.assertFalse(self.marker.exists())                 # one confirmation, one file

    def test_without_a_confirmation_the_restore_is_unchanged(self):
        self.pending.write_bytes(b"no confirmation for this one")
        argv = self.run_restore()
        self.assertNotIn("--accept-warnings", argv)

    def test_a_different_file_cannot_ride_on_an_old_confirmation(self):
        self.marker.write_text(json.dumps({"sha256": hashlib.sha256(b"the file he confirmed").hexdigest()}),
                               encoding="utf-8")
        self.pending.write_bytes(b"another file put in its place")
        argv = self.run_restore()
        self.assertNotIn("--accept-warnings", argv)


class TestTheRestoreCommandReadsTheConfirmation(unittest.TestCase):
    """Codex P1 on #591: installed PCs keep the launcher of their last installer (docs/SMART_UPDATE.md), so
    the owner's confirmation must reach the restore through `manage.py restore`, which the update keeps
    current, even when the old launcher calls it without --accept-warnings."""
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.data = self.tmp / "data"
        self.data.mkdir()
        self.archive = self.data / "pending_restore.zip"
        self.archive.write_bytes(b"a backup the owner confirmed")
        self.marker = self.data / backup.RESTORE_ACCEPTED

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def confirm(self, data: bytes):
        self.marker.write_text(json.dumps({"sha256": hashlib.sha256(data).hexdigest()}), encoding="utf-8")

    def restore_called_with(self):
        import manage
        a = mock.Mock(yes=True, archive=str(self.archive), pre_dir=str(self.tmp / "pre"),
                      allow_missing_attachments=False, accept_warnings=False)
        s = replace(config.load(), data_dir=self.data, db_path=self.tmp / "db" / "pharmacy.db",
                    upload_dir=self.tmp / "up")
        with mock.patch.object(backup, "restore", return_value={"missing_attachments": [], "manifest": {}, "pre_restore_kind": "backup", "pre_restore_backup": "x"}) as r:
            try:
                manage.cmd_restore(a, s)
            except SystemExit:
                pass
        return r.call_args.kwargs["accept_warnings"]

    def test_the_old_launcher_without_the_flag_still_gets_the_confirmation(self):
        self.confirm(self.archive.read_bytes())
        self.assertTrue(self.restore_called_with())
        self.assertFalse(self.marker.exists())                  # one confirmation, one restore

    def test_no_confirmation_no_acceptance(self):
        self.assertFalse(self.restore_called_with())

    def test_a_confirmation_for_another_file_is_not_used(self):
        self.confirm(b"the file he confirmed")
        self.assertFalse(self.restore_called_with())
        self.assertFalse(self.marker.exists())
