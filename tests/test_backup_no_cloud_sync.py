"""Ops review P2-3 (full review 15/12/2026): a backup folder that syncs to the internet is refused.

Every backup holds customers' and patients' names and numbers and the password and PIN hashes; real data never
leaves the pharmacy's PC (owner rules §4). Both the flash-drive folder and the local backup folder (#821).

Review 848 then found two P1s: the backup screen still told the pharmacist to use a Google Drive folder while the
program refuses one (P1-1), and a folder saved before this check kept taking every hourly backup silently while
CHANGES_AR said the program refuses it (P1-2). The second is closed by naming that folder on the backup screen, the
home card and the summary, never by refusing the copy, which would leave the pharmacy with no off-device copy."""
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path, PureWindowsPath
from unittest import mock

from app.core import backup_location
from app.core.autobackup import AutoBackup
from app.core.errors import ValidationFailed
from tests.helpers import DBTestCase
from tests.test_backup_restore_screen import _RestoreCase

ROOT = Path(__file__).resolve().parent.parent


class TestCloudSynced(unittest.TestCase):
    def test_every_known_client_by_name(self):
        for path in ("/home/u/MEGAsync/x", "/home/u/Mega/x", "/home/u/pCloud Drive/x", "/home/u/Nextcloud/x",
                     "/home/u/Box/x", "/home/u/Box Sync/x", "/home/u/Syncthing/x", "/home/u/Sync/x",
                     "/home/u/Google Drive/Shared drives/x", "/home/u/iCloud Drive/x", "/home/u/Dropbox/x",
                     "/home/u/OneDrive - Pharmacy/x"):
            with self.subTest(path=path):
                if path.endswith("/Sync/x"):
                    self.assertFalse(backup_location.cloud_synced(Path(path), env={}))   # a plain «Sync» is not one
                else:
                    self.assertTrue(backup_location.cloud_synced(Path(path), env={}))

    def test_a_mapped_letter_is_looked_up(self):
        """Z: alone says nothing; its network target does (review 848 P2-1)."""
        with mock.patch.object(backup_location, "_drive_target", return_value="\\\\server\\share\\Dropbox\\نسخ"):
            self.assertTrue(backup_location.cloud_synced(Path("Z:\\نسخ"), env={}))
        with mock.patch.object(backup_location, "_drive_target", return_value="\\\\server\\share\\backups"):
            self.assertFalse(backup_location.cloud_synced(Path("Z:\\نسخ"), env={}))
        with mock.patch.object(backup_location, "_drive_target", return_value=None):
            self.assertFalse(backup_location.cloud_synced(Path("Z:\\نسخ"), env={}))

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


