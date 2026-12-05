"""Review full-2026-12-04 M-121: RateLimiter dropped the oldest key once it held 4,096 of them, so a flooder
could fill the table with distinct keys and reset the counter of the login or PIN budget it was attacking.
The table now drops only counters whose window is over, and refuses a new key while every slot is live."""
import unittest

from app.api.app import RateLimiter


class TestTheLimiterNeverForgetsALiveCounter(unittest.TestCase):
    def test_a_flood_of_distinct_keys_cannot_reset_the_budget_it_is_aiming_at(self):
        lim = RateLimiter(limit=3, window_s=3600)
        victim = ("approver", "4826")
        self.assertFalse(lim.record(victim))          # the victim's key is the oldest one in the table
        for i in range(4096 - 1):
            lim.record(("flood", i))                  # the table is now full of live counters
        lim.record(("flood", 4096))                   # a new key at capacity: it must not evict the victim
        self.assertEqual(len(lim.hits[victim]), 1)    # the victim's counter survived
        self.assertFalse(lim.record(victim))
        self.assertFalse(lim.record(victim))
        self.assertTrue(lim.record(victim))           # the fourth try in the window is refused

    def test_expired_counters_are_dropped_to_make_room(self):
        lim = RateLimiter(limit=3, window_s=0)
        for i in range(4096):
            lim.record(("old", i))
        self.assertFalse(lim.record(("new", "key")))  # room made by dropping the expired ones, not a live counter
        self.assertIn(("new", "key"), lim.hits)
