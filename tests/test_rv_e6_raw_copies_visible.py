"""Review e-backup 6: the raw safety copies (pre-migrate-UNVERIFIED-*.db, RAW-damaged-database-*) were never
listed anywhere. Now they are listed on the program page with what each one is. The program never deletes
them (a final delete of data files needs the owner's word)."""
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

    def test_listed_with_kind_size_and_note(self):
        rows = raw_copies.listing(self.bdir)
        self.assertEqual({r["name"] for r in rows}, {self.old_db.name, self.new_db.name, self.raw.name})
        raw = next(r for r in rows if r["kind"] == "raw_damaged")
        self.assertEqual((raw["folder"], raw["bytes"]), ("pre-restore", 50))
        self.assertIn("مش بيمسحها", raw["note"])
        self.assertEqual(rows[0]["name"], self.raw.name)                # oldest first
        sizes = retention.sizes(self.db, Path(self.db.path), self.tmp / "uploads", self.bdir)
        self.assertEqual(len(sizes["raw_copies"]), 3)

    def test_listing_and_program_start_delete_nothing(self):
        backup.create(self.db, self.tmp / "uploads", self.bdir, tag="auto")
        raw_copies.listing(self.bdir)
        from app.api.app import create_app
        from starlette.testclient import TestClient
        with TestClient(create_app(self.db)):
            pass
        self.assertTrue(self.old_db.exists() and self.new_db.exists() and (self.raw / "pharmacy.db").exists())
        self.assertFalse(hasattr(raw_copies, "clean"))

    def test_missing_folder_lists_nothing(self):
        self.assertEqual(raw_copies.listing(self.tmp / "missing-folder"), [])


if __name__ == "__main__":
    import unittest
    unittest.main()
