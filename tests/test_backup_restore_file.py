"""The restore screen's two load-bearing pieces, without a browser (walk 06/12, defect 1).

Reading a backup before anything is replaced (`backup.inspect_file`) and the safety copy the restore takes
before it swaps the database (`backup.restore`, unchanged by this patch but now the path the backup screen
uses). Synthetic data only."""
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
import zipfile
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from unittest import mock

from starlette.testclient import TestClient

from app import config
from app.api.app import create_app
from app.catalog import service as cat
from app.core import accounts, backup
from app.db import Database
from tests.helpers import OWNER_PW, DBTestCase

H = {"X-Requested-With": "pharm"}
ROOT = Path(__file__).resolve().parent.parent


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class InspectCase(DBTestCase):
    def setUp(self):
        super().setUp()
        self.up = self.tmp / "uploads"
        self.add_item("Panadol 500mg 24 tab")
        self.add_item("Brufen 400mg 30 tab")
        self.sell_one()
        self.archive = backup.create(self.db, self.up, self.tmp / "bk", tag="manual")

    def add_item(self, name):
        cat.create_item(self.db, self.ctx, {"name_en": name, "pack_size": 2, "public_price": 4000})

    def sell_one(self):
        """One completed sale, written the way the sale service writes it (money in piastres, a branch, a user)."""
        branch = self.db.one("SELECT id FROM branches WHERE org_id=?", (self.ctx.org_id,))["id"]
        with self.db.transaction():
            self.db.execute("INSERT INTO sales (id, org_id, branch_id, sale_no, status, created_by, created_at,"
                            " completed_at) VALUES (?,?,?,?,?,?,?,?)",
                            ("sale-1", self.ctx.org_id, branch, 1, "completed", self.ctx.user_id,
                             "2026-12-05T09:15:00Z", "2026-12-05T09:15:00Z"))


