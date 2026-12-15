"""Walk 06/12, defects 1-3 (owner's top priority: data loss).

Defect 1: the program had no restore anywhere but the first-run screen — 102 controls on the backup screen and
not one of them restored anything. Now the backup screen reads a backup file and shows what is inside it (its
own date, its size, the pharmacy name, the item count, the last sale) before anything is replaced, and the
restore button stays shut until the owner types the word.

Defect 2: #/setup opened while a pharmacy was running and offered «استرجاع بياناتي»: one wrong press replaces
the live database. It refuses now, in one line, and points at the backup screen.

Defect 3: the home card said «✓ آخر نسخة احتياطية» while every copy sat on the same PC as the database. Green
now needs a verified copy off this device, inside a sane age.

Each test is written to fail on c1ca8145 and pass on this patch. Synthetic data only."""
import json
import os
import zipfile
import shutil
import tempfile
import unittest
from unittest import mock
from dataclasses import replace
from pathlib import Path

from starlette.testclient import TestClient

from app import config
from app.core.clock import pharmacy_tz
from app.api.app import create_app
from app.catalog import service as cat
from app.core import accounts, backup
from app.db import Database
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node

H = {"X-Requested-With": "pharm"}


class _RestoreCase(unittest.TestCase):
    """A pharmacy with three items and one real backup file on disk, served like the program serves it."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pharm-restore-"))
        self.db = Database(self.tmp / "test.db")
        self.db.migrate()
        accounts.create_organization(self.db, name="صيدلية الشفاء", owner_username="owner",
                                     owner_full_name="Owner", owner_password=OWNER_PW)
        self.ctx = accounts.resolve_session(self.db, accounts.login(self.db, "owner", OWNER_PW)["token"])
        for i in range(3):
            cat.create_item(self.db, self.ctx, {"name_en": f"Item {i}", "pack_size": 1, "public_price": 1000})
        (self.tmp / "data").mkdir()
        self.s = replace(config.load(), upload_dir=self.tmp / "up", data_dir=self.tmp / "data",
                         backup_dir=self.tmp / "backups")
        self.app = create_app(self.db, self.s)
        self.archive = backup.create(self.db, self.s.upload_dir, self.s.backup_dir, tag="manual")

    def tearDown(self):
        self.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def settings(self, **kw):
        """The device's own backup settings, written the way the program writes them."""
        path = self.tmp / "data" / "backup_settings.json"
        cur = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        path.write_text(json.dumps({**cur, **kw}, ensure_ascii=False), encoding="utf-8")

    def state(self, **kw):
        path = self.tmp / "data" / "backup_state.json"
        cur = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        path.write_text(json.dumps({**cur, **kw}, ensure_ascii=False), encoding="utf-8")


SCRIPT_RESTORE = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, file] = process.argv.slice(1);
  const b = await chromium.launch();
  const p = await b.newPage();
  await p.goto(base + '/');
  await p.waitForSelector('#loginForm');
  await p.evaluate(async ([u, w]) => fetch('/api/auth/login', { method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ username: u, password: w }) }), [user, pw]);
  const out = {};
  await p.goto(base + '/#/system');
  await p.waitForSelector('#bkRestore', { timeout: 15000 });
  out.panel = (await p.locator('#bkRestorePanel').count()) > 0;
  out.checkButton = (await p.locator('#bkRestoreCheck').count()) > 0;
  out.fileInput = (await p.locator('#bkRestoreFile').count()) > 0;
  out.restoreButtonBeforeFile = (await p.locator('#bkRestoreGo').count()) > 0;
  await p.setInputFiles('#bkRestoreFile', file);
  await p.locator('#bkRestoreCheck').click();
  await p.waitForSelector('#bkRestoreWord', { timeout: 30000 });
  out.shown = await p.locator('#bkRestoreOut').innerText();
  out.disabledBeforeWord = await p.locator('#bkRestoreGo').isDisabled();
  await p.fill('#bkRestoreWord', 'لا');
  out.disabledWrongWord = await p.locator('#bkRestoreGo').isDisabled();
  await p.fill('#bkRestoreWord', 'استرجاع');
  out.enabledRightWord = !(await p.locator('#bkRestoreGo').isDisabled());
  await b.close();
  console.log(JSON.stringify(out));
})().catch((e) => { console.error(e); process.exit(1); });
"""

SCRIPT_SETUP = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
  const b = await chromium.launch();
  const p = await b.newPage();
  await p.goto(base + '/');
  await p.waitForSelector('#loginForm');
  await p.evaluate(async ([u, w]) => fetch('/api/auth/login', { method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ username: u, password: w }) }), [user, pw]);
  const out = {};
  await p.goto(base + '/#/setup');
  await p.waitForSelector('#setupLocked', { timeout: 15000 });
  out.locked = (await p.locator('#setupLocked').count()) > 0;
  out.restoreForm = await p.locator('#restoreForm').count();
  out.setupForm = await p.locator('#setupForm').count();
  out.line = (await p.locator('#setupLocked').innerText()).replace(/\s+/g, ' ');
  out.toBackupScreen = await p.locator('#setupLocked a[href="#/system"]').count();
  await b.close();
  console.log(JSON.stringify(out));
})().catch((e) => { console.error(e); process.exit(1); });
"""

