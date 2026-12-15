"""Owner 15/12/2026: «nothing of the program's on C, they format C when Windows is reinstalled; work on D».
The backup screen chooses the folder for the backups on this PC (same permission as the flash-drive folder).

- the folder is checked like the flash-drive one: full path, local (no \\\\share, no network drive), made when
  missing, really writable (a test file written and removed), not the data folder, not the flash-drive folder;
- before the switch every existing backup is copied there and each copy compared by sha256; the switch happens only
  when all matched; nothing is deleted from the old folder, and the screen says how many, how big and where;
- every user of the backups folder follows the new one at once (automatic and manual backups, the backup before a
  smart update, the list on the screen, the free-space check, retention, the flash-drive copy, health);
- PHARM_BACKUP_DIR still wins, and the screen says so; the change is in the audit log (old, new, how many copied);
- the health check warns when the backups share the database's disk."""
import json
from dataclasses import replace
from pathlib import Path
from unittest import mock

from starlette.testclient import TestClient

from app import config
from app.api.app import create_app
from app.core import audit, backup, backup_location, people
from app.core.autobackup import AutoBackup
from app.core.errors import Forbidden, ValidationFailed
from app.purchasing.service import Purchasing
from tests.helpers import DBTestCase, OWNER_PW

H = {"X-Requested-With": "pharm"}


class LocalDirCase(DBTestCase):
    def setUp(self):
        super().setUp()
        self.data = self.tmp / "home" / "data"          # installed layout: <home>\data and <home>\backups
        self.data.mkdir(parents=True)
        self.old = backup_location.default_dir(self.data)
        self.ab = AutoBackup(self.db, self.tmp / "uploads", self.old, self.data)
        self.new = self.tmp / "D" / "PharmacyBackups"

    def seed_old(self) -> dict:
        """Backups of every kind in the old folder: automatic, manual, a pre-restore copy, a raw copy, and a
        half-written .part file (not a backup: never copied)."""
        self.old.mkdir(parents=True, exist_ok=True)
        (self.old / "pharmacy-backup-20261130-080000-auto.zip").write_bytes(b"auto" * 2000)
        (self.old / "pharmacy-backup-20261201-120000-manual.zip").write_bytes(b"manual" * 1000)
        (self.old / "pre-restore").mkdir(exist_ok=True)
        (self.old / "pre-restore" / "pharmacy-backup-20261202-100000-pre-restore.zip").write_bytes(b"pre" * 500)
        (self.old / "pre-migrate-UNVERIFIED-20261203-090000.db").write_bytes(b"raw" * 300)
        (self.old / "pharmacy-backup-20261204-000000-auto.zip.part").write_bytes(b"half")
        return {str(f.relative_to(self.old)): backup._sha256(f) for f in self.old.rglob("*")
                if f.is_file() and not f.name.endswith(".part")}

    def assert_unchanged(self):
        self.assertFalse((self.data / backup_location.FILE).exists())
        self.assertEqual(self.ab.backup_dir, self.old)


class TestValidation(LocalDirCase):
    def test_refusals_change_nothing(self):
        self.ab.update_settings(self.ctx, {"offsite_dir": str(self.tmp / "E")})
        program = backup_location.PROGRAM_ROOT / "app" / "web" / "bk"
        for bad in ("", "   ", "relative\\folder", "backups", "\\\\server\\share\\bk", "//server/share/bk",
                    str(self.data), str(self.data / "sub"), str(self.data.parent),
                    str(self.tmp / "E"), str(self.tmp / "E" / "inside"), str(program), str(self.old / "inner")):
            with self.subTest(path=bad), self.assertRaises(ValidationFailed):
                backup_location.validate(bad, data_dir=self.data, current=self.old, offsite=str(self.tmp / "E"))
            if bad.strip():
                with self.subTest(via="change", path=bad), self.assertRaises(ValidationFailed):
                    self.ab.change_local_dir(self.ctx, bad)
            self.assert_unchanged()
        self.assertFalse(program.exists())

    def test_a_network_drive_letter_is_refused(self):
        with mock.patch.object(backup_location, "_drive_type", return_value=4), self.assertRaises(ValidationFailed):
            self.ab.change_local_dir(self.ctx, str(self.new))
        self.assert_unchanged()

    def test_a_folder_that_cannot_be_written_is_refused(self):
        with mock.patch.object(Path, "write_bytes", side_effect=PermissionError("denied")), \
                self.assertRaises(ValidationFailed) as cm:
            self.ab.change_local_dir(self.ctx, str(self.new))
        self.assertIn("مش قادر أكتب", str(cm.exception))
        self.assert_unchanged()

    def test_a_missing_folder_is_made_and_the_test_file_removed(self):
        self.ab.change_local_dir(self.ctx, str(self.new))
        self.assertTrue(self.new.is_dir())
        self.assertEqual([f for f in self.new.iterdir() if f.name.startswith(".pharmacy-write-test")], [])


