"""#265: what the owner is told when the restore ran but its files cannot be moved or written.
The dangerous case is a restore that SUCCEEDED (data replaced) whose pending file cannot be archived: the pending
file must not survive, or the next start restores the same backup again over newer work. Synthetic data only."""
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import launcher

FAKE = 'import sys\nprint("{line}")\nsys.exit({code})\n'
_unlink = Path.unlink


class TestRestoreResultFiles(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.h, self.program = self.tmp / "home", self.tmp / "program"
        (self.h / "data").mkdir(parents=True)
        self.program.mkdir()
        self.pending = self.h / "data" / "pending_restore.zip"
        self.told = []
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def run_restore(self, code, *, replace=None, replace_all=False, unlink_pending_fails=False, write_text=None, marker_unlink=False):
        line = "restored and verified" if code == 0 else "RESTORE REFUSED: backup failed verification"
        (self.program / "manage.py").write_text(FAKE.format(line=line, code=code), encoding="utf-8")
        self.pending.write_bytes(b"synthetic")
        if marker_unlink:
            (self.h / "data" / launcher.RESTORE_ACCEPTED).write_text("{}", encoding="utf-8")

        def fake_unlink(path, *a, **k):
            if (unlink_pending_fails and path.name == "pending_restore.zip") or \
                    (marker_unlink and path.name == launcher.RESTORE_ACCEPTED):
                raise PermissionError("locked")
            return _unlink(path, *a, **k)
        ctx = [patch.object(launcher, "notify", lambda h, text: self.told.append(text)),
               patch.object(Path, "unlink", fake_unlink)]
        if replace:
            real = Path.replace

            def fake_replace(path, target):
                if replace_all or "backups" in str(target):
                    raise replace
                return real(path, target)
            ctx.append(patch.object(Path, "replace", fake_replace))
        if write_text:
            ctx.append(patch.object(Path, "write_text", side_effect=write_text, autospec=False))
        for c in ctx:
            c.start()
            self.addCleanup(c.stop)
        return launcher.run_pending_restore(self.program, self.h, dict(os.environ), 0)

    def log(self):
        return (self.h / "logs" / "restore.log").read_text(encoding="utf-8")

    def test_1_restore_applied_but_cannot_be_archived_renames_pending_in_data_and_destroys_nothing(self):
        got = self.run_restore(0, replace=PermissionError("read-only"))
        self.assertIs(got, True)
        self.assertFalse(self.pending.exists())                           # the launcher only reads this exact name
        applied = list((self.h / "data").glob("restore-applied-*.zip"))
        self.assertEqual(len(applied), 1)
        self.assertEqual(applied[0].read_bytes(), b"synthetic")           # kept, not deleted
        self.assertEqual(self.told, [launcher.MSG_RESTORE_APPLIED_NOT_ARCHIVED.format(path=applied[0])])
        self.assertNotIn("لم يتغيّر", self.told[0])                          # the data DID change: never say otherwise
        self.assertIn("read-only", self.log())
        self.assertIsNone(launcher.run_pending_restore(self.program, self.h, dict(os.environ), 0))   # nothing re-runs

    def test_1b_applied_and_even_the_rename_fails_gives_the_full_path_on_its_own_line(self):
        self.run_restore(0, replace=PermissionError("ro"), replace_all=True)
        self.assertTrue(self.pending.exists())
        self.assertEqual(len(self.told), 1)
        lines = self.told[0].splitlines()
        self.assertIn(str(self.pending), lines)                            # full path, on its own line
        self.assertTrue(all(str(self.pending) not in ln or ln == str(self.pending) for ln in lines))
        self.assertIn("والبرنامج شغال", self.told[0])                        # no need to close the program
        self.assertNotIn("لم يتغيّر", self.told[0])
        self.assertIn("could not be renamed either", self.log())

    def test_2_marker_write_failing_after_the_rename_says_where_the_file_went(self):
        got = self.run_restore(1, write_text=PermissionError("locked"))
        self.assertIs(got, False)
        names = [p.name for p in (self.h / "backups").iterdir()]
        self.assertTrue([n for n in names if n.startswith("restore-FAILED-")], names)
        self.assertEqual(self.told, [launcher.MSG_RESTORE_REFUSED_NO_MARKER])
        self.assertNotIn("باقٍ مكانه", self.told[0])                       # the file did move

    def test_2b_refused_restore_whose_file_cannot_be_renamed_keeps_pending_and_says_so(self):
        got = self.run_restore(1, replace=PermissionError("ro"), replace_all=True)
        self.assertIs(got, False)
        self.assertTrue(self.pending.exists())
        self.assertEqual(self.told, [launcher.MSG_RESTORE_FILES])

    def test_3_unreadable_only_accept_marker_cannot_raise_out_of_the_launcher(self):
        self.run_restore(1, marker_unlink=True)                           # must not raise
        self.assertIn("confirmation file", self.log())                     # and the detail is logged
        self.assertTrue((self.h / "data" / launcher.RESTORE_FAILED).exists())


if __name__ == "__main__":
    unittest.main()
