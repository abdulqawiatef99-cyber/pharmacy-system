"""The restore screen's two load-bearing pieces, without a browser (walk 06/12, defect 1).

Reading a backup before anything is replaced (`backup.inspect_file`) and the safety copy the restore takes
before it swaps the database (`backup.restore`, unchanged by this patch but now the path the backup screen
uses). Synthetic data only."""
import hashlib
import json
import os
import shutil
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from starlette.testclient import TestClient

from app import config
from app.api.app import create_app
from app.catalog import service as cat
from app.core import accounts, backup
from app.db import Database
from tests.helpers import OWNER_PW, DBTestCase

H = {"X-Requested-With": "pharm"}


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class InspectCase(DBTestCase):
    def setUp(self):
        super().setUp()
        self.up = self.tmp / "uploads"
        self.add_item("Panadol 500mg 24 tab")
        self.add_item("Brufen 400mg 30 tab")
        self.sell_one()
        self.archive = backup.create(self.db, self.up, self.tmp / "bk", tag="manual")

    def add_item(self, name):
        cat.create_item(self.db, self.ctx, {"name_en": name, "pack_size": 2, "public_price": 4000})

    def sell_one(self):
        """One completed sale, written the way the sale service writes it (money in piastres, a branch, a user)."""
        branch = self.db.one("SELECT id FROM branches WHERE org_id=?", (self.ctx.org_id,))["id"]
        with self.db.transaction():
            self.db.execute("INSERT INTO sales (id, org_id, branch_id, sale_no, status, created_by, created_at,"
                            " completed_at) VALUES (?,?,?,?,?,?,?,?)",
                            ("sale-1", self.ctx.org_id, branch, 1, "completed", self.ctx.user_id,
                             "2026-12-05T09:15:00Z", "2026-12-05T09:15:00Z"))