class TestCopyAndSwitch(LocalDirCase):
    def test_every_backup_is_copied_and_checked_and_nothing_is_deleted(self):
        before = self.seed_old()
        out = self.ab.change_local_dir(self.ctx, str(self.new))
        self.assertTrue(out["changed"])
        self.assertEqual(out["copied"], len(before))
        for rel, sha in before.items():
            self.assertEqual(backup._sha256(self.new / rel), sha, rel)       # the copy is the same bytes
            self.assertEqual(backup._sha256(self.old / rel), sha, rel)       # and the old file is still there
        self.assertTrue((self.old / "pharmacy-backup-20261204-000000-auto.zip.part").exists())
        self.assertFalse(list(self.new.rglob("*.part")))
        self.assertEqual(self.ab.backup_dir, self.new.resolve())
        info = self.ab.status(self.ctx)["local"]
        self.assertEqual(info["folder"], str(self.new.resolve()))
        self.assertEqual(len(info["old"]), 1)
        self.assertEqual(info["old"][0]["folder"], str(self.old))
        self.assertEqual(info["old"][0]["count"], len(before))
        self.assertEqual(info["old"][0]["bytes"], sum((self.old / r).stat().st_size for r in before))

    def test_a_copy_that_does_not_match_stops_the_switch(self):
        self.seed_old()
        real = backup._sha256

        def bad(p):
            return "0" * 64 if str(p).endswith(".part") else real(p)
        with mock.patch.object(backup, "_sha256", side_effect=bad), self.assertRaises(ValidationFailed):
            self.ab.change_local_dir(self.ctx, str(self.new))
        self.assert_unchanged()
        self.assertFalse(list(self.new.rglob("*.part")))

    def test_a_different_file_with_the_same_name_stops_it_and_a_same_one_counts(self):
        before = self.seed_old()
        self.new.mkdir(parents=True)
        name = "pharmacy-backup-20261201-120000-manual.zip"
        (self.new / name).write_bytes(b"other bytes")
        with self.assertRaises(ValidationFailed):
            self.ab.change_local_dir(self.ctx, str(self.new))
        self.assert_unchanged()
        self.assertEqual((self.new / name).read_bytes(), b"other bytes")      # never overwritten
        (self.new / name).write_bytes((self.old / name).read_bytes())         # the same bytes: already copied
        out = self.ab.change_local_dir(self.ctx, str(self.new))
        self.assertEqual(out["already"], 1)
        self.assertEqual(out["copied"], len(before) - 1)

    def test_not_enough_space_stops_it(self):
        self.seed_old()
        self.new.mkdir(parents=True)
        with mock.patch.object(backup_location.shutil, "disk_usage", return_value=mock.Mock(free=10, total=10, used=0)), \
                self.assertRaises(ValidationFailed) as cm:
            self.ab.change_local_dir(self.ctx, str(self.new))
        self.assertIn("المساحة", str(cm.exception))
        self.assert_unchanged()

    def test_back_to_the_default_folder(self):
        self.seed_old()
        self.ab.change_local_dir(self.ctx, str(self.new))
        self.ab.run("manual", force=True)
        out = self.ab.change_local_dir(self.ctx, "")
        self.assertTrue(out["changed"])
        self.assertEqual(self.ab.backup_dir, self.old.resolve())
        self.assertEqual(self.ab.status(self.ctx)["local"]["old"][0]["folder"], str(self.new.resolve()))

    def test_the_same_folder_is_no_change(self):
        out = self.ab.change_local_dir(self.ctx, str(self.old))
        self.assertFalse(out["changed"])
        self.assert_unchanged()

    def test_permission_and_audit(self):
        people.add_user(self.db, self.ctx, username="mgr", full_name="M", password="Staff-Pass-2026",
                        role_code="manager")
        with self.assertRaises(Forbidden):
            self.ab.change_local_dir(self.login("mgr", "Staff-Pass-2026"), str(self.new))
        self.assert_unchanged()
        before = self.seed_old()
        self.ab.change_local_dir(self.ctx, str(self.new))
        row = self.db.one("SELECT before_json, after_json, user_id FROM audit_log WHERE action='backup.local_dir'")
        self.assertIsNotNone(row)
        b, a = json.loads(row["before_json"]), json.loads(row["after_json"])
        self.assertEqual(b["folder"], str(self.old))
        self.assertEqual(a["folder"], str(self.new.resolve()))
        self.assertEqual(a["copied"], len(before))
        self.assertEqual(row["user_id"], self.ctx.user_id)
        self.assertIn("backup.local_dir", audit.ACTION_LABELS)