SCRIPT_HOME = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
  const b = await chromium.launch();
  const p = await b.newPage();
  await p.goto(base + '/');
  await p.waitForSelector('#loginForm');
  await p.evaluate(async ([u, w]) => fetch('/api/auth/login', { method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ username: u, password: w }) }), [user, pw]);
  const out = {};
  await p.goto(base + '/#/home');
  await p.waitForSelector('#bkCard', { timeout: 15000 });
  out.cls = await p.locator('#bkCard').getAttribute('class');
  out.text = (await p.locator('#bkCard').innerText()).replace(/\s+/g, ' ');
  out.link = await p.locator('#bkCard a[href="#/system"]').count();
  await b.close();
  console.log(JSON.stringify(out));
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestRestoreFromTheBackupScreen(_RestoreCase):
    """Defect 1: no restore anywhere in the program."""

    def test_the_backup_screen_reads_the_file_and_asks_for_the_word(self):
        out = run_node(self, SCRIPT_RESTORE, "owner", OWNER_PW, str(self.archive))
        self.assertTrue(out["panel"], "no restore panel on the backup screen")
        self.assertTrue(out["checkButton"] and out["fileInput"], out)
        self.assertFalse(out["restoreButtonBeforeFile"], "a restore button with no file read first")
        # what is inside the file, read from the file: its own date, size, pharmacy, item count
        self.assertIn("صيدلية الشفاء", out["shown"])
        self.assertIn("3", out["shown"])
        with zipfile.ZipFile(self.archive) as z:             # the date the file itself carries
            stamp = json.loads(z.read("manifest.json"))["created_at"][:10]
        day_first = f"{stamp[8:10]}/{stamp[5:7]}/{stamp[0:4]}"
        self.assertIn(day_first, out["shown"])               # day-first, per the program's date rule
        self.assertNotIn(stamp, out["shown"])
        # the word, and only the word, opens the button
        self.assertTrue(out["disabledBeforeWord"])
        self.assertTrue(out["disabledWrongWord"])
        self.assertTrue(out["enabledRightWord"])
        # reading a file changes nothing
        self.assertFalse((self.tmp / "data" / "pending_restore.zip").exists())


@needs_browser
class TestSetupRefusesWhileAPharmacyExists(_RestoreCase):
    """Defect 2: #/setup opened on a running pharmacy with a restore control on it."""

    def test_setup_refuses_and_points_at_the_backup_screen(self):
        out = run_node(self, SCRIPT_SETUP, "owner", OWNER_PW)
        self.assertTrue(out["locked"], out)
        self.assertEqual(out["restoreForm"], 0, "the first-run screen still carries a restore form")
        self.assertEqual(out["setupForm"], 0, "the first-run screen still offers a fresh start")
        self.assertIn("البرنامج والنسخ الاحتياطي", out["line"])
        self.assertEqual(out["toBackupScreen"], 1, "no way to the backup screen")

    def test_the_server_refuses_it_too(self):
        """The screen is not the guard: a page that posts the old endpoint directly is refused as well."""
        c = TestClient(self.app, base_url="http://127.0.0.1:8000")
        c.post("/api/auth/login", json={"username": "owner", "password": OWNER_PW}, headers=H)
        r = c.post("/api/setup/restore", headers=H, files={"file": ("b.zip", self.archive.read_bytes())})
        self.assertEqual(r.status_code, 409, r.text)
        self.assertIn("البرنامج والنسخ الاحتياطي", r.json()["error"]["message"])
        self.assertFalse((self.tmp / "data" / "pending_restore.zip").exists())


