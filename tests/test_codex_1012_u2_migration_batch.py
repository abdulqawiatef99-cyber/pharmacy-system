"""Codex audit 2026-12-10, U2 (P1): a failing migration must not leave the earlier ones of its batch applied.

migrate() opened and committed one transaction per migration file, so a program that failed on the third of
five migrations started again on a database that had the first two applied and the rest not: a schema no
release ever shipped. Temporary databases and synthetic migrations only.
"""
import sqlite3
import tempfile
import unittest
from pathlib import Path

from app.db import Database, MigrationError


class MigrationBatch(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="pharm-u2-")
        self.dir = Path(self._tmp.name)
        self.mig = self.dir / "migrations"
        self.mig.mkdir()
        (self.mig / "0001_first.sql").write_text("CREATE TABLE first_table (id TEXT PRIMARY KEY);\n", "utf-8")
        (self.mig / "0002_second.sql").write_text(
            "CREATE TABLE second_table (id TEXT PRIMARY KEY);\n"
            "INSERT INTO second_table (id) VALUES ('one');\n", "utf-8")
        (self.mig / "0003_broken.sql").write_text(
            "CREATE TABLE third_table (id TEXT PRIMARY KEY);\n"
            "INSERT INTO a_table_that_does_not_exist (id) VALUES ('boom');\n", "utf-8")
        self.db = Database(self.dir / "pharmacy.db")

    def tearDown(self):
        self.db.close()
        self._tmp.cleanup()

    def tables(self):
        return {r["name"] for r in self.db.all("SELECT name FROM sqlite_master WHERE type='table'")}

    def test_a_broken_migration_undoes_the_rest_of_its_batch(self):
        with self.assertRaises((MigrationError, sqlite3.OperationalError)):
            self.db.migrate(self.mig)
        self.assertEqual(self.db.pending_migrations(self.mig),
                         ["0001_first", "0002_second", "0003_broken"],
                         "part of the batch stayed applied after the batch failed")
        self.assertNotIn("first_table", self.tables(), "a migration of the failed batch stayed in the schema")
        self.assertNotIn("second_table", self.tables(), "a migration of the failed batch stayed in the schema")
        self.assertNotIn("third_table", self.tables(), "a migration of the failed batch stayed in the schema")

    def test_a_batch_that_succeeds_is_applied_whole(self):
        (self.mig / "0003_broken.sql").unlink()
        self.assertEqual(self.db.migrate(self.mig), ["0001_first", "0002_second"])
        self.assertTrue({"first_table", "second_table"} <= self.tables())
        self.assertEqual(self.db.one("SELECT count(*) n FROM second_table")["n"], 1)


if __name__ == "__main__":
    unittest.main()