class TestReviewFixes(LocalDirCase):
    """Independent review 15/12: a drive root or a folder holding other files is never copied or scanned whole;
    the flash folder may not sit inside the local folder; a link to a share is refused; a missing chosen disk does
    not stop a restore; a failed save of the choice is an Arabic refusal."""

    def test_a_drive_root_is_refused(self):
        root = Path(self.tmp.anchor)
        with self.assertRaises(ValidationFailed) as cm:
            backup_location.validate(str(root), data_dir=self.data, current=self.old, offsite=None)
        self.assertIn("القرص كله", str(cm.exception))

    def test_only_the_programs_own_files_are_copied_and_counted(self):
        before = self.seed_old()
        (self.old / "other").mkdir()
        (self.old / "other" / "personal.txt").write_text("x")
        (self.old / "notes.txt").write_text("x")
        out = self.ab.change_local_dir(self.ctx, str(self.new))
        self.assertEqual(out["copied"], len(before))
        self.assertFalse((self.new / "other").exists())
        self.assertFalse((self.new / "notes.txt").exists())
        self.assertEqual(self.ab.status(self.ctx)["local"]["old"][0]["count"], len(before))

    def test_the_flash_folder_may_not_be_inside_the_local_folder(self):
        self.ab.change_local_dir(self.ctx, str(self.new))
        with self.assertRaises(ValidationFailed):
            self.ab.update_settings(self.ctx, {"offsite_dir": str(self.new / "flash")})

    def test_a_folder_that_resolves_to_a_share_is_refused(self):
        with mock.patch.object(backup_location, "_drive_type", side_effect=lambda p: 4 if p == self.new.resolve() else None), \
                self.assertRaises(ValidationFailed):
            self.ab.change_local_dir(self.ctx, str(self.new))
        self.assert_unchanged()

    def test_a_failed_save_is_refused_in_arabic_and_changes_nothing(self):
        self.seed_old()
        with mock.patch.object(backup_location, "save", side_effect=PermissionError("denied")), \
                self.assertRaises(ValidationFailed):
            self.ab.change_local_dir(self.ctx, str(self.new))
        self.assert_unchanged()
        self.assertIsNone(self.db.one("SELECT 1 FROM audit_log WHERE action='backup.local_dir'"))

    def test_a_missing_chosen_disk_keeps_the_restore_copy_where_the_launcher_said(self):
        import manage
        gone = Path(self.tmp.anchor) / "no-such-disk-xyz" / "PharmacyBackups"   # absolute on Windows too
        backup_location.save(self.data, gone, self.old)   # only written, never made
        s = replace(config.load(), data_dir=self.data, backup_dir=None)
        self.assertEqual(manage._backups(str(self.old / "pre-restore"), s, "pre-restore"),
                         gone / "pre-restore")
        with mock.patch.object(backup_location, "disk_present", return_value=False):
            self.assertEqual(manage._backups(str(self.old / "pre-restore"), s, "pre-restore"), self.old / "pre-restore")


class TestCodexP2(LocalDirCase):
    """Codex on #821: the fresh-start tool's copies move too; an unreadable old folder stops the move."""

    def test_fresh_start_copies_are_moved_and_counted(self):
        before = self.seed_old()
        fs = self.old / "fresh-start-20261120-2200"
        fs.mkdir()
        (fs / "pharmacy.db").write_bytes(b"db" * 100)
        out = self.ab.change_local_dir(self.ctx, str(self.new))
        self.assertEqual(out["copied"], len(before) + 1)
        self.assertEqual((self.new / fs.name / "pharmacy.db").read_bytes(), b"db" * 100)
        self.assertEqual(self.ab.status(self.ctx)["local"]["old"][0]["count"], len(before) + 1)

    def test_an_unreadable_old_folder_stops_the_move(self):
        self.seed_old()
        real = Path.iterdir

        def deny(p):
            if p == self.old:
                raise PermissionError("denied")
            return real(p)
        with mock.patch.object(Path, "iterdir", deny), self.assertRaises(ValidationFailed) as cm:
            self.ab.change_local_dir(self.ctx, str(self.new))
        self.assertIn("مش قادر أقرا", str(cm.exception))
        self.assert_unchanged()

    def test_an_unreadable_sub_folder_stops_the_move(self):
        self.seed_old()
        real = Path.iterdir

        def deny(p):
            if p.name == "pre-restore":
                raise PermissionError("denied")
            return real(p)
        with mock.patch.object(Path, "iterdir", deny), self.assertRaises(ValidationFailed):
            self.ab.change_local_dir(self.ctx, str(self.new))
        self.assert_unchanged()


