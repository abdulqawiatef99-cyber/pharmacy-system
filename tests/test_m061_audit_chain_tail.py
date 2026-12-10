"""M-061: the hourly backup check reads only the audit rows added since the last clean full walk, and still finds
every kind of tampering: a new row edited, the checkpoint row edited (or the chain rewritten after an old edit),
rows deleted, and an old row edited without rewriting the hashes, the last one at the next daily full walk.
Restores and updates keep walking the whole chain. Synthetic data only."""
from unittest import mock

from app.core import audit, backup
from tests.helpers import DBTestCase


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class AuditChainTail(DBTestCase):
    def setUp(self):
        super().setUp()
        audit._checkpoint.clear()
        self.addCleanup(audit._checkpoint.clear)
        self.clock = Clock()
        self.add(40)
        with self.db.transaction():          # tampering bypasses the program and its append-only triggers
            for t in self.db.all("SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='audit_log'"):
                self.db.execute(f"DROP TRIGGER {t['name']}")

    def add(self, n):
        with self.db.transaction():
            for i in range(n):
                audit.record(self.db, self.ctx, "test.row", "x", str(i), after={"i": i})

    def check(self):
        return audit.verify_chain_recent(self.db, clock=self.clock)

    def rows_read(self):
        """Audit rows the check fetched (SQL trace of the walk's SELECT), and the problems it found."""
        seen = []
        real = audit._blocks

        def counting(cur):
            for r in real(cur):
                seen.append(r["seq"])
                yield r
        with mock.patch.object(audit, "_blocks", counting):
            problems = self.check()
        return seen, problems

    def last_seq(self):
        return audit.head(self.db)["seq"]

    def test_after_a_clean_full_walk_only_new_rows_are_read(self):
        total = self.last_seq()
        seen, problems = self.rows_read()
        self.assertEqual((len(seen), problems), (total, []))            # the first check walks everything
        self.add(3)
        seen, problems = self.rows_read()
        self.assertEqual((seen, problems), ([total + 1, total + 2, total + 3], []))
        seen, problems = self.rows_read()
        self.assertEqual((seen, problems), ([], []))                     # nothing new: nothing read

    def test_a_new_row_edited_is_found(self):
        self.check()
        self.add(3)
        with self.db.transaction():
            self.db.execute("UPDATE audit_log SET after_json='{\"i\": 999}' WHERE seq=?", (self.last_seq() - 1,))
        self.assertEqual([p["problem"] for p in self.check()], ["row_modified"])

    def test_the_checkpoint_row_edited_sends_back_to_a_full_walk(self):
        self.check()
        cp = self.last_seq()
        with self.db.transaction():
            self.db.execute("UPDATE audit_log SET after_json='{\"i\": 999}' WHERE seq=?", (cp,))
        seen, problems = self.rows_read()
        self.assertEqual(len(seen), cp)
        self.assertEqual([p["problem"] for p in problems], ["row_modified"])

    def test_a_chain_rewritten_after_an_old_edit_sends_back_to_a_full_walk(self):
        self.check()
        rows = self.db.all("SELECT * FROM audit_log WHERE seq IS NOT NULL ORDER BY seq")
        with self.db.transaction():                  # edit row 5 and re-hash everything after it, as a forger would
            prev = rows[3]["row_hash"]
            for r in rows[4:]:
                d = dict(r)
                if d["seq"] == 5:
                    d["after_json"] = '{"i": 999}'
                h = audit._row_hash(prev, audit._fields(d))
                self.db.execute("UPDATE audit_log SET after_json=?, prev_hash=?, row_hash=? WHERE seq=?",
                                (d["after_json"], prev, h, d["seq"]))
                prev = h
        seen, problems = self.rows_read()
        self.assertEqual(len(seen), self.last_seq())                    # the checkpoint hash changed: full walk
        # a consistent re-hash verifies clean even on a full walk: only the backup anchor catches it (docs/SECURITY.md)
        self.assertEqual(problems, [])

    def test_an_old_row_edited_without_rehashing_is_found_by_the_daily_full_walk(self):
        self.check()
        with self.db.transaction():
            self.db.execute("UPDATE audit_log SET after_json='{\"i\": 999}' WHERE seq=5")
        self.assertEqual(self.check(), [])                              # the tail is clean, the old row unread
        self.clock.t += audit.FULL_WALK_EVERY
        self.assertEqual([(p["seq"], p["problem"]) for p in self.check()], [(5, "row_modified")])
        self.assertEqual([(p["seq"], p["problem"]) for p in self.check()], [(5, "row_modified")])   # every time

    def test_rows_deleted_after_the_checkpoint_or_up_to_it(self):
        self.check()
        self.add(5)
        last = self.last_seq()
        with self.db.transaction():
            self.db.execute("DELETE FROM audit_log WHERE seq=?", (last - 2,))
        self.assertIn("missing_row", [p["problem"] for p in self.check()])
        audit._checkpoint.clear()
        with self.db.transaction():
            self.db.execute("DELETE FROM audit_log WHERE seq>=?", (last - 2,))
        self.check()                                                     # clean full walk, checkpoint = new head
        cp = self.last_seq()
        with self.db.transaction():
            self.db.execute("DELETE FROM audit_log WHERE seq>=?", (cp - 1,))
        seen, _ = self.rows_read()
        self.assertEqual(len(seen), cp - 2)                             # checkpoint row gone: full walk

    def test_a_row_whose_number_was_made_negative_is_still_found_by_the_full_walk(self):
        # Codex P2 on #780: a lower bound on seq in the full walk skipped rows renumbered below 1
        last = self.last_seq()
        with self.db.transaction():                   # the newest two rows renumbered below 1
            self.db.execute("UPDATE audit_log SET seq=-seq WHERE seq>=?", (last - 1,))
        self.assertTrue(audit.verify_chain(self.db))
        self.assertTrue(self.check())
        with self.db.transaction():                   # every row renumbered below 1
            self.db.execute("UPDATE audit_log SET seq=-seq WHERE seq>0")
        self.assertTrue(audit.verify_chain(self.db))
        self.assertEqual(audit._checkpoint, {})                       # a broken chain leaves no checkpoint

    def test_a_new_process_starts_with_a_full_walk(self):
        # the checkpoint lives in memory only: a restart of the program walks the whole chain again
        self.check()
        self.add(2)
        audit._checkpoint.clear()                                      # what a new process has
        seen, problems = self.rows_read()
        self.assertEqual((len(seen), problems), (self.last_seq(), []))
        self.assertFalse(audit.full_walk_due(clock=self.clock))

    def test_the_newest_rows_deleted_up_to_the_checkpoint_are_left_to_the_anchor(self):
        # deleting the checkpoint row and the rows before the end leaves a shorter chain that verifies clean; the
        # check walks it in full and moves the checkpoint back, and the backup anchor reports the loss (#229)
        self.check()
        cp = self.last_seq()
        with self.db.transaction():
            self.db.execute("DELETE FROM audit_log WHERE seq>=?", (cp - 1,))
        self.assertEqual(self.check(), [])
        self.assertEqual(audit._checkpoint["row"]["seq"], cp - 2)

    def test_another_database_is_read_itself_and_its_break_is_found(self):
        # review on #780 (a): the checkpoint of one database never vouches for another one; the check reads the
        # database it is given, walks it in full, and finds its own break
        from tests.helpers import fresh_database
        self.check()                                                   # checkpoint on self.db
        other = fresh_database(self.tmp / "other.db")
        self.addCleanup(other.close)
        with other.transaction():
            for i in range(self.last_seq() + 5):
                audit.record(other, None, "test.other", "x", str(i), after={"other": i}, org_id="o", user_id="u")
            for t in other.all("SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='audit_log'"):
                other.execute(f"DROP TRIGGER {t['name']}")
            other.execute("UPDATE audit_log SET after_json='{\"other\": 999}' WHERE seq=2")
        read = []
        real = audit._blocks

        def counting(cur):
            for r in real(cur):
                read.append(r["seq"])
                yield r
        with mock.patch.object(audit, "_blocks", counting):
            problems = audit.verify_chain_recent(other, clock=self.clock)
        self.assertEqual(read[:3], [1, 2, 3])                          # walked from its first row
        self.assertEqual([(p["seq"], p["problem"]) for p in problems], [(2, "row_modified")])
        self.assertEqual(audit._checkpoint, {})                        # a broken chain leaves no checkpoint

    def test_two_backups_in_a_row_are_both_good(self):
        # review on #780 (b): the second backup takes the short check right after the first set the checkpoint;
        # it neither fails nor is removed, and both files verify clean
        from app.core import backup
        dest = self.tmp / "bk"
        first = backup.create(self.db, self.tmp / "up", dest, tag="auto")
        self.add(3)
        second = backup.create(self.db, self.tmp / "up", dest, tag="auto")
        self.assertNotEqual(first, second)
        for f in (first, second):
            self.assertTrue(f.exists(), f)
            self.assertEqual(backup.verify_archive(f)["problems"], [], f)

    def test_a_different_database_is_walked_in_full(self):
        self.check()
        with self.db.transaction():
            self.db.execute("UPDATE audit_log SET row_hash='x' || row_hash WHERE seq=?", (self.last_seq(),))
        seen, _ = self.rows_read()
        self.assertEqual(len(seen), self.last_seq())

    def test_only_the_hourly_backup_uses_the_short_check(self):
        with mock.patch.object(audit, "verify_chain_recent", return_value=[]) as short, \
                mock.patch.object(audit, "verify_chain", return_value=[]) as full:
            backup.logical_problems(self.db)
            self.assertEqual((short.call_count, full.call_count), (0, 1))
            backup.logical_problems(self.db, recent_audit=True)
            self.assertEqual((short.call_count, full.call_count), (1, 1))
            backup.logical_details(self.db)
            self.assertEqual((short.call_count, full.call_count), (1, 2))


