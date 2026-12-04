"""M-062: the program page's storage sizes do not run four counts and two directory walks on every open."""
import tempfile
import unittest
from pathlib import Path

from app.core import retention
from app.db import Database


class StorageSizesCache(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "up").mkdir()
        (self.root / "bk").mkdir()
        self.db = Database(self.root / "t.db")
        self.db.migrate()

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def _counts(self, **kw):
        seen = []
        self.db.conn.set_trace_callback(seen.append)
        out = retention.sizes(self.db, Path(self.db.path), self.root / "up", self.root / "bk", **kw)
        self.db.conn.set_trace_callback(None)
        return out, [q for q in seen if "count(*)" in q]

    def test_second_open_reads_no_table_and_walks_no_folder(self):
        first, q1 = self._counts()
        self.assertEqual(len(q1), 6)
        (self.root / "up" / "x.bin").write_bytes(b"1234")
        second, q2 = self._counts()
        self.assertEqual(q2, [])
        self.assertEqual(second["rows"], first["rows"])
        self.assertEqual(second["uploads"], first["uploads"])      # reused inside the window

    def test_max_age_zero_recomputes(self):
        first, _ = self._counts()
        (self.root / "up" / "y.bin").write_bytes(b"12345678")
        again, q = self._counts(max_age=0)
        self.assertEqual(len(q), 6)
        self.assertEqual(again["uploads"], first["uploads"] + 8)


if __name__ == "__main__":
    unittest.main()