@needs_browser
class TestHomeCardIsNotGreenWithoutAnOffDeviceCopy(_RestoreCase):
    """Defect 3: a green «✓ آخر نسخة احتياطية» with no copy off the device."""

    def test_amber_when_no_off_device_backup_and_green_only_with_a_fresh_one(self):
        off = run_node(self, SCRIPT_HOME, "owner", OWNER_PW)
        self.assertNotIn("t-ok", off["cls"], f"green with no off-device copy: {off}")
        self.assertIn("t-warn", off["cls"])
        self.assertIn("لا توجد نسخة خارج الجهاز", off["text"])
        self.assertEqual(off["link"], 1, "no way to the backup screen from the card")
        # a verified copy that landed off the device today: green, and only then
        from datetime import datetime
        # the pharmacy's wall clock: the card asks whether the copy landed today in Cairo, whatever the PC is set to
        now = datetime.now(pharmacy_tz()).replace(tzinfo=None).isoformat(timespec="seconds")
        self.settings(offsite_dir=str(self.tmp / "flash"))
        self.state(offsite_at=now, last_at=now, last_check_at=now, last_ok=True)
        on = run_node(self, SCRIPT_HOME, "owner", OWNER_PW)
        self.assertIn("t-ok", on["cls"], f"not green with a fresh off-device copy: {on}")
        self.assertIn("✓ نسخة احتياطية سليمة خارج الجهاز", on["text"])


class TestAnUnauditedRestoreIsNotStaged(_RestoreCase):
    """F1: the file and the marker must not outlive a failed audit — the next start would restore over the data
    the screen had just told the owner was unchanged."""

    def test_a_failing_audit_leaves_nothing_on_the_disk(self):
        c = TestClient(self.app, base_url="http://127.0.0.1:8000", raise_server_exceptions=False)
        c.post("/api/auth/login", json={"username": "owner", "password": OWNER_PW}, headers=H)
        r = c.post("/api/backup/inspect", headers=H, files={"file": ("b.zip", self.archive.read_bytes())})
        self.assertEqual(r.status_code, 200, r.text)
        token = r.json()["token"]
        with mock.patch.dict(os.environ, {"PHARM_LAUNCHER": "1"}), \
                mock.patch("app.api.app.audit.record", side_effect=RuntimeError("the audit log is locked")):
            r = c.post("/api/backup/restore", headers=H,
                       json={"confirm": backup.RESTORE_WORDS[0], "token": token})
        self.assertGreaterEqual(r.status_code, 500, r.text)
        self.assertFalse((self.tmp / "data" / "pending_restore.zip").exists(),
                         "a restore the owner was told failed would run at the next start")
        self.assertFalse((self.tmp / "data" / backup.RESTORE_ACCEPTED).exists())


class TestTheRestoreNoticeIsReadOnThisPcOnly(_RestoreCase):
    """F4: the notice says what the last restore did and can be cleared; like the restore itself, it belongs to
    the pharmacy's own PC, not to a laptop on the same network with the owner's password."""

    def _login(self, c):
        c.post("/api/auth/login", json={"username": "owner", "password": OWNER_PW}, headers=H)

    def test_the_same_call_from_this_pc_is_answered(self):
        c = TestClient(self.app, base_url="http://127.0.0.1:8000")
        self._login(c)
        self.assertEqual(c.get("/api/backup/restore-result", headers=H).status_code, 200)

    def test_a_client_on_the_network_cannot_read_or_clear_it(self):
        async def from_another_pc(scope, receive, send):
            if scope["type"] == "http":
                scope = dict(scope, client=("192.168.1.50", 51515))
            await self.app(scope, receive, send)

        c = TestClient(from_another_pc, base_url="http://127.0.0.1:8000")
        self._login(c)
        self.assertEqual(c.get("/api/backup/restore-result", headers=H).status_code, 403)
        r = c.post("/api/backup/restore-result", headers=H, json={"dismiss": "result"})
        self.assertEqual(r.status_code, 403)


