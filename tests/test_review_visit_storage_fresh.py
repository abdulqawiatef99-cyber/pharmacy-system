"""B5 and B13 of a device visit (docs/visit/visit_runner.js) compare the row counts from /api/system/storage
before and after an install, and count the audit rows the visit added. M-062 made that endpoint reuse its
counts for 30 seconds, so the post snapshot read the pre snapshot's numbers: the visit reported "nothing
changed" and "audit rows +0" after the flows had added sales and audit rows, and the B5 rows.sales row was
never produced (KeyError in tests.test_visit_runner). `?fresh=1` is the live read the visit asks for."""
import unittest
from pathlib import Path

from app.core import audit
from tests.test_api import APICase, H

RUNNER = Path(__file__).resolve().parent.parent / "docs" / "visit" / "visit_runner.js"


class TestVisitStorageFresh(APICase):
    def storage(self, query=""):
        r = self.c.get("/api/system/storage" + query, headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["rows"]

    def test_fresh_recounts_what_the_cache_would_hide(self):
        self.http_login()
        before = self.storage()
        for i in range(3):
            with self.db.transaction():
                audit.record(self.db, self.ctx, "test.visit", "test", None, after={"i": i})
        fresh = self.storage("?fresh=1")
        self.assertEqual(fresh["audit_log"] - before["audit_log"], 3)

    def test_the_visit_runner_asks_for_fresh_counts(self):
        src = RUNNER.read_text(encoding="utf-8")
        self.assertIn('call("GET", "/api/system/storage?fresh=1")', src)


if __name__ == "__main__":
    unittest.main()
