"""Review e-backup 5: a backup holds the database, not the settings kept in files on the PC (backup_settings.json:
off-site folder, interval, retention; network.json: mobiles on the Wi-Fi). A restore on another PC silently left
them at their defaults. Now the backup records their non-secret values and the restore lists, in Arabic and as a
notification for the owner, the ones that differ on this PC and must be set again. Nothing is applied."""
import json
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path

from app.core import accounts, backup, security
from app.db import Database
from tests.helpers import fresh_database

security.set_cost(2 ** 10)


class TestRestoreTellsSettingsNotCarried(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pharm-e5-"))
        self.src = self.tmp / "pc1" / "data"
        self.src.mkdir(parents=True)
        self.db = fresh_database(self.src / "pharmacy.db")
        accounts.create_organization(self.db, name="صيدلية تجربة", owner_username="owner", owner_full_name="O",
                                     owner_password="Owner-Pass-2026")
        (self.src / "backup_settings.json").write_text(json.dumps(
            {"interval_min": 15, "offsite_dir": "E:\\نسخ الصيدلية", "keep_last": 10, "token": "SECRET-XYZ"}),
            encoding="utf-8")
        (self.src / "network.json").write_text(json.dumps({"lan": True}), encoding="utf-8")
        self.arch = backup.create(self.db, self.src / "uploads", self.tmp / "pc1" / "backups")
        self.db.close()
        self.dst = self.tmp / "pc2" / "data"                     # another PC: no settings files yet
        self.dst.mkdir(parents=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def restore(self, arch=None):
        return backup.restore(arch or self.arch, self.dst / "pharmacy.db", self.dst / "uploads", self.tmp / "pre")

    def notes(self):
        db = Database(self.dst / "pharmacy.db")
        try:
            return [dict(r) for r in db.all("SELECT * FROM notifications WHERE kind='restore_settings'")]
        finally:
            db.close()

    def test_other_pc_lists_what_must_be_set_again(self):
        with zipfile.ZipFile(self.arch) as z:
            raw = z.read("manifest.json").decode("utf-8")
        self.assertNotIn("SECRET-XYZ", raw)                       # never a token or an unknown key
        self.assertEqual(set(json.loads(raw)["device_settings"]),
                         {k for keys in backup.DEVICE_FILES.values() for k in keys})
        r = self.restore()
        lines = r["not_carried"]
        self.assertEqual(len(lines), 3, lines)                   # off-site folder, interval, mobiles on Wi-Fi
        text = " ".join(lines)
        self.assertIn("E:\\نسخ الصيدلية", text)
        self.assertIn("كل 15 دقيقة", text)
        self.assertIn("واي فاي", text)
        self.assertFalse((self.dst / "backup_settings.json").exists())    # listed, never applied
        self.assertFalse((self.dst / "network.json").exists())
        notes = self.notes()
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0]["severity"], "warning")
        self.assertIn("E:\\نسخ الصيدلية", notes[0]["body"])

    def test_same_settings_here_nothing_to_tell(self):
        for f in ("backup_settings.json", "network.json"):
            shutil.copy2(self.src / f, self.dst / f)
        r = self.restore()
        self.assertEqual(r["not_carried"], [])
        self.assertEqual(self.notes(), [])

    def test_older_backup_without_the_record_says_so(self):
        old = self.tmp / "old.zip"
        with zipfile.ZipFile(self.arch) as zin, zipfile.ZipFile(old, "w") as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                if item.filename == "manifest.json":
                    m = json.loads(data)
                    m.pop("device_settings")
                    data = json.dumps(m).encode("utf-8")
                zout.writestr(item, data)
        r = self.restore(old)
        self.assertEqual(len(r["not_carried"]), 1)
        self.assertIn("ما بتسجلش إعدادات الجهاز", r["not_carried"][0])
        self.assertEqual(len(self.notes()), 1)

    def test_every_line_reaches_the_owner_when_all_settings_differ(self):
        # Codex P2 on #553: one notification body is cut at 500 characters; the later lines were lost
        (self.src / "backup_settings.json").write_text(json.dumps(
            {"interval_min": 15, "offsite_dir": "E:\\" + "مجلد" * 64, "keep_last": 30, "keep_daily": 20,
             "keep_weekly": 12, "on_shift_close": False}), encoding="utf-8")
        db = Database(self.src / "pharmacy.db")
        try:
            arch = backup.create(db, self.src / "uploads", self.tmp / "pc1" / "backups")
        finally:
            db.close()
        r = self.restore(arch)
        self.assertEqual(len(r["not_carried"]), 7, r["not_carried"])
        notes = self.notes()
        bodies = " ".join(n["body"] for n in notes)
        for line in r["not_carried"]:
            self.assertIn(line, bodies)                          # whole, never cut
        self.assertTrue(all(len(n["body"]) <= 500 for n in notes))
        self.assertIn("واي فاي", bodies)
        self.assertIn("قفل الشيفت", bodies)

    def test_odd_values_in_the_manifest_are_ignored(self):
        m = {"device_settings": {"offsite_dir": 5, "interval_min": True, "lan": "yes", "keep_last": -1}}
        self.assertEqual(backup.not_carried(m, self.dst), [])


if __name__ == "__main__":
    unittest.main()
