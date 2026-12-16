"""Ops review P2-3 (full review 15/12/2026): a backup folder that syncs to the internet is refused.

Every backup holds customers' and patients' names and numbers and the password and PIN hashes; real data never
leaves the pharmacy's PC (owner rules §4). Both the flash-drive folder and the local backup folder (#821)."""
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.core import backup_location
from app.core.errors import ValidationFailed
from tests.test_backup_restore_screen import _RestoreCase


class TestCloudSynced(unittest.TestCase):
    def test_names_and_sync_roots(self):
        self.assertTrue(backup_location.cloud_synced(Path("/home/u/OneDrive - Pharmacy/Backups")))
        self.assertTrue(backup_location.cloud_synced(Path("/home/u/Dropbox/x")))
        self.assertTrue(backup_location.cloud_synced(Path("/home/u/Google Drive/x")))
        self.assertTrue(backup_location.cloud_synced(Path("/home/u/Documents/x"), env={"OneDrive": "/home/u/Documents"}))
        self.assertFalse(backup_location.cloud_synced(Path("/media/flash/PharmacyBackups"), env={}))
        self.assertFalse(backup_location.cloud_synced(Path("/data/DropboxNotes/x"), env={}))   # only the whole name


class TestRefusedEverywhere(_RestoreCase):
    def test_flash_folder_inside_onedrive_is_refused(self):
        sync = self.tmp / "Documents"
        sync.mkdir()
        from app.core.autobackup import AutoBackup
        ab = AutoBackup(self.db, self.s.upload_dir, lambda: self.s.backup_path, self.s.data_dir, env_dir=self.s.backup_dir)
        with mock.patch.dict(os.environ, {"OneDrive": str(sync)}):
            with self.assertRaises(ValidationFailed) as e:
                ab.update_settings(self.ctx, {"offsite_dir": str(sync / "نسخ")})
        self.assertEqual(e.exception.code, "backup_cloud_folder")
        with self.assertRaises(ValidationFailed):
            ab.update_settings(self.ctx, {"offsite_dir": str(self.tmp / "OneDrive" / "b")})

    def test_local_folder_inside_dropbox_is_refused(self):
        with self.assertRaises(ValidationFailed) as e:
            backup_location.validate(str(self.tmp / "Dropbox" / "PharmacyBackups"), data_dir=self.s.data_dir,
                                     current=self.s.backup_dir, offsite=None)
        self.assertEqual(e.exception.code, "backup_cloud_folder")
        self.assertFalse((self.tmp / "Dropbox").exists())       # refused before anything is made
