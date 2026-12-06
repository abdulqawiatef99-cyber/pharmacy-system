"""P1 (Codex, launcher.py ~286): a restore that was handled but whose file could not be moved stays under the name
pending_restore.zip; the program opens; at the next start the file runs again and can overwrite new work.
These tests are the reproduction, with a real child process standing in for `manage.py restore`: it records every
run and, on any run after the first, overwrites data/work.txt (the new work). Synthetic data only."""
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import launcher
from tests.test_m020_launcher_tells_when_it_cannot_start import TestLauncherTellsWhenItCannotStart as _Harness

# first run: refuse. any later run: "succeed" and overwrite the new work, which is what a repeated run would do.
FAKE = r'''
import sys, pathlib
home = pathlib.Path.cwd()
ran = home / "ran.log"
n = len(ran.read_text().splitlines()) if ran.exists() else 0
ran.open("a").write("run\n")
if n == 0:
    print("RESTORE REFUSED: backup failed verification")
    sys.exit(1)
(home / "data" / "work.txt").write_text("OVERWRITTEN BY THE OLD BACKUP")
print("restored and verified")
sys.exit(0)
'''
_replace = Path.replace


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.h, self.program = self.tmp / "home", self.tmp / "program"
        (self.h / "data").mkdir(parents=True)
        self.program.mkdir()
        (self.program / "manage.py").write_text(FAKE, encoding="utf-8")
        self.pending = self.h / "data" / "pending_restore.zip"
        self.told = []
        p = patch.object(launcher, "notify", lambda h, t: self.told.append(t))
        p.start()
        self.addCleanup(p.stop)

    def put(self, data=b"old backup"):
        self.pending.write_bytes(data)

    def start(self):
        return launcher.run_pending_restore(self.program, self.h, dict(os.environ), 0)

    def runs(self):
        f = self.h / "ran.log"
        return len(f.read_text().splitlines()) if f.exists() else 0

    def work(self, text=None):
        f = self.h / "data" / "work.txt"
        if text is not None:
            f.write_text(text, encoding="utf-8")
        return f.read_text(encoding="utf-8") if f.exists() else None

    @staticmethod
    def no_move(path, target):          # a read-only/locked folder: nothing can be renamed
        raise PermissionError("locked")


class TestRepro(Base):
    def test_rejected_file_that_cannot_be_moved_does_not_run_again_and_new_work_survives(self):
        self.put()
        with patch.object(Path, "replace", self.no_move):
            self.start()                                   # start 1: refused, file cannot be moved, program opens
        self.assertTrue(self.pending.exists())
        self.assertEqual(self.runs(), 1)
        self.work("new sales entered after the first start")
        self.start()                                       # start 2 (restart)
        self.assertEqual(self.runs(), 1, "the old file ran a second time")
        self.assertEqual(self.work(), "new sales entered after the first start")
        self.assertEqual(self.pending.read_bytes(), b"old backup")         # still on disk, never deleted


