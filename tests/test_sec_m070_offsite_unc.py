"""M-070 (review full-2026-12-04): the off-device backup folder may not be a network (UNC) path. Hourly backups
hold the password and PIN hashes and are not encrypted; writing them to another machine's share is refused."""
from app.core.autobackup import AutoBackup
from app.core.errors import ValidationFailed
from tests.helpers import DBTestCase


class TestOffsitePath(DBTestCase):
    def setUp(self):
        super().setUp()
        self.ab = AutoBackup(self.db, self.tmp / "uploads", self.tmp / "backups", self.tmp / "state")

    def test_a_unc_share_is_refused(self):
        for bad in ("\\\\server\\share\\pharmacy", "//server/share/pharmacy", "\\\\?\\UNC\\server\\share"):
            with self.subTest(path=bad), self.assertRaises(ValidationFailed):
                self.ab.update_settings(self.ctx, {"offsite_dir": bad})

    def test_a_local_folder_is_still_accepted(self):
        good = str(self.tmp / "flash")
        cfg = self.ab.update_settings(self.ctx, {"offsite_dir": good})
        self.assertEqual(cfg["offsite_dir"], good)