class TestAnOldSyncFolderKeepsWorkingAndIsNamed(unittest.TestCase):
    """Review 848 P1-2. A settings file written before this check (or by hand) still points at a sync folder: the
    copies must keep going there (a pharmacy with no off-device copy is worse off than one with a leaky folder),
    and the screen, the home card and the summary must say so."""

    def setUp(self):
        from tests.helpers import DBTestCase
        self.case = DBTestCase("run")
        self.case.setUp()
        self.addCleanup(self.case.tearDown)
        self.tmp, self.db, self.ctx = self.case.tmp, self.case.db, self.case.ctx
        self.sdir = self.tmp / "state"
        self.sdir.mkdir()
        from app.core.autobackup import AutoBackup
        self.ab = AutoBackup(self.db, self.tmp / "uploads", self.tmp / "backups", self.sdir)
        self.sync = self.tmp / "OneDrive - Pharmacy"
        self.sync.mkdir()
        # the way an old install has it: the settings file itself, not update_settings (which refuses it now)
        (self.sdir / "backup_settings.json").write_text(json.dumps({"offsite_dir": str(self.sync)}), encoding="utf-8")

    def test_health_card_and_screen_name_the_folder(self):
        h = self.ab.health(detail=True)
        self.assertIn("cloud_folder", h["reasons"])
        self.assertTrue(h["offsite_cloud"])
        self.assertEqual(h["level"], "warning")        # a warning, not an error: the backups are still being made
        card = self.ab.owner_card()
        self.assertIn("cloud_folder", card["reasons"])
        self.assertFalse(card["green"])
        said = self.ab.screen(detail=True)["text"]
        self.assertIn("بيتزامن مع النت", said)
        self.assertIn("غيّرها من جهاز الصيدلية", said)
        self.assertTrue(self.ab.status(self.ctx)["offsite_cloud"])

    def test_the_copy_still_reaches_the_old_folder(self):
        st = self.ab.run("manual", force=True)
        self.assertTrue(st.get("last_ok"), st)
        self.assertIsNone(st.get("offsite_error"))
        self.assertEqual(len(list(self.sync.rglob("pharmacy-backup-*.zip"))), 1)   # never blocked: only warned
        self.assertIn("cloud_folder", self.ab.health()["reasons"])

    def test_the_backups_own_folder_is_named_too(self):
        """Windows moves the program's data into OneDrive; the backups next to it then sync as well."""
        from app.core.autobackup import AutoBackup
        ab = AutoBackup(self.db, self.tmp / "uploads", self.tmp / "Dropbox" / "backups", self.tmp / "state2")
        h = ab.health(detail=True)
        self.assertIn("cloud_folder", h["reasons"])
        self.assertTrue(h["local_cloud"])
        self.assertFalse(h["offsite_cloud"])
        self.assertIn("بيتزامن مع النت", ab.screen()["text"])

    def test_a_plain_folder_is_not_flagged(self):
        (self.sdir / "backup_settings.json").write_text(
            json.dumps({"offsite_dir": str(self.tmp / "flash")}), encoding="utf-8")
        self.assertNotIn("cloud_folder", self.ab.health()["reasons"])
        self.assertFalse(self.ab.health()["offsite_cloud"])


class TestTheSameFolderIsNeverRefused(_RestoreCase):
    """Review 848 P2: the cloud check came before the "same folder" compare, so saving the folder already in use,
    or going back to the default when Windows moved Documents into OneDrive, failed with a refusal and left the
    owner with no way to save at all."""

    def test_the_same_sync_folder_retyped_is_not_a_change(self):
        """Review 848 v2, P3-2: the change test compared text, so a trailing separator or different capitals (the
        same folder on Windows) was refused as a new sync folder."""
        from app.core.autobackup import AutoBackup
        sync = self.tmp / "Dropbox" / "backups"
        sync.mkdir(parents=True)
        sdir = self.tmp / "data"
        (sdir / "backup_settings.json").write_text(json.dumps({"offsite_dir": str(sync)}), encoding="utf-8")
        ab = AutoBackup(self.db, self.s.upload_dir, lambda: self.s.backup_path, sdir, env_dir=self.s.backup_dir)
        for retyped in (str(sync) + "/", str(sync) + "//"):
            with self.subTest(retyped=retyped):
                self.assertEqual(ab.update_settings(self.ctx, {"offsite_dir": retyped})["offsite_dir"], retyped)

    def test_the_folder_already_in_use_is_accepted(self):
        sync = self.tmp / "Dropbox" / "backups"
        sync.mkdir(parents=True)
        self.assertEqual(backup_location.validate(str(sync), data_dir=self.s.data_dir, current=sync, offsite=None),
                         sync.resolve())

    def test_the_default_folder_is_allowed_and_the_screen_warns(self):
        """P2-2: when Windows moved the data into OneDrive, «back to the default» was refused and the owner was
        trapped. The default next to the data is allowed now, and the warning is what he sees instead."""
        from app.core.autobackup import AutoBackup
        data = self.tmp / "OneDrive" / "data"
        data.mkdir(parents=True)
        default = backup_location.default_dir(data)
        self.assertTrue(backup_location.cloud_synced(default))
        self.assertEqual(backup_location.validate(str(default), data_dir=data, current=self.s.backup_dir,
                                                 offsite=None), default.resolve())
        ab = AutoBackup(self.db, self.tmp / "uploads", default, data)
        self.assertIn("cloud_folder", ab.health()["reasons"])
        self.assertTrue(ab.status(self.ctx)["local_cloud"])

    def test_a_different_sync_folder_is_still_refused(self):
        with self.assertRaises(ValidationFailed) as e:
            backup_location.validate(str(self.tmp / "Dropbox" / "other"), data_dir=self.s.data_dir,
                                     current=self.s.backup_dir, offsite=None)
        self.assertEqual(e.exception.code, "backup_cloud_folder")