class TestTryToBreakIt(Base):
    def refused_and_stuck(self, data=b"old backup"):
        self.put(data)
        with patch.object(Path, "replace", self.no_move):
            self.start()

    def test_no_marker_at_all_the_ledger_alone_blocks_the_rerun(self):
        self.refused_and_stuck()
        (self.h / "data" / launcher.RESTORE_FAILED).unlink(missing_ok=True)       # no restore_failed.json
        self.work("new")
        self.start()
        self.assertEqual((self.runs(), self.work()), (1, "new"))

    def test_marker_written_but_move_failing_halfway(self):
        self.put()
        calls = []

        def half(path, target):             # the first rename works on paper (marker gets written), a later one fails
            calls.append(target)
            raise PermissionError("halfway")
        with patch.object(Path, "replace", half):
            self.start()
        self.assertTrue((self.h / "data" / launcher.RESTORE_FAILED).exists())
        self.work("new")
        self.start()
        self.assertEqual((self.runs(), self.work()), (1, "new"))

    def test_a_different_newer_file_is_a_new_request_and_runs(self):
        self.refused_and_stuck(b"old backup")
        self.put(b"a different backup the owner chose later")
        self.start()
        self.assertEqual(self.runs(), 2)                  # content differs: not the handled file

    def test_two_rejected_files_at_once(self):
        self.refused_and_stuck(b"first")
        self.put(b"second")
        with patch.object(Path, "replace", self.no_move):
            self.start()                                   # second file runs (new content) and is stuck too
        runs = self.runs()
        self.work("new")
        self.start()                                       # restart with "second" in place
        self.assertEqual((self.runs(), self.work()), (runs, "new"))
        self.put(b"first")                                  # and the first one coming back is still not run
        self.start()
        self.assertEqual((self.runs(), self.work()), (runs, "new"))

    def test_a_rejection_followed_by_a_successful_restore(self):
        self.refused_and_stuck(b"first")
        self.pending.unlink()                              # the owner removed it himself (we never do)
        self.assertIsNone(self.start())                    # nothing pending: the ledger is cleared
        self.put(b"first")                                  # same bytes again are a new request
        self.start()
        self.assertEqual(self.runs(), 2)
        self.assertTrue(list((self.h / "backups").glob("*.zip")))   # and it was moved normally

    def test_the_owners_fresh_confirmation_lets_the_same_file_run_again(self):
        self.refused_and_stuck()
        sha = launcher._file_sha256(self.pending)
        (self.h / "data" / launcher.RESTORE_ACCEPTED).write_text('{"sha256": "%s"}' % sha, encoding="utf-8")
        self.start()
        self.assertEqual(self.runs(), 2)

    def test_ledger_in_data_unwritable_the_second_copy_in_logs_still_blocks(self):
        self.put()
        real = launcher._atomic_write

        def aw(path, text):
            if path.parent.name == "data":
                raise PermissionError("ro")
            return real(path, text)
        with patch.object(Path, "replace", self.no_move), patch.object(launcher, "_atomic_write", aw):
            self.start()
        self.work("new")
        self.start()
        self.assertEqual((self.runs(), self.work()), (1, "new"))

    def test_nothing_can_be_moved_or_recorded_the_program_does_not_open(self):
        self.put()
        with patch.object(Path, "replace", self.no_move), \
                patch.object(Path, "write_text", side_effect=PermissionError("ro")), \
                patch.object(launcher, "_atomic_write", side_effect=PermissionError("ro")):
            got = self.start()
        self.assertEqual(got, launcher.RESTORE_HOLD)
        self.assertTrue(self.pending.exists())
        self.assertEqual(self.told[-1], launcher.MSG_RESTORE_HOLD.format(path=self.pending))

    def test_an_applied_restore_that_cannot_be_archived_or_recorded_also_holds(self):
        # the restore SUCCEEDED (first run exits 0 here): data replaced, file stuck, and no ledger can be written
        (self.program / "manage.py").write_text('import sys\nprint("restored and verified")\nsys.exit(0)\n', encoding="utf-8")
        self.put()
        with patch.object(Path, "replace", self.no_move), \
                patch.object(Path, "write_text", side_effect=PermissionError("ro")), \
                patch.object(launcher, "_atomic_write", side_effect=PermissionError("ro")):
            self.assertEqual(self.start(), launcher.RESTORE_HOLD)


