"""Review E4: two PCs pointing at the same USB / Drive folder must never delete each other's backups.

Each PC copies into its own subfolder of the off-device folder and prunes only there. Files an older
version put directly in the folder are left alone and can still be found for a restore.
"""
import os
import socket
import time
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from app.core import autobackup, device_settings
from app.core.autobackup import AutoBackup
from tests.helpers import DBTestCase


def auto_name(t: datetime) -> str:
    return f"pharmacy-backup-{t:%Y%m%d-%H%M%S}-auto.zip"


class TestBackupPerDevice(DBTestCase):
    def setUp(self):
        super().setUp()
        self.usb = self.tmp / "usb"
        self.usb.mkdir()
        # the flash drive has its own retention (full review 2026-12-15, P1-3)
        self.cfg = {**autobackup.DEFAULTS, "offsite_keep_last": 2, "offsite_keep_daily": 0, "offsite_keep_weekly": 0,
                    "offsite_dir": str(self.usb)}

    def pc(self, label: str, host: str) -> AutoBackup:
        return AutoBackup(self.db, self.tmp / "uploads", self.tmp / label / "backups", self.tmp / label / "state")

    def copy(self, ab: AutoBackup, t: datetime, host: str) -> Path:
        ab.backup_dir.mkdir(parents=True, exist_ok=True)
        f = ab.backup_dir / auto_name(t)
        f.write_bytes(os.urandom(64))
        with patch.object(socket, "gethostname", return_value=host):
            st: dict = {}
            ab._offsite(f, self.cfg, st)
        self.assertIsNone(st.get("offsite_error"), st)
        return f

    def all_auto(self) -> list[Path]:
        return [p for p in self.usb.rglob("pharmacy-backup-*-auto.zip")]

    def test_two_pcs_on_one_drive_keep_their_own_backups(self):
        a, b = self.pc("a", "PHARMACY-PC"), self.pc("b", "HOME-LAPTOP")
        t0 = datetime(2026, 11, 1, 9, 0)
        for i in range(3):                                         # the quieter PC: 3 backups
            self.copy(b, t0 + timedelta(minutes=i), "HOME-LAPTOP")
        for i in range(6):                                         # the busy PC, later: 6 backups
            self.copy(a, t0 + timedelta(hours=1, minutes=i), "PHARMACY-PC")
        # each PC keeps its own last 2; the busy PC did not wipe the quiet one's copies
        on_usb = sorted(p.name for p in self.all_auto())
        for i in (1, 2):
            self.assertIn(auto_name(t0 + timedelta(minutes=i)), on_usb)
        for i in (4, 5):
            self.assertIn(auto_name(t0 + timedelta(hours=1, minutes=i)), on_usb)
        self.assertEqual(len(on_usb), 4)
        self.assertEqual(len({p.parent for p in self.all_auto()}), 2)      # one subfolder per PC

    def test_same_pc_name_still_gets_its_own_folder(self):
        a, b = self.pc("a", "DESKTOP"), self.pc("b", "DESKTOP")
        with patch.object(socket, "gethostname", return_value="DESKTOP"):
            self.assertNotEqual(a.device_folder(), b.device_folder())
            self.assertEqual(a.device_folder(), a.device_folder())              # stable on one PC

    def test_old_files_in_the_folder_are_kept_and_still_listed(self):
        old = [self.usb / auto_name(datetime(2026, 1, 1, 8, i)) for i in range(5)]
        for f in old:
            f.write_bytes(b"old")
        stale_part = self.usb / "pharmacy-backup-20260101-070000-auto.zip.part"
        stale_part.write_bytes(b"cut")
        past = time.time() - 2 * autobackup.PART_STALE_SECONDS
        os.utime(stale_part, (past, past))
        a = self.pc("a", "PHARMACY-PC")
        for i in range(4):
            last = self.copy(a, datetime(2026, 11, 2, 9, i), "PHARMACY-PC")
        self.assertTrue(all(f.exists() for f in old))               # never deleted by the new copies
        self.assertFalse(stale_part.exists())                       # a crash leftover is still cleaned
        names = {r["name"] for r in device_settings.sources(self.tmp / "data", self.tmp / "none", (self.usb,))}
        self.assertTrue({f.name for f in old} <= names)             # old ones still found
        self.assertIn(last.name, names)                             # and the new subfolder too

    def test_a_renamed_or_moved_data_folder_gets_a_new_subfolder(self):
        a = self.pc("a", "OLD-PC")
        with patch.object(socket, "gethostname", return_value="OLD-PC"):
            first = a.device_folder()
        with patch.object(socket, "gethostname", return_value="NEW-PC"):
            second = a.device_folder()
        self.assertNotEqual(first, second)
        self.assertTrue(second.startswith("NEW-PC-"))

    def test_folder_name_is_safe(self):
        self.assertEqual(autobackup.device_folder_name("صيدلية:PC/1", "ab12cd"), "PC-1-ab12cd")
        self.assertEqual(autobackup.device_folder_name("", "ab12cd"), "PC-ab12cd")


if __name__ == "__main__":
    import unittest
    unittest.main()