class QuietDayFullWalk(DBTestCase):
    """Codex P2 on #780: with no change to back up, the day's full walk still runs, and a broken chain makes the
    backup after all, with the break in its warnings."""
    def setUp(self):
        super().setUp()
        audit._checkpoint.clear()
        self.addCleanup(audit._checkpoint.clear)
        from app.core.autobackup import AutoBackup
        self.ab = AutoBackup(self.db, self.tmp / "uploads", self.tmp / "backups", self.tmp / "state")
        with self.db.transaction():
            for i in range(10):
                audit.record(self.db, self.ctx, "test.row", "x", str(i), after={"i": i})

    def test_a_quiet_day_still_walks_the_chain_once_a_day(self):
        self.assertTrue(self.ab.run()["last_ok"])
        self.assertEqual(self.ab.run().get("skipped"), "no_changes")
        with mock.patch.object(audit, "verify_chain_recent", wraps=audit.verify_chain_recent) as walk:
            self.assertEqual(self.ab.run().get("skipped"), "no_changes")
            walk.assert_not_called()                                   # walked clean today: nothing read
            audit._checkpoint["full_at"] -= audit.FULL_WALK_EVERY      # a day later
            self.assertEqual(self.ab.run().get("skipped"), "no_changes")
            self.assertEqual(walk.call_count, 1)                       # the day's walk ran on the quiet path
        self.assertFalse(audit.full_walk_due())

    def test_an_old_row_edited_on_a_quiet_day_is_recorded_by_a_backup(self):
        first = self.ab.run()
        self.assertTrue(first["last_ok"])
        with self.db.transaction():
            for t in self.db.all("SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='audit_log'"):
                self.db.execute(f"DROP TRIGGER {t['name']}")
            self.db.execute("UPDATE audit_log SET after_json='{\"i\": 999}' WHERE seq=3")
        audit._checkpoint["full_at"] -= audit.FULL_WALK_EVERY          # the daily walk is due
        with mock.patch.object(self.ab, "_fingerprint", return_value=self.ab.state().get("fingerprint")), \
                mock.patch.object(self.db, "change_marker", return_value=self.ab.state().get("db_changes")):
            st = self.ab.run()                                         # nothing "changed", yet the chain is broken
        self.assertNotIn("skipped", st)
        from app.core import backup
        info = backup.verify_archive(self.tmp / "backups" / st["last_file"])
        self.assertTrue(any("audit chain broken" in w for w in info.get("warnings", [])), info)
