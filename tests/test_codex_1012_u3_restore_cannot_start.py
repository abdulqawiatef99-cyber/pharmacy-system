"""Codex audit 2026-12-10, U3 (P1): a restore must not replace live data with a database that cannot start.

restore() checked the staged copy for integrity and swapped it in; it never asked whether this program can
open it at all. A backup written by a newer program (or one whose data fails a migration) therefore replaced
the live database, and the pharmacy only found out at the next start, with its old data already moved aside.
Synthetic data only.
"""
from pathlib import Path
from unittest import mock

from app.core import backup
from app.db import Database, MigrationError
from tests.helpers import DBTestCase


class CannotStart(Database):
    """A database this program cannot open: it needs a database update this release does not have."""

    def migrate(self, directory=None):
        raise MigrationError("this data was written by a newer version of the program")


class RestoreCannotStart(DBTestCase):
    def setUp(self):
        super().setUp()
        self.up = self.tmp / "uploads"
        self.db_path = Path(self.db.path)
        self.add_item("Panadol 500mg 24 tab")
        self.bk = backup.create(self.db, self.up, self.tmp / "bk")     # the backup holds one item
        self.add_item("Brufen 400mg 30 tab")                          # the live data holds two
        self.db.close()

    def add_item(self, name):
        from app.catalog import service as cat
        cat.create_item(self.db, self.ctx, {"name_en": name, "pack_size": 2, "public_price": 4000})

    def items(self):
        db = Database(self.db_path)
        try:
            return db.one("SELECT count(*) n FROM items")["n"]
        finally:
            db.close()

    def test_a_restored_database_this_program_cannot_start_is_never_swapped_in(self):
        with mock.patch.object(backup, "Database", CannotStart):
            with self.assertRaises(RuntimeError):
                backup.restore(self.bk, self.db_path, self.up, self.tmp / "pre")
        self.assertEqual(self.items(), 2, "the live database was replaced by one this program cannot start")
        self.assertFalse(self.db_path.with_suffix(".restoring").exists(), "the staged copy was left behind")


if __name__ == "__main__":
    import unittest
    unittest.main()