class TestTheConfirmedFileIsTheFileThatRestores(_RestoreCase):
    """Codex P1-1: restore-candidate.zip was one fixed name, so an upload in another tab replaced the bytes the
    owner had read between the token check and the move, and a file he never saw could be restored."""

    def _client(self):
        c = TestClient(self.app, base_url="http://127.0.0.1:8000")
        c.post("/api/auth/login", json={"username": "owner", "password": OWNER_PW}, headers=H)
        return c

    def _inspect(self, c, name, data):
        r = c.post("/api/backup/inspect", headers=H, files={"file": (name, data)})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_a_second_upload_cannot_stand_in_for_the_token_the_owner_confirmed(self):
        c = self._client()
        first = self._inspect(c, "first.zip", self.archive.read_bytes())
        cat.create_item(self.db, self.ctx, {"name_en": "Later item", "pack_size": 1, "public_price": 1000})
        other = backup.create(self.db, self.s.upload_dir, self.s.backup_dir, tag="manual2")
        second = self._inspect(c, "second.zip", other.read_bytes())
        self.assertNotEqual(first["token"], second["token"])
        with mock.patch.dict(os.environ, {"PHARM_LAUNCHER": "1"}), mock.patch("threading.Timer"):
            r = c.post("/api/backup/restore", headers=H,
                       json={"confirm": backup.RESTORE_WORDS[0], "token": first["token"]})
        self.assertEqual(r.status_code, 200,
                         f"the file the owner read no longer restores after another tab read one: {r.text}")
        self.assertEqual(backup.archive_sha256(self.s.data_dir / "pending_restore.zip"), first["token"],
                         "the restore moved a file the owner never read")

    def test_a_token_with_no_file_behind_it_restores_nothing(self):
        c = self._client()
        with mock.patch.dict(os.environ, {"PHARM_LAUNCHER": "1"}), mock.patch("threading.Timer") as timer:
            r = c.post("/api/backup/restore", headers=H,
                       json={"confirm": backup.RESTORE_WORDS[0], "token": "a" * 64})
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(r.json()["error"]["code"], "restore_not_inspected")
        self.assertFalse((self.s.data_dir / "pending_restore.zip").exists())
        timer.assert_not_called()

    def test_a_candidate_nobody_restored_goes_at_the_next_start(self):
        stale = self.s.data_dir / "restore-candidate.zip"          # what v1 left behind after an inspect
        stale.write_bytes(b"a whole copy of the database nobody asked for")
        create_app(self.db, self.s)
        self.assertFalse(stale.exists(), "a copy of the pharmacy database stayed in the data folder")


class TestTheTypedWordInTheScreenLanguage(unittest.TestCase):
    """Codex P2: English mode asked for «Restore» and the button only opened on the Arabic word."""

    @unittest.skipUnless(shutil.which("node"), "Node not available")
    def test_the_button_opens_on_the_word_the_english_screen_asks_for(self):
        js = (Path(__file__).resolve().parent.parent / "app" / "web" / "app.js").read_text(encoding="utf-8")
        start = js.index("const BK_WORDS")
        end = js.index("\n", js.index("const bkWordOk")) + 1
        script = js[start:end] + """
const cases = [["استرجاع", true], ["Restore", true], ["  restore ", true], ["RESTORE", true],
               ["", false], ["لا", false], ["restoree", false], ["استرجاع النسخة", false]];
console.log(JSON.stringify(cases.map(([v, want]) => [v, want, bkWordOk(v)])));
"""
        import subprocess
        r = subprocess.run([shutil.which("node"), "-e", script], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr[-800:])
        for value, want, got in json.loads(r.stdout.strip().splitlines()[-1]):
            self.assertEqual(want, got, f"{value!r} -> {got}")


if __name__ == "__main__":
    unittest.main()