class TestSecurityReviewAttacks(Base):
    """The four attacks that beat the previous version (security review F1-F4), reproduced for real."""

    def stuck(self, data=b"old backup"):
        self.put(data)
        with patch.object(Path, "replace", self.no_move):
            self.start()
        self.assertTrue(self.pending.exists())

    def test_F1_a_truncated_ledger_does_not_let_the_stuck_file_run_again(self):
        for damage in ("", '{"sha25'):                         # a crash mid-write; a cut-off write
            with self.subTest(damage=damage):
                self.setUp()
                self.stuck()
                for f in launcher._ledger_files(self.h):
                    f.write_text(damage, encoding="utf-8")
                self.work("new")
                got = self.start()
                self.assertEqual((self.runs(), self.work()), (1, "new"))   # the attack: it ran again and overwrote
                self.assertEqual(got, launcher.RESTORE_HOLD)
                self.assertEqual(self.pending.read_bytes(), b"old backup")

    def test_F1_a_ledger_with_bytes_that_are_not_utf8_never_crashes_a_start(self):
        for damage in (b"\xff\xfe\x00{", b"\x80" * 40):
            with self.subTest(damage=damage):
                self.setUp()
                for f in launcher._ledger_files(self.h):          # no pending file: the start must not raise
                    f.parent.mkdir(parents=True, exist_ok=True)
                    f.write_bytes(damage)
                self.assertIsNone(self.start())
                kept = [p.read_bytes() for d in ("data", "logs") for p in (self.h / d).glob("*.corrupt-*")]
                self.assertEqual(kept, [damage, damage])           # never lost: a copy of each bad file is kept
                self.setUp()
                self.stuck()                                       # a stuck, already handled file and bad bytes
                for f in launcher._ledger_files(self.h):
                    f.write_bytes(damage)
                self.work("new")
                self.assertEqual(self.start(), launcher.RESTORE_HOLD)
                self.assertEqual((self.runs(), self.work()), (1, "new"))
                self.assertEqual(self.pending.read_bytes(), b"old backup")   # the pending restore is not lost

    def test_messages_say_what_the_program_actually_does(self):
        stuck = launcher.MSG_RESTORE_APPLIED_FILE_STUCK
        self.assertNotIn("لو سبته هيتكرر", stuck)                           # it does not repeat: the sha is recorded first
        self.assertIn("مش هيتكرر", stuck)
        self.assertIn("تغيّر اسمه", stuck)
        self.assertIn("«استرجع بياناتي»", launcher.MSG_RESTORE_SET_ASIDE)   # and how to confirm again

    def test_F1_the_ledger_is_written_through_a_temp_file_and_a_crash_keeps_the_old_content(self):
        f = self.h / "data" / "x.json"
        f.write_text('{"sha256": ["aa"]}', encoding="utf-8")
        with patch.object(launcher.os, "replace", side_effect=OSError("power cut")):
            with self.assertRaises(OSError):
                launcher._atomic_write(f, '{"sha256": ["aa", "bb"]}')
        self.assertEqual(f.read_text(encoding="utf-8"), '{"sha256": ["aa"]}')     # never half

    def test_F2_exists_returning_false_does_not_wipe_the_ledger(self):
        self.stuck()
        before = [f.read_text(encoding="utf-8") for f in launcher._ledger_files(self.h)]
        self.work("new")
        with patch.object(Path, "exists", lambda self_: False):    # the reviewer's simulation
            self.start()
        self.assertEqual([f.read_text(encoding="utf-8") for f in launcher._ledger_files(self.h)], before)
        self.start()                                               # next, normal start
        self.assertEqual((self.runs(), self.work()), (1, "new"))

    def test_F2_a_stat_that_fails_keeps_the_ledger_and_runs_nothing(self):
        self.stuck()
        before = [f.read_text(encoding="utf-8") for f in launcher._ledger_files(self.h)]
        real = os.stat

        def deny(path, *a, **k):
            if str(path).endswith("pending_restore.zip"):
                raise PermissionError("deny ACL")
            return real(path, *a, **k)
        self.work("new")
        with patch.object(launcher.os, "stat", deny):
            self.assertEqual(self.start(), launcher.RESTORE_HOLD)
        self.assertEqual([f.read_text(encoding="utf-8") for f in launcher._ledger_files(self.h)], before)
        self.assertEqual((self.runs(), self.work()), (1, "new"))

    def test_F3_a_clean_backup_refused_once_has_a_route_to_run_again(self):
        self.stuck()
        self.start()                                               # blocked on every start meanwhile
        self.assertEqual(self.runs(), 1)
        self.assertIn("استرجع بياناتي", self.told[-1])              # the notice names the route
        # and the first-run screen keeps showing it after the box is dismissed (restore_failed.json), in Arabic only
        import json
        from app.core import backup
        marker = json.loads((self.h / "data" / launcher.RESTORE_FAILED).read_text(encoding="utf-8"))
        shown = backup.restore_reason_ar(marker["reason"], marker["code"]).replace("logs/restore.log", "")
        self.assertIn("تختاره تاني", shown)
        self.assertFalse([c for c in shown if "a" <= c.lower() <= "z"], shown)
        self.assertEqual(marker["file"], "pending_restore.zip")
        # the route: he chooses the same file again on the first-run screen; the app rewrites pending_restore.zip
        # and (now) writes the sha-bound confirmation for every accepted upload, clean or warned
        sha = launcher._file_sha256(self.pending)
        (self.h / "data" / launcher.RESTORE_ACCEPTED).write_text('{"sha256": "%s", "warnings": []}' % sha,
                                                                 encoding="utf-8")
        self.start()
        self.assertEqual(self.runs(), 2)

    def test_F4_the_ledger_is_written_before_the_rename_and_a_crash_at_the_rename_is_covered(self):
        self.put()
        seen = []

        class Crash(BaseException):
            pass

        def crash_at_rename(path, target):
            seen.append(launcher._ledger_read(self.h)[0])
            raise Crash()
        with patch.object(Path, "replace", crash_at_rename):
            with self.assertRaises(Crash):
                self.start()                                       # the launcher dies right at the move
        self.assertTrue(seen and seen[0], "the ledger was empty when the rename started")
        self.work("new")
        self.start()                                               # next start: the file is in place, handled
        self.assertEqual((self.runs(), self.work()), (1, "new"))


