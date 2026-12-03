"""Review e-backup 6: the raw safety copies (pre-migrate-UNVERIFIED-*.db, RAW-damaged-database-*) were never
listed anywhere and never removed. Now they are listed on the program page; an unverified pre-update copy is
removed only when it is old AND a newer backup passes its check; a RAW-damaged folder (maybe the only copy of
sales a restore replaced) is never removed by the program."""
import json
import os
import time
from pathlib import Path

from app.core import backup, raw_copies, retention
from tests.helpers import DBTestCase


def _age(path, days):
    t = time.time() - days * 86400
    os.utime(path, (t, t))


class TestRawCopies(DBTestCase):
    def setUp(self):
        super().setUp()
        self.bdir = self.tmp / "backups"
        self.bdir.mkdir()
        self.old_db = self.bdir / "pre-migrate-UNVERIFIED-20260101-101010.db"
        self.old_db.write_bytes(b"x" * 100)
        _age(self.old_db, 120)
        self.new_db = self.bdir / "pre-migrate-UNVERIFIED-20261120-101010.db"
        self.new_db.write_bytes(b"y" * 10)
        _age(self.new_db, 10)
        self.raw = self.bdir / "pre-restore" / "RAW-damaged-database-20250101-101010"
        self.raw.mkdir(parents=True)
        (self.raw / "pharmacy.db").write_bytes(b"z" * 50)
        _age(self.raw / "pharmacy.db", 300)
        _age(self.raw, 300)

    def audit_rows(self):
        return self.db.all("SELECT * FROM audit_log WHERE action='backup.raw_cleaned'")

    def test_listed_with_kind_size_and_note(self):
        rows = raw_copies.listing(self.bdir)
        self.assertEqual({r["name"] for r in rows}, {self.old_db.name, self.new_db.name, self.raw.name})
        raw = next(r for r in rows if r["kind"] == "raw_damaged")
        self.assertEqual((raw["folder"], raw["bytes"]), ("pre-restore", 50))
        self.assertIn("مش بيمسحها", raw["note"])
        self.assertEqual(rows[0]["name"], self.raw.name)                # oldest first
        sizes = retention.sizes(self.db, Path(self.db.path), self.tmp / "uploads", self.bdir)
        self.assertEqual(len(sizes["raw_copies"]), 3)

    def test_old_unverified_copy_goes_only_after_a_newer_good_backup(self):
        self.assertEqual(raw_copies.clean(self.db, self.bdir), [])        # no backup at all: nothing removed
        self.assertTrue(self.old_db.exists())
        good = backup.create(self.db, self.tmp / "uploads", self.bdir, tag="auto")
        removed = raw_copies.clean(self.db, self.bdir)
        self.assertEqual(removed, [self.old_db.name])
        self.assertFalse(self.old_db.exists())
        self.assertTrue(self.new_db.exists())                             # younger than 90 days
        self.assertTrue((self.raw / "pharmacy.db").exists())              # never removed
        rows = self.audit_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(json.loads(rows[0]["after_json"])["removed"], [self.old_db.name])
        self.assertTrue(good.exists())

    def test_a_bad_newest_backup_keeps_everything(self):
        good = backup.create(self.db, self.tmp / "uploads", self.bdir, tag="auto")
        bad = self.bdir / "pharmacy-backup-20991231-000000.zip"
        bad.write_bytes(good.read_bytes()[:200])                          # cut off on copy
        _age(bad, -1)                                                     # the newest one
        self.assertEqual(raw_copies.clean(self.db, self.bdir), [])
        self.assertTrue(self.old_db.exists())
        self.assertEqual(self.audit_rows(), [])

    def test_a_backup_older_than_the_copy_does_not_count(self):
        good = backup.create(self.db, self.tmp / "uploads", self.bdir, tag="auto")
        _age(good, 200)                                                   # written before the raw copy
        self.assertEqual(raw_copies.clean(self.db, self.bdir), [])
        self.assertTrue(self.old_db.exists())

    def test_clean_at_start_never_raises(self):
        raw_copies.clean_quietly(self.db, self.tmp / "missing-folder")
        self.assertEqual(raw_copies.listing(self.tmp / "missing-folder"), [])


if __name__ == "__main__":
    import unittest
    unittest.main()
