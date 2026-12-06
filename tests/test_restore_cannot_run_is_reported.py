"""#265 residual: if the restore process cannot even start (antivirus, missing manage.py), run_pending_restore
used to raise out of the windowless launcher: no marker, no message, and the file stayed pending. Synthetic data."""
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import launcher


class TestRestoreThatCannotRunIsReported(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.h, self.program = self.tmp / "home", self.tmp / "program"
        (self.h / "data").mkdir(parents=True)
        self.program.mkdir()
        (self.h / "data" / "pending_restore.zip").write_bytes(b"synthetic")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_oserror_is_a_failed_restore_with_marker_and_kept_file(self):
        with patch.object(launcher.subprocess, "run", side_effect=OSError("blocked by antivirus")):
            self.assertIs(launcher.run_pending_restore(self.program, self.h, dict(os.environ), 0), False)
        names = [p.name for p in (self.h / "backups").iterdir()]
        self.assertTrue([n for n in names if n.startswith("restore-FAILED-")], names)
        self.assertFalse((self.h / "data" / "pending_restore.zip").exists())
        marker = json.loads((self.h / "data" / launcher.RESTORE_FAILED).read_text(encoding="utf-8"))
        self.assertIn("antivirus", (self.h / "logs" / "restore.log").read_text(encoding="utf-8"))   # detail for support


    def test_the_reason_the_owner_sees_is_arabic_only(self):
        from app.core import backup
        with patch.object(launcher.subprocess, "run", side_effect=OSError("[WinError 225] virus")):
            launcher.run_pending_restore(self.program, self.h, dict(os.environ), 0)
        marker = json.loads((self.h / "data" / launcher.RESTORE_FAILED).read_text(encoding="utf-8"))
        shown = backup.restore_reason_ar(marker["reason"], marker["code"]).replace("logs/restore.log", "")   # the file name is a path
        self.assertFalse([c for c in shown if "a" <= c.lower() <= "z"], shown)
        self.assertIn("تعذّر", shown)

    def test_read_only_backups_folder_still_tells_and_does_not_raise(self):
        told = []
        with patch.object(launcher.subprocess, "run", side_effect=OSError("x")), \
                patch.object(Path, "replace", side_effect=PermissionError("read-only")), \
                patch.object(launcher, "notify", lambda h, text: told.append(text)):
            got = launcher.run_pending_restore(self.program, self.h, dict(os.environ), 0)   # must not raise
        self.assertIs(got, False)
        self.assertEqual(told, [launcher.MSG_RESTORE_FILES])
        self.assertTrue((self.h / "data" / "pending_restore.zip").exists())               # nothing moved or deleted
        self.assertIn("read-only", (self.h / "logs" / "restore.log").read_text(encoding="utf-8"))

    def test_marker_write_failing_tells_and_does_not_raise(self):
        told = []
        with patch.object(launcher.subprocess, "run", side_effect=OSError("x")), \
                patch.object(Path, "write_text", side_effect=PermissionError("locked")), \
                patch.object(launcher, "notify", lambda h, text: told.append(text)):
            launcher.run_pending_restore(self.program, self.h, dict(os.environ), 0)
        self.assertEqual(told, [launcher.MSG_RESTORE_REFUSED_NO_MARKER])   # the file did move (v3)


if __name__ == "__main__":
    unittest.main()
