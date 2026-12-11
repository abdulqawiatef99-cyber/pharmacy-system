"""The counter is bounded and counts one row per (pharmacy, address, account, minute) - SD-04b.
The log is the archive; the counter only serves the screen's recent window, so old minutes are dropped when a
new row is created. Synthetic data only."""
from datetime import datetime, timedelta, timezone

from app.core import login_attempts
from tests.helpers import DBTestCase


def minutes_ago(n: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(minutes=n)).strftime("%Y-%m-%dT%H:%M")


class Counter(DBTestCase):
    def test_a_new_row_drops_minutes_older_than_thirty_days(self):
        # a guesser walking through 4999 names 40 days ago, plus one row inside the window that must survive
        old, kept = minutes_ago(40 * 24 * 60), minutes_ago(60)
        with self.db.transaction():
            for i in range(4999):
                self.db.execute("INSERT INTO login_attempts (org_id, ip, account, minute, failed)"
                                " VALUES (?,?,?,?,1)", (self.ctx.org_id, "10.0.0.1", f"u{i:04d}", old))
            self.db.execute("INSERT INTO login_attempts (org_id, ip, account, minute, failed)"
                            " VALUES (?,?,?,?,1)", (self.ctx.org_id, "10.0.0.1", "inside-window", kept))
        self.assertEqual(self.db.one("SELECT count(*) c FROM login_attempts")["c"], 5000)
        login_attempts.bump(self.db, "10.0.0.2", "owner", self.ctx.org_id, "failed")
        self.assertIsNone(self.db.one("SELECT 1 FROM login_attempts WHERE minute = ?", (old,)))
        self.assertEqual(self.db.one("SELECT count(*) c FROM login_attempts")["c"], 2, "inside the window + the new row")

    def test_the_table_is_capped_at_fifty_thousand_rows(self):
        # 50 001 rows inside the retention window: one new row must leave 50 000, and the oldest is the one gone
        newest, oldest = minutes_ago(1), minutes_ago(20 * 24 * 60)
        rows = [(self.ctx.org_id, "10.0.0.1", f"u{i:05d}", oldest if i == 0 else newest, 1)
                for i in range(50001)]
        with self.db.transaction():
            self.db.conn.executemany("INSERT INTO login_attempts (org_id, ip, account, minute, failed)"
                                     " VALUES (?,?,?,?,?)", rows)
        self.assertEqual(self.db.one("SELECT count(*) c FROM login_attempts")["c"], 50001)
        login_attempts.bump(self.db, "10.0.0.2", "owner", self.ctx.org_id, "failed")
        self.assertEqual(self.db.one("SELECT count(*) c FROM login_attempts")["c"], 50000)
        self.assertIsNone(self.db.one("SELECT 1 FROM login_attempts WHERE minute = ?", (oldest,)),
                          "the oldest minute is the one the cap drops")

    def test_the_same_name_twice_without_a_pharmacy_is_one_row(self):
        login_attempts.bump(self.db, "10.0.0.3", "ghost", None, "failed")
        login_attempts.bump(self.db, "10.0.0.3", "ghost", None, "failed")
        rows = [tuple(r) for r in self.db.all("SELECT org_id, failed, refused FROM login_attempts")]
        self.assertEqual(rows, [("", 2, 0)])
