"""Track 10 (2026-12-06) security finding 2: the PIN and password attempt budgets lived in a dictionary in
memory, so closing the program from the icon and opening it again started every budget from zero. The budget
now lives in a small file under the data folder: same limits, same window, same refusal, nothing else changes -
it is not an account lock (owner decision 09/12 16:24: an account is never locked).

Synthetic data only."""
import json
import os
import time
import tempfile
import unittest
from pathlib import Path

from starlette.testclient import TestClient

from app.api.app import RateLimiter, create_app
from app.core import people
from app.purchasing.service import Purchasing
from tests.test_api import APICase, H

PW = "Staff-Pass-2026"
WRONG = {"permission": "items.price", "path": "/api/items/x", "method": "POST", "challenge": "x"}


class TestTheBudgetIsOnDisk(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="pharm-limit-"))
        self.store = self.folder / "pin.json"

    def test_a_restart_keeps_the_attempts_already_spent(self):
        first = RateLimiter(3, 60, store=self.store)
        for _ in range(3):
            self.assertFalse(first.record(("10.0.0.5", "u1")))
        again = RateLimiter(3, 60, store=self.store)          # the program was closed and opened again
        self.assertTrue(again.record(("10.0.0.5", "u1")))     # the fourth try in the window is still refused

    def test_a_different_pin_or_cashier_keeps_its_own_budget(self):
        first = RateLimiter(3, 60, store=self.store)
        for _ in range(3):
            first.record(("10.0.0.5", "u1"))
        again = RateLimiter(3, 60, store=self.store)
        self.assertFalse(again.record(("10.0.0.5", "u2")))

    def test_attempts_older_than_the_window_are_forgotten_across_a_restart(self):
        first = RateLimiter(3, 0, store=self.store)            # a window of zero: every attempt is already old
        for _ in range(3):
            first.record(("10.0.0.5", "u1"))
        self.assertFalse(RateLimiter(3, 0, store=self.store).record(("10.0.0.5", "u1")))

    def test_a_damaged_counter_file_starts_a_fresh_budget_and_is_repaired(self):
        self.store.write_text("{not json", encoding="utf-8")
        lim = RateLimiter(3, 60, store=self.store)
        self.assertFalse(lim.record(("10.0.0.5", "u1")))      # nobody is locked out by a broken file
        # the file is repaired in the shape the program writes now - {"hits": [...], "failed": [...]} - and it
        # holds exactly the one attempt just spent: the damaged rows are gone and the new attempt is not
        repaired = json.loads(self.store.read_text(encoding="utf-8"))
        self.assertEqual(sorted(repaired), ["failed", "hits"], repaired)
        self.assertEqual(len(repaired["hits"]), 1, repaired)
        self.assertEqual(repaired["hits"][0][1], ["10.0.0.5", "u1"], repaired)
        self.assertEqual(repaired["failed"], [], repaired)
        # and a restart reads back that same one attempt, so two of the three are left
        self.assertEqual(sum(len(v) for v in RateLimiter(3, 60, store=self.store).hits.values()), 1)

    def test_a_counter_file_from_before_the_wrong_attempts_is_still_read(self):
        # the file used to be a plain list of [ts, key] rows; it is an object with "hits" and "failed" now. An
        # update must not hand every account a fresh budget because the file on disk is in the older shape.
        now = time.time()
        self.store.write_text(json.dumps([[now, ["10.0.0.5", "u1"]] for _ in range(3)]), encoding="utf-8")
        lim = RateLimiter(3, 60, store=self.store)
        self.assertEqual(sum(len(v) for v in lim.hits.values()), 3)   # the three old rows were read
        self.assertTrue(lim.record(("10.0.0.5", "u1")))             # the fourth try in the window is refused
        # the next write repairs the file into the current shape and keeps what it loaded
        self.assertFalse(lim.record(("10.0.0.6", "u2")))
        repaired = json.loads(self.store.read_text(encoding="utf-8"))
        self.assertEqual(sorted(repaired), ["failed", "hits"], repaired)
        self.assertEqual(len(repaired["hits"]), 4, repaired)

    def test_without_a_store_nothing_is_written(self):
        lim = RateLimiter(3, 60)
        lim.record("someone")
        self.assertEqual(list(self.folder.glob("*.json")), [])

    def test_the_capacity_rule_is_unchanged(self):
        lim = RateLimiter(3, 3600, store=self.store)
        victim = ("approver", "4826")
        lim.record(victim)
        for i in range(RateLimiter.MAX_KEYS - 1):
            lim.record(("flood", i))
        lim.record(("flood", RateLimiter.MAX_KEYS))           # a new key at capacity must not evict a live one
        self.assertEqual(len(lim.hits[victim]), 1)


