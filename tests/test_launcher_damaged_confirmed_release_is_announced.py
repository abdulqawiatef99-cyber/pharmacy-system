"""#267 (safe subset): a confirmed release that later fails verification used to re-raise out of the windowless
launcher: no window, no message. Now the launcher says so, logs it, and stops. It selects no other build, rewrites
no release state and deletes nothing (the fallback chain is the owner's decision). Synthetic data only."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import launcher
import release_bootstrap as releases
from tests.test_m020_launcher_tells_when_it_cannot_start import TestLauncherTellsWhenItCannotStart as Base


class TestDamagedConfirmedRelease(Base):
    def damaged(self, code_home):
        raise releases.ReleaseError("Release is missing or failed source verification")

    def test_1_confirmed_release_failing_verification_is_announced_and_nothing_moves(self):
        state = {"active": {"id": "r2"}, "previous": {"id": "r1"}, "pending": False}
        with patch.object(launcher, "recover") as rec, patch.object(releases, "rollback") as rb, \
                patch.object(launcher.subprocess, "Popen") as popen:
            self.assertEqual(self.run_main(state=state, selected=self.damaged), 1)
        self.assertEqual(len(self.shown), 1)
        self.assertIn(launcher.MSG_DAMAGED, self.shown[0])
        rec.assert_not_called()                      # no rollback, no fallback: the build is not changed
        rb.assert_not_called()
        self.assertIn("failed verification", (self.h / "logs" / "update.log").read_text(encoding="utf-8"))

    def test_2_pending_case_still_rolls_back_as_before(self):
        self.assertEqual(self.run_main(state={"pending": {"id": "x"}}, selected=self.damaged, recovered=False), 1)
        self.assertEqual(self.shown, [launcher.MSG_ROLLBACK])


del Base            # keep only this file's tests when discovered
if __name__ == "__main__":
    unittest.main()
