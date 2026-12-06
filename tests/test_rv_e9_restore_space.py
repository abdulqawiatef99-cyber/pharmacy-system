"""Review e9: a restore unpacked every attachment with no size limit and no free-space check, and the first-run
screen wrote up to 4 GB as pending_restore.zip without one. A full disk half way left thousands of files in TEMP
and a failed restore; now both are refused first, in Arabic, before anything is written."""
import os
import shutil
from collections import namedtuple
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from unittest import mock

from starlette.testclient import TestClient

from app import config
from app.core.messages import msg
from app.api.app import create_app
from app.catalog import service as cat
from app.core import backup
from app.db import Database
from app.inventory import service as inv
from app.purchasing.service import Purchasing
from tests.fixtures.make_invoices import excel_invoice
from tests.helpers import DBTestCase

Usage = namedtuple("Usage", "total used free")
H = {"X-Requested-With": "pharm"}


def tiny_disk(path):
    return Usage(10 * 1024 ** 3, 10 * 1024 ** 3 - 5 * 1024 ** 2, 5 * 1024 ** 2)      # 5 MB free


class TestRestoreSpace(DBTestCase):
    def setUp(self):
        super().setUp()
        self.up = self.tmp / "uploads"
        self.p = Purchasing(self.db, replace(config.load(), upload_dir=self.up))
        cat.create_supplier(self.db, self.ctx, name="ابن سينا فارما")
        self.pan = cat.create_item(self.db, self.ctx, {"name_en": "Panadol 500mg 24 tab", "pack_size": 2})
        inv_id = self.p.import_file(self.ctx, excel_invoice(
            [("PANADOL 500 MG 24 TAB", 10, 0, 40, 20, 32, 320, "P1", "05/2030", None)]), "i.xlsx")
        d = self.p.get(self.ctx, inv_id)
        self.p.approve(self.ctx, inv_id, d["invoice"]["version"])
        self.arch = backup.create(self.db, self.up, self.tmp / "bk")
        with self.db.transaction():                     # the live data moves on after the backup
            inv.post_movement(self.db, self.ctx, item_id=self.pan, qty_delta=99, movement_type="opening",
                              unit_cost=Decimal("1"))
        shutil.rmtree(self.up)
        self.db_path = Path(self.db.path)
        self.db.close()

    def assert_live_untouched(self):
        self.db = Database(self.db_path)
        self.assertEqual(inv.stock_for_item(self.db, self.ctx, self.pan)["total_qty"], 119)
        self.assertFalse(self.up.exists())                                  # no attachment unpacked
        self.assertFalse(self.db_path.with_suffix(".restoring").exists())

    def test_a_full_disk_is_refused_before_anything_is_unpacked(self):
        with mock.patch.object(backup.shutil, "disk_usage", side_effect=tiny_disk):
            with self.assertRaises(RuntimeError) as refused:
                backup.restore(self.arch, self.db_path, self.up, self.tmp / "pre")
        self.assertIn("مفيش مساحة كفاية للاسترجاع", str(refused.exception))
        self.assertIn("لم يُسترجع شيء", str(refused.exception))
        self.assert_live_untouched()

    def test_attachments_above_the_limit_are_refused(self):
        with mock.patch.object(backup, "MAX_UPLOADS_BYTES", 100):
            with self.assertRaises(RuntimeError) as refused:
                backup.restore(self.arch, self.db_path, self.up, self.tmp / "pre")
        self.assertIn("ملفات الفواتير في النسخة أكبر من", str(refused.exception))
        self.assertFalse((self.tmp / "pre").exists())                    # refused before the safety copy too
        self.assert_live_untouched()

    def test_with_room_it_still_restores(self):
        backup.restore(self.arch, self.db_path, self.up, self.tmp / "pre")
        self.db = Database(self.db_path)
        self.assertEqual(inv.stock_for_item(self.db, self.ctx, self.pan)["total_qty"], 20)
        self.assertTrue(any(self.up.rglob("*")))

    def test_space_is_counted_per_disk(self):
        with mock.patch.object(backup.shutil, "disk_usage", side_effect=tiny_disk):
            self.assertIsNone(backup.space_shortfall([(self.tmp, 0)], margin=0))
            self.assertIsNone(backup.space_shortfall([(self.tmp, 2 * 1024 ** 2), (self.tmp / "x" / "y", 3 * 1024 ** 2)],
                                                     margin=0))
            self.assertIn("ميجا", backup.space_shortfall([(self.tmp, 3 * 1024 ** 2), (self.tmp / "x", 3 * 1024 ** 2)],
                                                         margin=0))


    def test_attachments_already_there_need_no_room(self):
        """Codex P2 on #562: identical attachments are left alone, so they are not counted as new writes."""
        backup.restore(self.arch, self.db_path, self.up, self.tmp / "pre")     # the files are there now
        self.db = Database(self.db_path)
        self.db.close()
        with mock.patch.object(backup, "space_shortfall", wraps=backup.space_shortfall) as check:
            backup.restore(self.arch, self.db_path, self.up, self.tmp / "pre2")
        needs = dict((str(Path(f)), n) for f, n in check.call_args[0][0])
        self.assertEqual(needs[str(self.up)], 0)
        self.assertGreater(needs[str(Path(__import__("tempfile").gettempdir()))], 0)

    def test_a_damaged_attachment_of_the_same_size_still_needs_room(self):
        """Codex P2 on #578: same size but different content is copied again, so it is counted."""
        backup.restore(self.arch, self.db_path, self.up, self.tmp / "pre")
        self.db = Database(self.db_path)
        self.db.close()
        f = next(x for x in self.up.rglob("*") if x.is_file())
        f.write_bytes(b"x" * f.stat().st_size)
        with mock.patch.object(backup, "space_shortfall", wraps=backup.space_shortfall) as check:
            backup.restore(self.arch, self.db_path, self.up, self.tmp / "pre2")
        needs = dict((str(Path(p)), n) for p, n in check.call_args[0][0])
        self.assertEqual(needs[str(self.up)], f.stat().st_size)

class TestFirstRunUploadSpace(DBTestCase):
    def test_the_backup_file_is_refused_before_it_is_written(self):
        db = Database(self.tmp / "fresh.db")
        db.migrate()
        try:
            app = create_app(db, replace(config.load(), upload_dir=self.tmp / "up", data_dir=self.tmp / "data"))
            c = TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50000))
            with mock.patch.dict(os.environ, {"PHARM_LAUNCHER": "1"}), mock.patch("threading.Timer") as timer, \
                    mock.patch.object(backup.shutil, "disk_usage", side_effect=tiny_disk):
                r = c.post("/api/setup/restore", files={"file": ("b.zip", b"x" * (1024 * 1024))}, headers=H)
            self.assertEqual(r.status_code, 422, r.text)
            self.assertEqual(r.json()["error"]["code"], "no_space")
            self.assertIn(msg("backup.no_space").split(":")[0], r.json()["error"]["message"])
            self.assertFalse((self.tmp / "data" / "pending_restore.zip").exists())
            timer.assert_not_called()
        finally:
            db.close()
