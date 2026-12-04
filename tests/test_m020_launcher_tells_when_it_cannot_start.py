"""M-020: the launcher runs windowless (pythonw), so every start that cannot finish must say so on the screen.
Four paths: settle() fails, rollback fails (journal path), rollback fails (candidate did not start), server child
exits with an error. A clean exit (0) and a restart (75) stay silent. Synthetic data only."""
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import launcher
import release_bootstrap as releases


class TestLauncherTellsWhenItCannotStart(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.h = Path(self.tmp.name) / "home"
        self.root = Path(self.tmp.name) / "program"
        self.root.mkdir()
        self.shown = []
        self.patches = [
            patch.object(launcher, "ROOT", self.root),
            patch.object(launcher, "notify", lambda h, text: self.shown.append(text), create=True),
            patch.object(launcher.time, "sleep"),
            patch.object(launcher.threading, "Thread"),
            patch.object(launcher, "run_pending_restore"),
            patch.object(releases, "adopt_installer", return_value=None),
            patch.object(releases, "write_capability"),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def run_main(self, *, settled=True, state=None, selected=None, ready=True, recovered=False, codes=(0,)):
        procs = []
        for c in codes:
            m = Mock()
            m.wait.return_value = c
            m.poll.return_value = 1 if not ready else None
            procs.append(m)
        sel = selected if selected is not None else (lambda code_home: self.root)
        with patch.object(launcher, "settle", return_value=settled), \
                patch.object(releases, "read_state", return_value=state or {}), \
                patch.object(launcher, "_selected_program", side_effect=sel), \
                patch.object(launcher, "recover", return_value=recovered), \
                patch.object(launcher, "candidate_ready", return_value=ready), \
                patch.object(releases, "confirm"), patch.object(releases, "finish_journal"), \
                patch.object(launcher.subprocess, "Popen", side_effect=procs):
            return launcher._main(self.h)

    def test_1_unsettled_update_journal_is_announced(self):
        self.assertEqual(self.run_main(settled=False), 1)
        self.assertEqual(len(self.shown), 1)

    def test_2_failed_rollback_when_selected_program_is_missing_is_announced(self):
        def missing(code_home):
            raise releases.ReleaseError("gone")
        self.assertEqual(self.run_main(state={"pending": {"id": "x"}}, selected=missing, recovered=False), 1)
        self.assertEqual(len(self.shown), 1)

    def test_3_failed_rollback_after_candidate_did_not_start_is_announced(self):
        self.assertEqual(self.run_main(state={"pending": {"id": "x"}}, ready=False, recovered=False, codes=(1,)), 1)
        self.assertEqual(len(self.shown), 1)

    def test_4_server_child_exiting_with_error_is_announced_with_its_code(self):
        self.assertEqual(self.run_main(codes=(1,)), 1)
        self.assertEqual(len(self.shown), 1)
        self.assertIn("1", self.shown[0])

    def test_clean_exit_and_restart_stay_silent(self):
        self.assertEqual(self.run_main(codes=(0,)), 0)
        self.assertEqual(self.run_main(codes=(launcher.RESTART, 0)), 0)
        self.assertEqual(self.shown, [])


class TestNotify(unittest.TestCase):
    """The real notify(): message box when windowless on Windows, stderr on a console, never raises."""
    def test_windowless_windows_run_shows_a_message_box(self):
        box = Mock()
        fake = types.SimpleNamespace(windll=types.SimpleNamespace(user32=types.SimpleNamespace(MessageBoxW=box)))
        with patch.object(launcher, "os", types.SimpleNamespace(name="nt")), \
                patch.object(launcher.sys, "stdout", None), patch.dict(sys.modules, {"ctypes": fake}):
            launcher.notify(Path("h"), "msg")
        box.assert_called_once()
        self.assertIn("msg", box.call_args[0][1])

    def test_console_run_prints_to_stderr(self):
        import io
        err = io.StringIO()
        with patch.object(launcher.sys, "stderr", err):
            launcher.notify(Path("h"), "msg")
        self.assertIn("msg", err.getvalue())

    def test_a_failing_box_never_raises(self):
        box = Mock(side_effect=OSError("x"))
        fake = types.SimpleNamespace(windll=types.SimpleNamespace(user32=types.SimpleNamespace(MessageBoxW=box)))
        with patch.object(launcher, "os", types.SimpleNamespace(name="nt")), \
                patch.object(launcher.sys, "stdout", None), patch.dict(sys.modules, {"ctypes": fake}):
            launcher.notify(Path("h"), "msg")


if __name__ == "__main__":
    unittest.main()
