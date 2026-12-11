"""The wrong-attempt markers are bounded like the counters, and survive a restart with them. Synthetic data only."""
import json
import tempfile
import unittest
from pathlib import Path

from app.api.app import RateLimiter


class Bounds(unittest.TestCase):
    def test_the_wrong_attempt_markers_are_capped_like_the_counters(self):
        lim = RateLimiter(limit=5, window_s=60)
        for i in range(RateLimiter.MAX_KEYS + 1):
            lim.mark_failed(("10.0.0.%d" % (i % 250), "user%d" % i))
        self.assertLessEqual(len(lim.failed), RateLimiter.MAX_KEYS)

    def test_a_restart_keeps_the_wrong_attempt_markers(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Path(folder) / "budget.json"
            lim = RateLimiter(limit=5, window_s=60, store=store)
            lim.mark_failed("10.0.0.1")
            again = RateLimiter(limit=5, window_s=60, store=store)
            self.assertTrue(again.has_failures("10.0.0.1"))
            self.assertIn("failed", json.loads(store.read_text("utf-8")))

    def test_a_file_from_before_the_markers_still_loads(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Path(folder) / "budget.json"
            lim = RateLimiter(limit=1, window_s=60, store=store)
            store.write_text(json.dumps([[lim._now(), "10.0.0.9"]]), "utf-8")   # the older shape: counters only
            again = RateLimiter(limit=1, window_s=60, store=store)
            self.assertTrue(again.blocked("10.0.0.9"))
            self.assertFalse(again.has_failures("10.0.0.9"))