class TestTheAppBuildsItsBudgetsOnDisk(APICase):
    def setUp(self):
        super().setUp()
        self.http_login()
        uid = people.add_user(self.db, self.ctx, username="mgr", full_name="Manager", password=PW,
                              role_code="manager", pin="4826")
        self.mgr = uid["id"] if isinstance(uid, dict) else uid
        people.add_user(self.db, self.ctx, username="cash1", full_name="cash1", password=PW, role_code="assistant")

    def _cash(self, app=None):
        c = TestClient(app or self.app)
        self.http_login(username="cash1", password=PW, client=c)
        return c

    def _pin(self, client, pin):
        return client.post("/api/approvals/check", json=WRONG,
                           headers={**H, "X-Approver": self.mgr, "X-Approver-Pin": pin})

    def _restarted(self):
        return create_app(self.db, self.s, Purchasing(self.db, self.s))

    def test_a_damaged_counter_file_does_not_stop_the_program_from_starting(self):
        folder = self.s.data_dir / "security"
        folder.mkdir(parents=True, exist_ok=True)
        for shape in ('{"a": 1}', "[1,2,3]", "null", '[["abc","k"]]', '[[1700000000,{"a":1}]]', "{not json", "[]"):
            with self.subTest(shape=shape):
                (folder / "approver.json").write_text(shape, encoding="utf-8")
                app = create_app(self.db, self.s, Purchasing(self.db, self.s))    # the till opens
                self.http_login(client=TestClient(app))                           # and the owner signs in

    def test_the_approver_pin_budget_survives_a_restart(self):
        cash = self._cash()
        for _ in range(20):
            self._pin(cash, "0000")
        r = self._pin(self._cash(self._restarted()), "4826")   # the right PIN, after a restart
        self.assertEqual(r.status_code, 429, r.text)
        self.assertEqual(r.json()["error"]["code"], "rate_limited")

    def test_the_pair_budget_is_kept_where_a_restart_reads_it(self):
        # SD-04a: a wrong password from the network counts against (address, account), and that budget is
        # written to disk, so closing the program does not hand a guesser a fresh one. The account itself is
        # never locked, and this PC keeps a ceiling of its own instead of the pair budget (owner decision
        # 09/12 16:24, tightened to 5 by the owner's own decision 09/12 20:39): over the network it is 5 on the
        # pair and 50 on the address.
        remote = ("192.168.1.50", 50000)
        c = TestClient(self.app, client=remote)
        self.addCleanup(c.close)
        for _ in range(5):
            c.post("/api/auth/login", json={"username": "cash1", "password": "wrong-pass"}, headers=H)
        store = self.s.data_dir / "security" / "password_pair.json"
        self.assertTrue(store.exists(), "the failed attempts must be written down, not only held in memory")
        self.assertEqual(sum(len(v) for v in RateLimiter(5, 60, store=store).hits.values()), 5)
        after = TestClient(self._restarted(), client=remote)      # the till closed and opened again
        self.addCleanup(after.close)
        r = after.post("/api/auth/login", json={"username": "cash1", "password": "wrong-pass"}, headers=H)
        self.assertEqual(r.status_code, 429, r.text)              # the budget came back with the program
        self.assertEqual(r.json()["error"]["code"], "rate_limited")


class TestADamagedFileNeverStopsTheTill(unittest.TestCase):
    """The counter file is data on a shop PC: a half-written file, a file someone edited, or a clock that moved
    must never stop the program from starting. Only the review of this patch caught that _load's row loop sat
    outside its try, so every shape below crashed create_app - worse than the reset the patch exists to fix."""

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="pharm-limit-"))
        self.store = self.folder / "pin.json"

    def _load(self, text):
        self.store.write_text(text, encoding="utf-8")
        return RateLimiter(3, 60, store=self.store)

    def test_every_damaged_shape_starts_with_a_fresh_budget(self):
        for shape in ('{"a": 1}', "[1,2,3]", "null", '[["abc","k"]]', '[[1700000000,{"a":1}]]', "{not json", "[]"):
            with self.subTest(shape=shape):
                lim = self._load(shape)                       # must not raise: the till opens
                self.assertFalse(lim.record(("10.0.0.5", "u1")))   # and the first try is not refused

    def test_a_good_row_beside_a_damaged_one_is_still_counted(self):
        lim = self._load('[["abc","k"], [%f, ["10.0.0.5","u1"]]]' % time.time())
        self.assertEqual(sum(len(v) for v in lim.hits.values()), 1)

    def test_a_row_dated_in_the_future_does_not_hold_the_budget(self):
        # a clock set back, or a row written ahead: the attempt is counted now, not when the clock catches up
        ahead = time.time() + 3600
        lim = self._load(json.dumps([[ahead, ["10.0.0.5", "u1"]]] * 3))
        self.assertTrue(lim.record(("10.0.0.5", "u1")))     # the budget is spent, not extended for an hour

    def test_the_counter_file_is_private(self):
        lim = RateLimiter(3, 60, store=self.store)
        lim.record(("10.0.0.5", "u1"))                      # the rows carry a username and an address
        if os.name != "nt":
            self.assertEqual(self.store.stat().st_mode & 0o777, 0o600)
            return
        # Windows has no 0600: the file is private through the profile's access list (the data folder lives in
        # the user's own AppData). Read that list and make sure no one beyond the system, the administrators
        # and the user can read it: no Everyone, no Users, no Authenticated Users.
        import subprocess
        r = subprocess.run(["icacls", str(self.store)], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        acl = r.stdout
        for broad in ("Everyone", "BUILTIN\\Users", "Authenticated Users"):
            self.assertNotIn(broad, acl, f"the counter file is readable by {broad}: {acl}")

    def test_the_capacity_rule_applies_to_what_is_loaded(self):
        rows = [[time.time(), ["k", i]] for i in range(RateLimiter.MAX_KEYS + 5)]
        lim = self._load(json.dumps(rows))
        self.assertLessEqual(len(lim.hits), RateLimiter.MAX_KEYS)