class TestSecurityReviewRound2(Base):
    """v4: the five findings of the second security review, each reproduced."""

    def stuck(self, data=b"old backup"):
        self.put(data)
        with patch.object(Path, "replace", self.no_move):
            self.start()
        self.assertTrue(self.pending.exists())

    def test_1_malformed_ledger_shapes_cannot_be_read_as_nothing_blocked(self):
        shapes = ['{"sha256": "abc"}', '{"sha256": {"a": 1}}', '{"sha256": [123]}', '{"sha256": [null]}',
                  '{"sha256": ["short"]}', '{"sha256": ["%s"]}' % ("Z" * 64), '[]', '{"other": []}']
        for shape in shapes:
            with self.subTest(shape=shape):
                self.setUp()
                self.stuck()
                for f in launcher._ledger_files(self.h):
                    f.write_text(shape, encoding="utf-8")
                self.work("new")
                self.assertEqual(self.start(), launcher.RESTORE_HOLD)
                self.assertEqual((self.runs(), self.work()), (1, "new"))
                self.assertTrue(self.pending.exists())

    def test_2_a_crash_after_the_child_finished_but_before_the_record_cannot_rerun_the_file(self):
        self.put()

        class Crash(BaseException):
            pass
        real = launcher.subprocess.run

        def child_then_kill(*a, **k):
            real(*a, **k)                      # the restore ran (first run refuses here); then the launcher is killed
            raise Crash()
        with patch.object(launcher.subprocess, "run", child_then_kill):
            with self.assertRaises(Crash):
                self.start()
        self.assertEqual(self.runs(), 1)
        self.work("new")
        self.start()                           # next start: the file is still there
        self.assertEqual((self.runs(), self.work()), (1, "new"))

    def test_2b_when_the_file_cannot_be_recorded_it_is_set_aside_and_the_program_opens(self):
        self.put()
        with patch.object(launcher, "_atomic_write", side_effect=PermissionError("ro")):
            got = self.start()
        aside = self.h / "data" / "pending_restore.blocked.zip"
        self.assertIs(got, False)                                          # not HOLD: the program opens
        self.assertEqual(self.runs(), 0)                                   # the restore did not run
        self.assertFalse(self.pending.exists())
        self.assertEqual(aside.read_bytes(), b"old backup")                # set aside, never deleted
        self.assertEqual(self.told, [launcher.MSG_RESTORE_SET_ASIDE.format(path=aside)])
        self.assertIn(str(aside), self.told[0].splitlines())               # the path on its own line
        marker = json.loads((self.h / "data" / launcher.RESTORE_FAILED).read_text(encoding="utf-8"))
        self.assertTrue(marker["reason"].endswith(launcher.MSG_RESTORE_SET_ASIDE_REASON))
        self.assertTrue(launcher.MSG_RESTORE_SET_ASIDE_REASON.startswith("ملف الاسترجاع اتحط على جنب"))
        self.assertNotIn("آخر استرجاع اترفض", marker["reason"])             # app.js already prepends that sentence
        self.assertEqual(marker["file"], aside.name)                       # the file that exists now
        self.assertIsNone(self.start())                                    # nothing pending, nothing can repeat

    def test_2e_two_set_asides_in_the_same_second_never_overwrite_each_other(self):
        with patch.object(launcher.time, "strftime", return_value="20261205-120000"), \
                patch.object(launcher, "_atomic_write", side_effect=PermissionError("ro")):
            for body in (b"first", b"second", b"third"):
                self.pending.write_bytes(body)
                self.assertIs(self.start(), False)
        got = sorted(p.read_bytes() for p in (self.h / "data").glob("pending_restore.blocked*.zip"))
        self.assertEqual(got, [b"first", b"second", b"third"])

    def test_2f_a_set_aside_name_that_cannot_be_checked_holds_and_never_spins(self):
        real = launcher._pending_state
        calls = []

        def state(path):
            if "blocked" in Path(path).name:
                calls.append(path)
                return "unknown" if len(calls) > 1 else "present"
            return real(path)
        self.put()
        with patch.object(launcher, "_atomic_write", side_effect=PermissionError("ro")), \
                patch.object(launcher, "_pending_state", side_effect=state):
            self.assertEqual(self.start(), launcher.RESTORE_HOLD)
        self.assertLess(len(calls), 5)
        self.assertEqual(self.runs(), 0)
        self.assertEqual(self.pending.read_bytes(), b"old backup")          # untouched
        self.assertEqual(self.told, [launcher.MSG_RESTORE_HOLD.format(path=self.pending)])

    # P1 (Codex, #650): the owner's confirmation marker must be consumed BEFORE the restore runs
    def accept(self):
        sha = launcher._file_sha256(self.pending)
        (self.h / "data" / launcher.RESTORE_ACCEPTED).write_text('{"sha256": "%s"}' % sha, encoding="utf-8")

    @staticmethod
    def marker_stuck():
        real = Path.unlink

        def unlink(path, *a, **k):
            if path.name == launcher.RESTORE_ACCEPTED:
                raise PermissionError("locked")
            return real(path, *a, **k)
        return patch.object(Path, "unlink", unlink)

    def test_2g_marker_that_cannot_be_removed_and_file_that_cannot_move_never_runs_twice(self):
        self.put()
        self.accept()
        with self.marker_stuck(), patch.object(Path, "replace", self.no_move):
            self.start()                                       # start 1: runs once; neither marker nor file can go
            self.assertTrue(self.pending.exists())
            self.work("new")                                   # work entered after the first start
            self.start()                                       # start 2: the very same file and marker
        self.assertEqual((self.runs(), self.work()), (1, "new"))

    def test_2h_marker_that_cannot_be_consumed_at_all_holds_and_nothing_runs(self):
        self.put()
        self.accept()
        with self.marker_stuck(), patch.object(Path, "write_text", side_effect=PermissionError("ro")):
            self.assertEqual(self.start(), launcher.RESTORE_HOLD)
        self.assertEqual(self.runs(), 0)
        self.assertTrue(self.pending.exists())
        self.assertEqual(self.told, [launcher.MSG_RESTORE_HOLD.format(path=self.pending)])

    def test_2i_a_fresh_confirmation_is_consumed_before_the_restore_runs(self):
        self.put()
        self.accept()
        marker = self.h / "data" / launcher.RESTORE_ACCEPTED
        seen = []
        real = launcher.subprocess.run

        def run(*a, **k):
            seen.append(marker.exists())
            return real(*a, **k)
        with patch.object(launcher.subprocess, "run", run):
            self.start()
        self.assertEqual(seen, [False])
        self.assertEqual(self.runs(), 1)

    def test_2c_when_it_can_be_neither_recorded_nor_set_aside_the_start_holds(self):
        self.put()
        with patch.object(launcher, "_atomic_write", side_effect=PermissionError("ro")), \
                patch.object(Path, "replace", self.no_move):
            self.assertEqual(self.start(), launcher.RESTORE_HOLD)
        self.assertEqual(self.runs(), 0)
        self.assertTrue(self.pending.exists())

    def test_2d_an_earlier_set_aside_file_is_never_overwritten(self):
        earlier = self.h / "data" / "pending_restore.blocked.zip"
        earlier.write_bytes(b"an earlier file")
        self.put()
        with patch.object(launcher, "_atomic_write", side_effect=PermissionError("ro")):
            self.assertIs(self.start(), False)
        self.assertEqual(earlier.read_bytes(), b"an earlier file")
        others = [p for p in (self.h / "data").glob("pending_restore.blocked*.zip") if p != earlier]
        self.assertEqual([p.read_bytes() for p in others], [b"old backup"])

    def test_3_one_corrupt_copy_does_not_shut_the_program_when_the_other_holds_the_sha(self):
        self.stuck()
        logs_copy = self.h / "logs" / launcher.RESTORE_LEDGER
        logs_copy.write_text('{"sha25', encoding="utf-8")                    # corrupt copy
        self.assertIn(launcher._file_sha256(self.pending),
                      (self.h / "data" / launcher.RESTORE_LEDGER).read_text(encoding="utf-8"))
        self.work("new")
        got = self.start()
        self.assertIs(got, False)                                              # blocked, program opens: not HOLD
        self.assertEqual((self.runs(), self.work()), (1, "new"))
        # and when the sha is in nothing readable, it still holds
        (self.h / "data" / launcher.RESTORE_LEDGER).write_text("", encoding="utf-8")
        self.assertEqual(self.start(), launcher.RESTORE_HOLD)

    def test_4_after_an_applied_restore_the_notice_names_a_route_that_exists(self):
        self.put()
        (self.program / "manage.py").write_text(
            'import sys, pathlib\npathlib.Path("ran.log").open("a").write("run\\n")\nprint("restored and verified")\nsys.exit(0)\n',
            encoding="utf-8")
        with patch.object(Path, "replace", self.no_move):
            self.start()                                   # applied; the file cannot be moved at all
        self.assertTrue(self.pending.exists())
        self.start()                                       # next start: blocked
        notice = self.told[-1]
        self.assertIn(str(self.pending), notice.splitlines())
        for route in ("تنقل", "تغيّر اسمه", "تحذفه"):       # the file route works in every state, with or without data
            self.assertIn(route, notice)
        self.assertIn("استرجع بياناتي", notice)             # and the screen route, said to depend on the screen
        # take the file route for real: the owner moves the file away
        moved = self.pending.with_name("moved-by-owner.zip")
        os.rename(self.pending, moved)
        self.assertIsNone(self.start())                    # nothing pending: certain absence clears the ledger
        self.put()                                          # the same bytes later are a new request again
        self.start()
        self.assertEqual(self.runs(), 2)

    def test_5_the_blocked_reason_on_screen_has_no_exit_code(self):
        import json
        from app.core import backup
        self.stuck()
        self.start()
        marker = json.loads((self.h / "data" / launcher.RESTORE_FAILED).read_text(encoding="utf-8"))
        shown = backup.restore_reason_ar(marker["reason"], marker["code"])
        self.assertNotIn("(0)", shown)
        self.assertFalse(shown.rstrip().endswith(")"), shown)


class TestMainHonoursHold(_Harness):
    def test_main_does_not_start_the_server_on_hold(self):
        launcher.run_pending_restore.return_value = launcher.RESTORE_HOLD
        with patch.object(launcher.subprocess, "Popen") as popen:
            self.assertEqual(self.run_main(), 1)
        popen.assert_not_called()


del _Harness
if __name__ == "__main__":
    unittest.main()