class TestWhatIsInsideTheFile(InspectCase):
    def test_it_answers_the_owner_s_five_questions(self):
        info = backup.inspect_file(self.archive)
        self.assertTrue(info["ok"], info["problems"])
        self.assertEqual(info["bytes"], self.archive.stat().st_size)
        self.assertEqual(info["pharmacy"], "صيدلية الاختبار")
        self.assertEqual(info["items"], 2)
        self.assertEqual(info["created_at"][:4], "2026")          # the backup's own date, from its manifest
        self.assertTrue(info["last_sale_at"].startswith("2026-12-05"))
        self.assertEqual(info["counts"]["items"], 2)

    def test_it_reads_the_file_only_never_the_live_database(self):
        """The live database is closed: reading a backup must not need it, and must not touch it."""
        self.db.close()
        before = sha(Path(self.tmp / "test.db"))
        info = backup.inspect_file(self.archive)
        self.assertTrue(info["ok"])
        self.assertEqual(info["items"], 2)
        self.assertEqual(sha(Path(self.tmp / "test.db")), before)
        self.db = Database(self.tmp / "test.db")                 # for tearDown

    def test_a_file_that_is_not_a_backup_is_refused_with_a_reason(self):
        cut = self.tmp / "cut.zip"
        cut.write_bytes(self.archive.read_bytes()[: self.archive.stat().st_size // 2])
        info = backup.inspect_file(cut)
        self.assertFalse(info["ok"])
        self.assertTrue(info["problems"], "a damaged file came back with no reason")
        self.assertIsNone(info["pharmacy"])
        self.assertEqual(info["bytes"], cut.stat().st_size)

    def test_a_backup_with_no_sale_says_so_instead_of_guessing(self):
        with self.db.transaction():
            self.db.execute("DELETE FROM sales")
        clean = backup.create(self.db, self.up, self.tmp / "bk2", tag="manual")
        info = backup.inspect_file(clean)
        self.assertTrue(info["ok"], info["problems"])
        self.assertIsNone(info["last_sale_at"])                  # nothing to show, and nothing invented
        self.assertEqual(info["items"], 2)


class TestTheSafetyCopyBeforeTheSwap(InspectCase):
    """Nothing is replaced before the current data is saved, and a restore that fails changes nothing."""

    def test_a_good_restore_keeps_the_current_data_first(self):
        self.add_item("Aspirin 300mg 20 tab")                    # the live data now has three items
        self.db.close()
        db_path = Path(self.tmp / "test.db")
        live_before = sha(db_path)
        pre = self.tmp / "pre-restore"
        r = backup.restore(self.archive, db_path, self.up, pre)
        self.assertEqual(r["pre_restore_kind"], "verified_backup")
        self.assertTrue(Path(r["pre_restore_backup"]).is_file())
        # the safety copy is the OLD data, verified: three items, and it is itself a restorable backup
        old = backup.inspect_file(Path(r["pre_restore_backup"]))
        self.assertTrue(old["ok"], old["problems"])
        self.assertEqual(old["items"], 3)
        self.assertNotEqual(sha(db_path), live_before)
        self.db = Database(db_path)
        self.assertEqual(backup.inspect_file(self.archive)["items"], 2)
        self.assertEqual(self.db.one("SELECT count(*) c FROM items")["c"], 2)

    def test_a_safety_copy_that_does_not_verify_refuses_the_restore(self):
        """F2: the copy of the current data is read back before a single file moves. A write that reached the
        disk torn leaves the owner's own bytes in a RAW folder and replaces nothing."""
        before = self.db.one("SELECT count(*) AS n FROM items")["n"]
        real = backup.create

        def create_then_damage(*a, **k):
            out = real(*a, **k)
            data = out.read_bytes()
            out.write_bytes(data[: len(data) // 2])          # the bytes on disk are not what was written
            return out

        pre = self.tmp / "pre"
        with mock.patch.object(backup, "create", create_then_damage):
            with self.assertRaises(RuntimeError) as raised:
                backup.restore(self.archive, Path(self.db.path), self.up, pre)
        self.assertIn("safety copy", str(raised.exception))
        self.assertEqual(self.db.one("SELECT count(*) AS n FROM items")["n"], before, "data changed anyway")
        folder = Path(self.db.path).parent
        self.assertFalse((folder / backup.RESTORE_JOURNAL).exists())
        self.assertFalse((folder / "pharmacy.restoring").exists())
        self.assertTrue(list(pre.glob("RAW-damaged-database-*")), "the owner's own bytes were thrown away")
        self.assertFalse(list(pre.glob("pharmacy-backup-*.zip")), "a damaged backup left looking usable")

    def test_a_refused_restore_leaves_the_database_exactly_as_it_was(self):
        self.db.close()
        db_path = Path(self.tmp / "test.db")
        before = sha(db_path)
        cut = self.tmp / "cut.zip"
        cut.write_bytes(self.archive.read_bytes()[: self.archive.stat().st_size // 2])
        with self.assertRaises(RuntimeError):
            backup.restore(cut, db_path, self.up, self.tmp / "pre-restore")
        self.assertEqual(sha(db_path), before, "a refused restore changed the database")
        self.assertEqual([p for p in (self.tmp / "pre-restore").glob("pharmacy-backup-*.zip")], [])
        self.db = Database(db_path)


class TestTheWordIsTheOnlyWayIn(InspectCase):
    """The two server steps the screen calls: read the file, then the typed word."""

    def setUp(self):
        super().setUp()
        (self.tmp / "data").mkdir(exist_ok=True)
        self.s = replace(config.load(), upload_dir=self.up, data_dir=self.tmp / "data",
                         backup_dir=self.tmp / "bk")
        self.app = create_app(self.db, self.s)
        self.c = TestClient(self.app, base_url="http://127.0.0.1:8000")
        self.c.post("/api/auth/login", json={"username": "owner", "password": OWNER_PW}, headers=H)

    def inspect(self):
        r = self.c.post("/api/backup/inspect", headers=H,
                        files={"file": ("pharmacy-backup.zip", self.archive.read_bytes())})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_the_file_it_showed_is_the_file_it_restores(self):
        info = self.inspect()
        self.assertEqual(info["token"], sha(self.archive))
        self.assertTrue((self.tmp / "data" / backup.RESTORE_CANDIDATE).is_file())
        with mock.patch.dict(os.environ, {"PHARM_LAUNCHER": "1"}), mock.patch("threading.Timer") as timer:
            r = self.c.post("/api/backup/restore", headers=H,
                            json={"token": "0" * 64, "confirm": "استرجاع"})
            self.assertEqual(r.status_code, 409, r.text)                 # not the file that was read
            self.assertFalse((self.tmp / "data" / "pending_restore.zip").exists())
            timer.assert_not_called()

    def test_a_wrong_word_restores_nothing(self):
        info = self.inspect()
        with mock.patch.dict(os.environ, {"PHARM_LAUNCHER": "1"}), mock.patch("threading.Timer") as timer:
            for word in ("", "استرجاع النسخة", "restoree", "delete"):
                r = self.c.post("/api/backup/restore", headers=H, json={"token": info["token"], "confirm": word})
                self.assertEqual(r.status_code, 422, f"{word!r} was accepted: {r.text}")
            self.assertFalse((self.tmp / "data" / "pending_restore.zip").exists())
            timer.assert_not_called()

    def test_the_word_hands_the_file_over_and_the_marker_binds_it_to_its_bytes(self):
        info = self.inspect()
        with mock.patch.dict(os.environ, {"PHARM_LAUNCHER": "1"}), mock.patch("threading.Timer") as timer:
            r = self.c.post("/api/backup/restore", headers=H, json={"token": info["token"], "confirm": "استرجاع"})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertTrue(r.json()["restarting"])
            self.assertEqual(timer.call_count, 1)                        # the program restarts itself
        pending = self.tmp / "data" / "pending_restore.zip"
        self.assertTrue(pending.is_file())
        self.assertEqual(sha(pending), info["token"])
        marker = json.loads((self.tmp / "data" / backup.RESTORE_ACCEPTED).read_text(encoding="utf-8"))
        self.assertEqual(marker["sha256"], info["token"])                # the launcher runs exactly these bytes

    def test_a_broken_file_is_refused_before_the_word(self):
        cut = self.tmp / "cut.zip"
        cut.write_bytes(self.archive.read_bytes()[: self.archive.stat().st_size // 2])
        r = self.c.post("/api/backup/inspect", headers=H, files={"file": ("cut.zip", cut.read_bytes())})
        self.assertEqual(r.status_code, 200, r.text)
        info = r.json()
        self.assertFalse(info["ok"])
        self.assertIsNone(info["token"])
        self.assertTrue(info["problems_ar"], "no Arabic reason for the owner")
        self.assertFalse((self.tmp / "data" / backup.RESTORE_CANDIDATE).exists())


if __name__ == "__main__":
    unittest.main()