class TestEveryUserFollows(LocalDirCase):
    def switch(self):
        self.seed_old()
        self.ab.change_local_dir(self.ctx, str(self.new))
        return self.new.resolve()

    def test_backups_list_retention_disk_offsite_and_health_use_the_new_folder(self):
        new = self.switch()
        usb = self.tmp / "E"
        usb.mkdir()
        self.ab.update_settings(self.ctx, {"offsite_dir": str(usb), "keep_last": 1, "keep_daily": 0, "keep_weekly": 0})
        seen = []
        real = backup_location.shutil.disk_usage

        def du(p):
            seen.append(Path(p))
            return real(p)
        with mock.patch("app.core.autobackup.shutil.disk_usage", side_effect=du):
            st = self.ab.run("manual", force=True)                          # manual and automatic: one path
        self.assertTrue(st["last_ok"], st.get("last_error"))
        self.assertTrue((new / st["last_file"]).is_file())
        self.assertIn(new, seen)                                            # the free-space check
        self.assertTrue((usb / self.ab.device_folder() / st["last_file"]).is_file())   # the flash-drive copy
        old_auto = "pharmacy-backup-20261130-080000-auto.zip"
        self.assertFalse((new / old_auto).exists())                         # retention ran in the new folder
        self.assertTrue((self.old / old_auto).exists())                     # the old folder is never pruned
        names = [f["name"] for f in self.ab.status(self.ctx)["files"]]
        self.assertIn(st["last_file"], names)                               # the list on the screen
        self.assertEqual(self.ab.status(self.ctx)["folder"], str(new))
        (new / st["last_file"]).unlink()
        self.assertIn("file_missing", self.ab.health()["reasons"])          # health looks in the new folder

    def test_a_new_start_reads_the_choice(self):
        new = self.switch()
        again = AutoBackup(self.db, self.tmp / "uploads", self.old, self.data)
        self.assertEqual(again.backup_dir, new)

    def test_settings_manage_smart_update_and_restore_follow(self):
        new = self.switch()
        s = replace(config.load(), data_dir=self.data, db_path=self.tmp / "test.db", upload_dir=self.tmp / "uploads",
                    backup_dir=None)
        self.assertEqual(s.backup_path, new)
        import manage
        self.assertEqual(manage._backups(None, s), new)
        # the installed launcher always names <home>\backups\pre-restore: it now means the chosen folder
        self.assertEqual(manage._backups(str(self.old / "pre-restore"), s, "pre-restore"), new / "pre-restore")
        self.assertEqual(manage._backups(str(self.tmp / "elsewhere"), s), self.tmp / "elsewhere")
        from app.core import smart_update as su
        got = {}
        with mock.patch.object(su, "space_needs", side_effect=lambda st, bd, needs_db: got.setdefault("dir", bd) and []):
            su.check_space(s)
        self.assertEqual(Path(got["dir"]), new)                             # the backup before a smart update
        with mock.patch.object(backup, "create", return_value=new / "x.zip") as create, \
                mock.patch.object(backup, "verify_archive", return_value=[]), \
                mock.patch.object(backup, "blocking", return_value=False):
            su._verified_backup(self.db, s, manage._backups(None, s))
        self.assertEqual(Path(create.call_args[0][2]), new)

    def test_day_health_free_space_and_same_disk_warning(self):
        from app.reports import dayhealth
        rows = {c["key"]: c for c in dayhealth.pc_checks(self.db, self.data, org_id=self.ctx.org_id,
                                                         backup_dir=self.old)}
        self.assertIn("backup_disk", rows)
        self.assertEqual(rows["backup_place"]["status"], "warn")          # tmp: the database's own disk
        with mock.patch.object(backup_location, "same_disk", return_value=False):
            rows = {c["key"]: c for c in dayhealth.pc_checks(self.db, self.data, org_id=self.ctx.org_id,
                                                             backup_dir=self.new)}
        self.assertEqual(rows["backup_place"]["status"], "ok")
        self.assertTrue(self.ab.local_info()["same_disk_as_db"])


