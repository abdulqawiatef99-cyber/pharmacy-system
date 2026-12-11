"""Codex audit 2026-12-10, U6 (P1): backup retention can delete the last complete copy after an interruption.

Retention protects the newest complete backup by its NAME only: a backup it cannot date (a name an interruption
left unreadable, or one the owner renamed) is not protected at all and is deleted outright, even when it is the
only complete copy in the folder. Synthetic files with backup-shaped names only.
"""
import tempfile
import unittest
from pathlib import Path

from app.core import autobackup

CFG = {"keep_last": 2, "keep_daily": 0, "keep_weekly": 0}


class RetentionKeepsTheCompleteCopies(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="pharm-u6-")
        self.folder = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def touch(self, name):
        p = self.folder / name
        p.write_bytes(b"PK\x05\x06" + b"\0" * 18)          # retention reads names only, never the archive
        return p

    def test_a_backup_whose_name_it_cannot_date_is_never_deleted(self):
        dated = self.touch("pharmacy-backup-20261202-090000-auto.zip")
        odd = self.touch("pharmacy-backup-old-auto.zip")            # in the folder's pattern, no date in the name
        self.touch("pharmacy-backup-20261204-090000-auto-incomplete.zip")
        autobackup.prune(self.folder, CFG)
        self.assertTrue(dated.exists())
        self.assertTrue(odd.exists(), "retention deleted a backup whose name it could not date")

    def test_the_newest_complete_copy_survives_any_number_of_interrupted_ones(self):
        only = self.touch("pharmacy-backup-20261201-090000-auto.zip")
        for day in range(2, 8):
            self.touch(f"pharmacy-backup-2026120{day}-090000-auto-incomplete.zip")
        autobackup.prune(self.folder, {"keep_last": 1, "keep_daily": 0, "keep_weekly": 0})
        self.assertTrue(only.exists(), "the only complete backup was deleted")

    def test_retention_still_deletes_the_old_complete_backups_it_should(self):
        old = self.touch("pharmacy-backup-20261101-090000-auto.zip")
        self.touch("pharmacy-backup-20261201-090000-auto.zip")
        self.touch("pharmacy-backup-20261202-090000-auto.zip")
        autobackup.prune(self.folder, {"keep_last": 1, "keep_daily": 0, "keep_weekly": 0})
        self.assertFalse(old.exists(), "retention stopped deleting old complete backups")


if __name__ == "__main__":
    unittest.main()