class TestWhatIsInsideTheFile(InspectCase):
    def test_it_answers_the_owner_s_five_questions(self):
        info = backup.inspect_file(self.archive)
        self.assertTrue(info["ok"], info["problems"])
        self.assertEqual(info["bytes"], self.archive.stat().st_size)
        self.assertEqual(info["pharmacy"], "صيدلية الاختبار")
        self.assertEqual(info["items"], 2)
        with zipfile.ZipFile(self.archive) as z:
            made = json.loads(z.read("manifest.json"))["created_at"]
        datetime.fromisoformat(made)                              # a real date, in whatever year
        self.assertEqual(info["created_at"], made)                # the backup's own date, from its manifest
        self.assertTrue(info["last_sale_at"].startswith("2026-12-05"))
        self.assertEqual(info["counts"]["items"], 2)

    def test_it_reads_the_file_only_never_the_live_database(self):
        """The live database is closed: reading a backup must not need it, and must not touch it."""
        self.db.close()
        before = sha(Path(self.tmp / "test.db"))
        info = backup.inspect_file(self.archive)
        self.assertTrue(info["ok"])
        self.assertEqual(info["items"], 2)
        self.assertEqual(sha(Path(self.tmp / "test.db")), before)
        self.db = Database(self.tmp / "test.db")                 # for tearDown

    def test_a_file_that_is_not_a_backup_is_refused_with_a_reason(self):
        cut = self.tmp / "cut.zip"
        cut.write_bytes(self.archive.read_bytes()[: self.archive.stat().st_size // 2])
        info = backup.inspect_file(cut)
        self.assertFalse(info["ok"])
        self.assertTrue(info["problems"], "a damaged file came back with no reason")
        self.assertIsNone(info["pharmacy"])
        self.assertEqual(info["bytes"], cut.stat().st_size)

    def test_a_backup_with_no_sale_says_so_instead_of_guessing(self):
        with self.db.transaction():
            self.db.execute("DELETE FROM sales")
        clean = backup.create(self.db, self.up, self.tmp / "bk2", tag="manual")
        info = backup.inspect_file(clean)
        self.assertTrue(info["ok"], info["problems"])
        self.assertIsNone(info["last_sale_at"])                  # nothing to show, and nothing invented
        self.assertEqual(info["items"], 2)


class TestTheSafetyCopyBeforeTheSwap(InspectCase):
    """Nothing is replaced before the current data is saved, and a restore that fails changes nothing."""

    def test_a_good_restore_keeps_the_current_data_first(self):
        self.add_item("Aspirin 300mg 20 tab")                    # the live data now has three items
        self.db.close()
        db_path = Path(self.tmp / "test.db")
        live_before = sha(db_path)
        pre = self.tmp / "pre-restore"
        r = backup.restore(self.archive, db_path, self.up, pre)
        self.assertEqual(r["pre_restore_kind"], "verified_backup")
        self.assertTrue(Path(r["pre_restore_backup"]).is_file())
        # the safety copy is the OLD data, verified: three items, and it is itself a restorable backup
        old = backup.inspect_file(Path(r["pre_restore_backup"]))
        self.assertTrue(old["ok"], old["problems"])
        self.assertEqual(old["items"], 3)
        self.assertNotEqual(sha(db_path), live_before)
        self.db = Database(db_path)
        self.assertEqual(backup.inspect_file(self.archive)["items"], 2)
        self.assertEqual(self.db.one("SELECT count(*) c FROM items")["c"], 2)

    def test_a_safety_copy_that_does_not_verify_refuses_the_restore(self):
        """F2: the copy of the current data is read back before a single file moves. A write that reached the
        disk torn leaves the owner's own bytes in a RAW folder and replaces nothing."""
        before = self.db.one("SELECT count(*) AS n FROM items")["n"]
        real = backup.create

        def create_then_damage(*a, **k):
            out = real(*a, **k)
            data = out.read_bytes()
            out.write_bytes(data[: len(data) // 2])          # the bytes on disk are not what was written
            return out

        pre = self.tmp / "pre"
        with mock.patch.object(backup, "create", create_then_damage):
            with self.assertRaises(RuntimeError) as raised:
                backup.restore(self.archive, Path(self.db.path), self.up, pre)
        self.assertIn("safety copy", str(raised.exception))
        self.assertEqual(self.db.one("SELECT count(*) AS n FROM items")["n"], before, "data changed anyway")
        folder = Path(self.db.path).parent
        self.assertFalse((folder / backup.RESTORE_JOURNAL).exists())
        self.assertFalse((folder / "pharmacy.restoring").exists())
        self.assertTrue(list(pre.glob("RAW-damaged-database-*")), "the owner's own bytes were thrown away")
        self.assertFalse(list(pre.glob("pharmacy-backup-*.zip")), "a damaged backup left looking usable")

    def test_a_refused_restore_leaves_the_database_exactly_as_it_was(self):
        self.db.close()
        db_path = Path(self.tmp / "test.db")
        before = sha(db_path)
        cut = self.tmp / "cut.zip"
        cut.write_bytes(self.archive.read_bytes()[: self.archive.stat().st_size // 2])
        with self.assertRaises(RuntimeError):
            backup.restore(cut, db_path, self.up, self.tmp / "pre-restore")
        self.assertEqual(sha(db_path), before, "a refused restore changed the database")
        self.assertEqual([p for p in (self.tmp / "pre-restore").glob("pharmacy-backup-*.zip")], [])
        self.db = Database(db_path)


class TestTheWordIsTheOnlyWayIn(InspectCase):
    """The two server steps the screen calls: read the file, then the typed word."""

    def setUp(self):
        super().setUp()
        (self.tmp / "data").mkdir(exist_ok=True)
        self.s = replace(config.load(), upload_dir=self.up, data_dir=self.tmp / "data",
                         backup_dir=self.tmp / "bk")
        self.app = create_app(self.db, self.s)
        self.c = TestClient(self.app, base_url="http://127.0.0.1:8000")
        self.c.post("/api/auth/login", json={"username": "owner", "password": OWNER_PW}, headers=H)

    def inspect(self):
        r = self.c.post("/api/backup/inspect", headers=H,
                        files={"file": ("pharmacy-backup.zip", self.archive.read_bytes())})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_the_file_it_showed_is_the_file_it_restores(self):
        info = self.inspect()
        self.assertEqual(info["token"], sha(self.archive))
        self.assertTrue([p for p in (self.tmp / "data").iterdir() if info["token"] in p.name],
                        "the file it read is not the file its token names")
        with mock.patch.dict(os.environ, {"PHARM_LAUNCHER": "1"}), mock.patch("threading.Timer") as timer:
            r = self.c.post("/api/backup/restore", headers=H,
                            json={"token": "0" * 64, "confirm": "استرجاع"})
            self.assertEqual(r.status_code, 409, r.text)                 # not the file that was read
            self.assertFalse((self.tmp / "data" / "pending_restore.zip").exists())
            timer.assert_not_called()

    def test_a_wrong_word_restores_nothing(self):
        info = self.inspect()
        with mock.patch.dict(os.environ, {"PHARM_LAUNCHER": "1"}), mock.patch("threading.Timer") as timer:
            for word in ("", "استرجاع النسخة", "restoree", "delete"):
                r = self.c.post("/api/backup/restore", headers=H, json={"token": info["token"], "confirm": word})
                self.assertEqual(r.status_code, 422, f"{word!r} was accepted: {r.text}")
            self.assertFalse((self.tmp / "data" / "pending_restore.zip").exists())
            timer.assert_not_called()

    def test_the_word_hands_the_file_over_and_the_marker_binds_it_to_its_bytes(self):
        info = self.inspect()
        with mock.patch.dict(os.environ, {"PHARM_LAUNCHER": "1"}), mock.patch("threading.Timer") as timer:
            r = self.c.post("/api/backup/restore", headers=H, json={"token": info["token"], "confirm": "استرجاع"})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertTrue(r.json()["restarting"])
            self.assertEqual(timer.call_count, 1)                        # the program restarts itself
        pending = self.tmp / "data" / "pending_restore.zip"
        self.assertTrue(pending.is_file())
        self.assertEqual(sha(pending), info["token"])
        marker = json.loads((self.tmp / "data" / backup.RESTORE_ACCEPTED).read_text(encoding="utf-8"))
        self.assertEqual(marker["sha256"], info["token"])                # the launcher runs exactly these bytes

    def test_a_broken_file_is_refused_before_the_word(self):
        cut = self.tmp / "cut.zip"
        cut.write_bytes(self.archive.read_bytes()[: self.archive.stat().st_size // 2])
        r = self.c.post("/api/backup/inspect", headers=H, files={"file": ("cut.zip", cut.read_bytes())})
        self.assertEqual(r.status_code, 200, r.text)
        info = r.json()
        self.assertFalse(info["ok"])
        self.assertIsNone(info["token"])
        self.assertTrue(info["problems_ar"], "no Arabic reason for the owner")
        self.assertEqual(list((self.tmp / "data").glob("restore-candidate-*.zip")), [],
                         "a file the restore would refuse was left where a later step could pick it up")


class TestThePreviewDescribesOnePharmacy(InspectCase):
    """Codex P1-2: the screen showed one pharmacy's name and counted every pharmacy in the file."""

    def setUp(self):
        super().setUp()
        accounts.create_organization(self.db, name="صيدلية تانية", owner_username="owner2",
                                     owner_full_name="Owner Two", owner_password=OWNER_PW)
        other = self.db.one("SELECT id FROM organizations WHERE name=?", ("صيدلية تانية",))["id"]
        ctx2 = accounts.resolve_session(self.db, accounts.login(self.db, "owner2", OWNER_PW)["token"])
        cat.create_item(self.db, ctx2, {"name_en": "Other item", "pack_size": 1, "public_price": 1000})
        branch2 = self.db.one("SELECT id FROM branches WHERE org_id=?", (other,))["id"]
        with self.db.transaction():
            self.db.execute("INSERT INTO sales (id, org_id, branch_id, sale_no, status, created_by, created_at,"
                            " completed_at) VALUES (?,?,?,?,?,?,?,?)",
                            ("sale-2", other, branch2, 1, "completed", ctx2.user_id,
                             "2026-12-06T10:00:00Z", "2026-12-06T10:00:00Z"))
        self.two = backup.create(self.db, self.up, self.tmp / "bk-two", tag="manual")

    def test_the_figures_belong_to_the_pharmacy_whose_name_is_shown(self):
        info = backup.inspect_file(self.two)
        self.assertTrue(info["ok"], info["problems"])
        self.assertEqual(info["pharmacy"], "صيدلية الاختبار")
        self.assertEqual(info["items"], 2, "the item count is every pharmacy's in the file, not this one's")
        self.assertTrue(str(info["last_sale_at"]).startswith("2026-12-05"), info["last_sale_at"])


class TestOneCandidatePerToken(InspectCase):
    """Codex P1-1: one fixed restore-candidate.zip meant a second upload replaced the bytes the owner had read."""

    def test_the_candidate_file_carries_its_own_sha256(self):
        token = backup.archive_sha256(self.archive)
        path = backup.restore_candidate_path(self.tmp / "data", token)
        self.assertIn(token, path.name)
        self.assertNotEqual(path.name, backup.RESTORE_CANDIDATE_LEGACY)

    def test_a_candidate_nobody_restored_is_removed(self):
        folder = self.tmp / "data"
        folder.mkdir(exist_ok=True)
        legacy = folder / backup.RESTORE_CANDIDATE_LEGACY
        legacy.write_bytes(b"old")
        token = backup.archive_sha256(self.archive)
        fresh = backup.restore_candidate_path(folder, token)
        fresh.write_bytes(b"new")
        self.assertEqual(backup.clear_restore_candidates(folder), 2)
        self.assertFalse(legacy.exists() or fresh.exists())

    def test_a_fresh_candidate_survives_while_an_old_one_goes(self):
        folder = self.tmp / "data"
        folder.mkdir(exist_ok=True)
        old = backup.restore_candidate_path(folder, "a" * 64)
        old.write_bytes(b"old")
        os.utime(old, (0, 0))                       # read two hours ago, in another tab, and left
        fresh = backup.restore_candidate_path(folder, "b" * 64)
        fresh.write_bytes(b"new")
        self.assertEqual(backup.clear_restore_candidates(folder, keep_newer_than=3600), 1)
        self.assertFalse(old.exists())
        self.assertTrue(fresh.exists(), "the file another tab just read was thrown away")


class TestTwoInspectsAtOnce(InspectCase):
    """Codex P1 on v2: both requests wrote one part file, so one token could carry the other's bytes and the
    second read found no file at all."""

    def setUp(self):
        super().setUp()
        (self.tmp / "data").mkdir(exist_ok=True)
        self.s = replace(config.load(), upload_dir=self.up, data_dir=self.tmp / "data",
                         backup_dir=self.tmp / "bk")
        self.app = create_app(self.db, self.s)
        with self.db.transaction():                     # a second file with other bytes and the same shape
            self.db.execute("UPDATE items SET public_price=public_price+100")
        self.other = backup.create(self.db, self.up, self.tmp / "bk2", tag="manual")

    def client(self):
        c = TestClient(self.app, base_url="http://127.0.0.1:8000", raise_server_exceptions=False)
        c.post("/api/auth/login", json={"username": "owner", "password": OWNER_PW}, headers=H)
        return c

    def test_each_request_writes_its_own_part_file(self):
        a = backup.restore_upload_path(self.tmp / "data")
        b = backup.restore_upload_path(self.tmp / "data")
        self.assertNotEqual(a, b, "two requests would write the same part file")
        self.assertTrue(a.name.startswith(backup.RESTORE_CANDIDATE_PART))
        self.assertEqual(a.parent, self.tmp / "data")     # the move into the candidate stays a rename

    def test_two_inspects_at_once_never_take_each_other_s_bytes(self):
        """The interleaving Codex hit: the first request has not hashed yet when the second writes. The order is
        held with a barrier, so it is the same on every run."""
        real, lock = backup.archive_sha256, threading.Lock()
        first_in, second_in, order = threading.Event(), threading.Event(), []

        def held(archive):
            with lock:
                order.append(Path(archive).name)
                n = len(order)
            if n == 1:
                first_in.set()
                second_in.wait(10)          # the second request writes and hashes before this one does
            else:
                second_in.set()
            return real(archive)

        out = {}

        def post(key, payload):
            r = self.client().post("/api/backup/inspect", headers=H, files={"file": ("backup.zip", payload)})
            out[key] = (r.status_code, r.json() if r.status_code == 200 else r.text)

        with mock.patch.object(backup, "archive_sha256", held):
            a = threading.Thread(target=post, args=("a", self.archive.read_bytes()))
            a.start()
            self.assertTrue(first_in.wait(10), "the first inspect never reached its hash")
            b = threading.Thread(target=post, args=("b", self.other.read_bytes()))
            b.start()
            a.join(20)
            b.join(20)
        self.assertEqual({k: v[0] for k, v in out.items()}, {"a": 200, "b": 200}, out)
        ta, tb = out["a"][1]["token"], out["b"][1]["token"]
        self.assertNotEqual(ta, tb, "one token answered for the other file's bytes")
        self.assertEqual(ta, sha(self.archive))            # the token is the bytes that were sent
        self.assertEqual(tb, sha(self.other))
        for token in (ta, tb):                             # and each candidate holds exactly those bytes
            self.assertEqual(sha(backup.restore_candidate_path(self.tmp / "data", token)), token)
        self.assertEqual(list((self.tmp / "data").glob(backup.RESTORE_CANDIDATE_PART + "*")), [],
                         "a part file was left behind")

    def test_a_part_file_left_by_a_dead_request_is_cleared(self):
        folder = self.tmp / "data"
        stale = backup.restore_upload_path(folder)
        stale.write_bytes(b"half an upload")
        self.assertGreaterEqual(backup.clear_restore_candidates(folder), 1)
        self.assertFalse(stale.exists(), "a part file of a request that never finished stays on the disk")


class TestTheLastSaleIsACompletedOne(InspectCase):
    """Codex P2 on v2: with no completed sale the screen took the newest invoice of any status, so a draft or a
    voided invoice put a date on the screen as if the pharmacy had sold something that day."""

    def insert_sale(self, sid, status, created, completed=None, sale_no=9):
        branch = self.db.one("SELECT id FROM branches WHERE org_id=?", (self.ctx.org_id,))["id"]
        with self.db.transaction():
            self.db.execute("INSERT INTO sales (id, org_id, branch_id, sale_no, status, created_by, created_at,"
                            " completed_at) VALUES (?,?,?,?,?,?,?,?)",
                            (sid, self.ctx.org_id, branch, sale_no, status, self.ctx.user_id, created, completed))

    def test_a_draft_or_voided_invoice_is_not_a_last_sale(self):
        with self.db.transaction():
            self.db.execute("DELETE FROM sales")
        self.insert_sale("sale-draft", "draft", "2026-12-06T10:00:00Z")
        self.insert_sale("sale-void", "voided", "2026-12-06T11:00:00Z", sale_no=10)
        info = backup.inspect_file(backup.create(self.db, self.up, self.tmp / "bk-draft", tag="manual"))
        self.assertTrue(info["ok"], info["problems"])
        self.assertIsNone(info["last_sale_at"], "a date on the screen for a pharmacy that sold nothing")

    def test_a_completed_sale_wins_over_a_newer_draft(self):
        self.insert_sale("sale-draft", "draft", "2026-12-06T10:00:00Z")
        info = backup.inspect_file(backup.create(self.db, self.up, self.tmp / "bk-mixed", tag="manual"))
        self.assertTrue(info["last_sale_at"].startswith("2026-12-05"), info["last_sale_at"])


class TestTheTypedWordInEnglishMode(unittest.TestCase):
    """Codex P2: the English screen asked for «Restore» and the button only opened on the Arabic word."""

    @unittest.skipUnless(shutil.which("node"), "Node not available")
    def test_the_button_opens_on_the_word_the_screen_asks_for(self):
        js = (ROOT / "app" / "web" / "app.js").read_text(encoding="utf-8")
        start = js.index("const BK_WORDS")
        end = js.index("\n", js.index("const bkWordOk")) + 1
        script = js[start:end] + """
const cases = [["استرجاع", true], ["Restore", true], ["  restore ", true], ["RESTORE", true],
               ["", false], ["لا", false], ["restoree", false], ["استرجاع النسخة", false]];
console.log(JSON.stringify(cases.map(([v, want]) => [v, want, bkWordOk(v)])));
"""
        r = subprocess.run([shutil.which("node"), "-e", script], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr[-800:])
        for value, want, got in json.loads(r.stdout.strip().splitlines()[-1]):
            self.assertEqual(want, got, f"{value!r} -> {got}")


if __name__ == "__main__":
    unittest.main()