class TestAMappedLetterThatCannotBeReadIsNamed(unittest.TestCase):
    """Review 848 v2, P2-2: cloud_synced() returns False when Windows will not say where a mapped letter leads, and
    the screen said nothing — a check that did not run, reported as a check that passed."""

    def test_drive_unchecked_is_true_only_for_a_network_letter_it_could_not_read(self):
        with mock.patch.object(backup_location.os, "name", "nt"), \
                mock.patch.object(backup_location, "_drive_type", return_value=4), \
                mock.patch.object(backup_location, "_drive_target", return_value=None):
            self.assertTrue(backup_location.drive_unchecked(PureWindowsPath("Z:\\نسخ")))
        with mock.patch.object(backup_location.os, "name", "nt"), \
                mock.patch.object(backup_location, "_drive_type", return_value=4), \
                mock.patch.object(backup_location, "_drive_target", return_value="\\\\server\\share"):
            self.assertFalse(backup_location.drive_unchecked(PureWindowsPath("Z:\\نسخ")))
        with mock.patch.object(backup_location.os, "name", "nt"), \
                mock.patch.object(backup_location, "_drive_type", return_value=3):
            self.assertFalse(backup_location.drive_unchecked(PureWindowsPath("D:\\PharmacyBackups")))
        self.assertFalse(backup_location.drive_unchecked(Path("/media/flash/x")))   # not Windows: nothing to resolve

    def test_the_two_warnings_never_appear_together(self):
        """Review 848 v3: a folder whose own text names a client (Z:\\Dropbox\\نسخ) whose letter is unreadable had both
        «syncs to the internet» and «was not checked» on the same panel."""
        case = DBTestCase("run")
        case.setUp()
        self.addCleanup(case.tearDown)
        sdir = case.tmp / "state"
        sdir.mkdir()
        (sdir / "backup_settings.json").write_text(json.dumps({"offsite_dir": "Z:\\Dropbox\\نسخ"}),
                                                   encoding="utf-8")
        ab = AutoBackup(case.db, case.tmp / "uploads", case.tmp / "backups", sdir)
        with mock.patch.object(backup_location, "drive_unchecked", return_value=True):
            st = ab.status(case.ctx)
        self.assertTrue(st["offsite_cloud"])
        self.assertFalse(st["offsite_drive_unchecked"])        # the name already answered it

    def test_a_junction_into_onedrive_is_caught(self):
        """Review 848 v3: abspath does not follow a junction, so a backups folder that is a junction into OneDrive
        stopped being caught. resolve() is back, inside the memo."""
        case = DBTestCase("run")
        case.setUp()
        self.addCleanup(case.tearDown)
        sync = case.tmp / "OneDrive - Pharmacy"
        (sync / "backups").mkdir(parents=True)
        link = case.tmp / "D-backups"
        try:
            link.symlink_to(sync / "backups", target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("no symlinks here")
        self.assertNotIn("onedrive", str(link).casefold())      # the name alone says nothing
        ab = AutoBackup(case.db, case.tmp / "uploads", link, case.tmp / "state")
        self.assertIn("cloud_folder", ab.health()["reasons"])
        self.assertTrue(ab.status(case.ctx)["local_cloud"])

    def test_the_answer_is_kept_for_a_minute(self):
        """health() is polled; the resolve() behind the answer must not run on every poll."""
        case = DBTestCase("run")
        case.setUp()
        self.addCleanup(case.tearDown)
        ab = AutoBackup(case.db, case.tmp / "uploads", case.tmp / "backups", case.tmp / "state")
        with mock.patch.object(backup_location, "cloud_synced", return_value=False) as seen:
            ab._cloud_folder(str(case.tmp / "flash"))
            first = seen.call_count
            ab._cloud_folder(str(case.tmp / "flash"))
            self.assertEqual(seen.call_count, first)
            self.assertEqual(first, 2)          # the folder as typed, then its resolved path — once each
            ab._cloud_cache.clear()
            ab._cloud_folder(str(case.tmp / "flash"))
            self.assertGreater(seen.call_count, first)

    def test_status_carries_it_and_the_screen_says_it(self):
        from app.core.autobackup import AutoBackup
        case = DBTestCase("run")
        case.setUp()
        self.addCleanup(case.tearDown)
        sdir = case.tmp / "state"
        sdir.mkdir()
        (sdir / "backup_settings.json").write_text(json.dumps({"offsite_dir": "Z:\\نسخ"}), encoding="utf-8")
        ab = AutoBackup(case.db, case.tmp / "uploads", case.tmp / "backups", sdir)
        with mock.patch.object(backup_location, "drive_unchecked", return_value=True):
            self.assertTrue(ab.status(case.ctx)["offsite_drive_unchecked"])
        js = (ROOT / "app" / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn("b.offsite_drive_unchecked ?", js)
        self.assertIn("مش قادر أتأكد إن حرف القرص ده بيوصل لفين", js)


class TestTheScreenNoLongerSendsHimToASyncFolder(unittest.TestCase):
    """Review 848 P1-1: the off-device field said «أو مجلد Google Drive على الجهاز» while the program refuses a
    folder with that name, and the module description offered the same thing."""

    def test_the_field_label_and_its_english(self):
        js = (ROOT / "app" / "web" / "app.js").read_text(encoding="utf-8")
        self.assertNotIn("مجلد Google Drive على الجهاز", js)
        self.assertIn("ذاكرة فلاش أو قرص خارجي على الجهاز — مش فولدر بيتزامن مع النت (المسار كامل)", js)
        en = (ROOT / "app" / "web" / "i18n-en.js").read_text(encoding="utf-8")
        self.assertIn('"ذاكرة فلاش أو قرص خارجي على الجهاز": "USB stick or external disk on this PC"', en)
        self.assertIn('"مش فولدر بيتزامن مع النت": "not a folder that syncs to the internet"', en)

    def test_the_module_description_no_longer_offers_one(self):
        src = (ROOT / "app" / "core" / "autobackup.py").read_text(encoding="utf-8")
        self.assertNotIn("a Google Drive folder synced on the PC", src)

    def test_the_card_and_both_screens_have_a_line_for_the_warning(self):
        """Review 848 v2, P2-1: status() returned local_cloud but bkLocalHtml never drew it, so the one screen where
        the owner would change the folder said nothing while CHANGES_AR said the screen warns."""
        js = (ROOT / "app" / "web" / "app.js").read_text(encoding="utf-8")
        card = js[js.index("const BK_CARD = {"):js.index("function backupCard(")]
        self.assertIn("cloud_folder:", card)
        self.assertIn("BK_CARD[r]", js)                      # the card's lines come from that map
        self.assertIn("${b.offsite_cloud ?", js)             # the off-device field warns
        self.assertIn("bkLocalHtml(b.local, b.local_cloud)", js)
        local = js[js.index("function bkLocalHtml("):js.index("// ---------------------------------------------------------------- restore")]
        self.assertIn("cloud ?", local)                      # the backups' own folder warns, on its own panel
        self.assertIn("المكان ده بيتزامن مع النت", local)

    def test_the_refusal_names_the_clients_it_knows(self):
        from app.core.messages import MESSAGES
        said = MESSAGES["backup.cloud_folder"]["ar"]
        for name in ("ون درايف", "دروب بوكس", "جوجل درايف", "ميجا", "pCloud", "نكست كلاود", "بوكس", "سينك ثينج"):
            self.assertIn(name, said)

    def test_no_dead_english_key_is_left_behind(self):
        en = (ROOT / "app" / "web" / "i18n-en.js").read_text(encoding="utf-8")
        self.assertNotIn("فلاشة أو هارد خارجي أو فولدر Google Drive", en)

    def test_changes_ar_no_longer_promises_a_plain_refusal(self):
        said = (ROOT / "docs" / "CHANGES_AR.md").read_text(encoding="utf-8")
        self.assertIn("لو المكان المحفوظ عندك من قبل", said)
