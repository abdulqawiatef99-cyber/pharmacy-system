"""Codex audit 4 (10/12/2026) P1 7: a refused LAN sign-in wrote to the till's database.

Once an address has spent its minute, every further sign-in still opened a write transaction on the till's
SQLite file - one synchronous write, plus a delete of old minutes for every new account string - before the
429 went back. A run of guesses therefore competed with the checkout's own writes. A refused attempt now writes
nothing at all: it is counted in a bounded in-memory counter and written in one go, later, by the periodic
flush (and whenever the owner's audit screen is opened). The counter itself is kept - the screen still shows
the tries the ceiling refused, which is the whole reason the counter exists (SD-04b).

Synthetic data only."""
import unittest
from datetime import date

from starlette.testclient import TestClient

from app.core import audit, login_attempts
from app.core.clock import local_today
from tests.test_api import APICase, H

REMOTE = ("192.168.1.50", 50000)


class TestARefusedSignInWritesNothing(APICase):
    def wrong(self, client, i):
        return client.post("/api/auth/login",
                           json={"username": "owner", "password": f"Wrong-Pass-{i:03d}"}, headers=H)

    def spent(self) -> TestClient:
        """An address that has used up its five tries on one account this minute."""
        c = TestClient(self.app, client=REMOTE)
        self.addCleanup(c.close)
        for i in range(5):
            self.assertEqual(self.wrong(c, i).status_code, 401)
        return c

    def test_a_refused_sign_in_writes_nothing_to_the_database(self):
        c = self.spent()
        before = self.db.change_marker()          # differs after any commit by any connection
        self.assertEqual(self.wrong(c, 9).status_code, 429)
        self.assertEqual(self.db.change_marker(), before, "a refused sign-in wrote to the till's database")

    def test_a_run_of_refused_sign_ins_still_writes_nothing(self):
        c = self.spent()
        before = self.db.change_marker()
        for i in range(20):
            self.assertEqual(self.wrong(c, 100 + i).status_code, 429)
        self.assertEqual(self.db.change_marker(), before)

    def test_no_login_attempt_row_is_written_before_the_flush(self):
        c = self.spent()
        written = self.db.one("SELECT coalesce(sum(refused), 0) r FROM login_attempts")["r"]
        for i in range(10):
            self.assertEqual(self.wrong(c, 200 + i).status_code, 429)
        self.assertEqual(self.db.one("SELECT coalesce(sum(refused), 0) r FROM login_attempts")["r"], written)

    def test_the_refused_tries_are_not_lost(self):
        # the counter is the only trace a refused attempt leaves (it writes no audit row), so the flush must
        # carry every one of them, in the minute it happened, under the pharmacy the account belongs to
        c = self.spent()
        for i in range(10):
            self.assertEqual(self.wrong(c, 300 + i).status_code, 429)
        login_attempts.flush(self.db)
        refused = self.db.one("SELECT coalesce(sum(refused), 0) r FROM login_attempts WHERE org_id=?",
                              (self.ctx.org_id,))["r"]
        self.assertEqual(refused, 10, "the refused tries were lost")
        today = local_today().isoformat()      # the day the audit rows are filed under: Cairo's
        rows = [r for r in audit.listing(self.db, self.ctx, today, today)["rows"]
                if r["action"] == "auth.login_failed" and r.get("ip") == REMOTE[0]]
        # the tries of five minutes are one row; a test that crosses the mark between two of them has two
        self.assertIn(len(rows), (1, 2), rows)
        self.assertEqual((sum(r["attempts"] for r in rows), sum(r["refused"] for r in rows)), (5, 10), rows)

    def test_a_flush_twice_does_not_count_twice(self):
        c = self.spent()
        for i in range(5):
            self.assertEqual(self.wrong(c, 400 + i).status_code, 429)
        login_attempts.flush(self.db)
        login_attempts.flush(self.db)
        self.assertEqual(self.db.one("SELECT coalesce(sum(refused), 0) r FROM login_attempts")["r"], 5)

    def test_a_failed_password_is_still_written_at_once(self):
        # the failure itself is the record of a real attempt (and carries the audit row): unchanged
        c = TestClient(self.app, client=REMOTE)
        self.addCleanup(c.close)
        before = self.db.change_marker()
        self.assertEqual(self.wrong(c, 0).status_code, 401)
        self.assertNotEqual(self.db.change_marker(), before, "a wrong password stopped being recorded")
        self.assertEqual(self.db.one("SELECT coalesce(sum(failed), 0) f FROM login_attempts")["f"], 1)


if __name__ == "__main__":
    unittest.main()