class TestEnvironmentWins(LocalDirCase):
    def test_pharm_backup_dir_wins_and_the_screen_says_so(self):
        env = self.tmp / "envdir"
        ab = AutoBackup(self.db, self.tmp / "uploads", self.old, self.data, env_dir=env)
        backup_location.save(self.data, self.new, self.old)                 # a choice made before
        self.assertEqual(ab.backup_dir, env)
        self.assertTrue(ab.local_info()["env"])
        with self.assertRaises(ValidationFailed) as cm:
            ab.change_local_dir(self.ctx, str(self.tmp / "other"))
        self.assertIn("PHARM_BACKUP_DIR", str(cm.exception))
        s = replace(config.load(), data_dir=self.data, backup_dir=env)
        self.assertEqual(s.backup_path, env)
        self.assertEqual(replace(s, backup_dir=None).backup_path, self.new)

    def test_a_hand_edited_file_falls_back_to_the_default(self):
        for bad in ('{"folder": "relative"}', '{"folder": "\\\\\\\\srv\\\\share"}', "not json", '["x"]'):
            (self.data / backup_location.FILE).write_text(bad, encoding="utf-8")
            with self.subTest(content=bad):
                self.assertEqual(self.ab.backup_dir, self.old)


class TestLocalDirAPI(DBTestCase):
    def setUp(self):
        super().setUp()
        self.data = self.tmp / "home" / "data"
        self.data.mkdir(parents=True)
        self.s = replace(config.load(), upload_dir=self.tmp / "up", anthropic_api_key=None, data_dir=self.data,
                         backup_dir=None)
        self.c = TestClient(create_app(self.db, self.s, Purchasing(self.db, self.s)))
        self.new = self.tmp / "D" / "PharmacyBackups"

    def login_http(self, user="owner", pw=OWNER_PW):
        r = self.c.post("/api/auth/login", json={"username": user, "password": pw}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)

    def test_owner_moves_the_folder_and_the_program_follows_without_restart(self):
        self.login_http()
        r = self.c.post("/api/backup/run", json={}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        first = r.json()["state"]["last_file"]
        r = self.c.post("/api/backup/local-dir", json={"folder": str(self.new)}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        j = r.json()
        self.assertTrue(j["moved"]["changed"])
        self.assertEqual(j["moved"]["copied"], 1)
        self.assertEqual(j["local"]["folder"], str(self.new.resolve()))
        self.assertEqual(j["local"]["old"][0]["count"], 1)
        self.assertTrue((self.new / first).is_file())
        r = self.c.post("/api/backup/run", json={}, headers=H)            # the running program, no restart
        self.assertTrue((self.new / r.json()["state"]["last_file"]).is_file())
        from app.core import retention
        with mock.patch.object(retention, "sizes", return_value={}) as sizes:
            self.c.get("/api/system/storage")
        self.assertEqual(Path(sizes.call_args[0][3]), self.new.resolve())
        from app.core import device_settings
        with mock.patch.object(device_settings, "sources", return_value=[]) as src:
            self.c.get("/api/settings/device-restore/sources")
        self.assertEqual(Path(src.call_args[0][1]), self.new.resolve())
        keys = {c["key"] for c in self.c.get("/api/health/day").json()["pc"]}
        self.assertIn("backup_disk", keys)

    def test_only_who_manages_settings(self):
        self.login_http()
        r = self.c.post("/api/backup/local-dir", json={"folder": str(self.new)})     # no X-Requested-With
        self.assertEqual(r.status_code, 401)
        people.add_user(self.db, self.ctx, username="mgr", full_name="M", password="Staff-Pass-2026",
                        role_code="manager")
        other = TestClient(self.c.app)
        r = other.post("/api/auth/login", json={"username": "mgr", "password": "Staff-Pass-2026"}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        r = other.post("/api/backup/local-dir", json={"folder": str(self.new)}, headers=H)
        self.assertEqual(r.status_code, 403, r.text)
        self.assertFalse((self.data / backup_location.FILE).exists())
        r = self.c.post("/api/backup/local-dir", json={"folder": "relative"}, headers=H)
        self.assertEqual(r.status_code, 422, r.text)

    def test_not_from_another_pc(self):
        app = self.c.app

        async def from_another_pc(scope, receive, send):
            if scope["type"] == "http":
                scope = dict(scope, client=("192.168.1.50", 51515))
            await app(scope, receive, send)
        c = TestClient(from_another_pc, base_url="http://127.0.0.1:8000")
        r = c.post("/api/auth/login", json={"username": "owner", "password": OWNER_PW}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        r = c.post("/api/backup/local-dir", json={"folder": str(self.new)}, headers=H)
        self.assertEqual(r.status_code, 403, r.text)
        self.assertFalse(self.new.exists())
