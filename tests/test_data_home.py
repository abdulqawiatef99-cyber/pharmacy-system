"""SA-01 phase 1 (full review 15/12/2026): «جهاز بيانات الصيدلية».

Every installed copy runs its own server on its own data. The owner records the main PC as the pharmacy's
data PC; any server with another name then tells every signed-in person, the cashier included, that a sale
there does not reach the main PC. A backup says which PC wrote it (SA-05) and the restore screen names
another PC. Nothing here refuses a sale (that is phase 2, a separate item).
"""
import dataclasses
import json
import time
import unittest
from pathlib import Path
from unittest import mock

from starlette.testclient import TestClient

from app.core import backup, data_home, people
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import H, APICase

STAFF_PW = "Cashier-Pass-2026"
MAIN, OTHER = "DESKTOP-MAIN", "DESKTOP-SUB"


def on_pc(name):
    return mock.patch("app.core.data_home.socket.gethostname", return_value=name)


class DataHomeCase(APICase):
    def cashier(self):
        people.add_user(self.db, self.ctx, username="cashier", full_name="كاشير", password=STAFF_PW,
                        role_code="assistant")
        c = TestClient(self.app)
        self.http_login("cashier", STAFF_PW, client=c)
        return c

    def confirm(self, client=None, password=OWNER_PW):
        return (client or self.c).post("/api/system/data-home", json={"password": password}, headers=H)


class TestDataHome(DataHomeCase):
    def test_nothing_is_recorded_by_itself_and_staff_see_nothing_before_the_owner(self):
        self.http_login()
        with on_pc(MAIN):
            d = self.c.get("/api/system/device-alert").json()
            self.assertTrue(d["unset"])
            self.assertFalse(d["other_pc"])
            self.assertTrue(d["can_set"])                       # the owner is asked to record it
            c = self.cashier()
            s = c.get("/api/system/device-alert").json()
            self.assertFalse(s["other_pc"])
            self.assertFalse(s["can_set"])                      # the cashier is not asked anything
        self.assertIsNone(data_home.get(self.db, self.ctx.org_id))

    def test_banner_when_server_is_not_data_home(self):
        self.http_login()
        with on_pc(MAIN):
            r = self.confirm()
            self.assertEqual(r.status_code, 200, r.text)
            self.assertFalse(r.json()["other_pc"])
            self.assertEqual(r.json()["home"], MAIN)
        c = self.cashier()
        with on_pc(OTHER):                                       # the same data opened on another PC
            d = c.get("/api/system/device-alert").json()
        self.assertTrue(d["other_pc"])
        self.assertEqual((d["home"], d["this_pc"]), (MAIN, OTHER))
        with on_pc(MAIN.lower()):                                # Windows names are not case sensitive
            self.assertFalse(c.get("/api/system/device-alert").json()["other_pc"])

    def test_confirm_needs_the_owner_his_password_and_this_pc(self):
        self.http_login()
        with on_pc(MAIN):
            r = self.confirm(password="wrong-password")
            self.assertEqual(r.status_code, 422, r.text)
            self.assertIsNone(data_home.get(self.db, self.ctx.org_id))
            r = self.c.post("/api/system/data-home", json={"password": OWNER_PW})      # no own-screen header
            self.assertIn(r.status_code, (401, 403), r.text)
            c = self.cashier()
            r = self.confirm(client=c, password=STAFF_PW)
            self.assertEqual(r.status_code, 403, r.text)
            self.assertEqual(r.json()["error"]["code"], "data_home_owner_only")
            self.assertIsNone(data_home.get(self.db, self.ctx.org_id))

            async def from_another_pc(scope, receive, send):
                if scope["type"] == "http":
                    scope = dict(scope, client=("192.168.1.50", 51515))
                await self.app(scope, receive, send)
            lan = TestClient(from_another_pc, base_url="http://127.0.0.1:8000")
            self.http_login(client=lan)
            r = self.confirm(client=lan)
            self.assertEqual(r.status_code, 403, r.text)
            self.assertEqual(r.json()["error"]["code"], "data_home_local_only")
            self.assertIsNone(data_home.get(self.db, self.ctx.org_id))

    def test_a_pc_whose_name_cannot_be_read_is_not_called_another_pc(self):
        self.http_login()
        with on_pc(MAIN):
            self.assertEqual(self.confirm().status_code, 200)
        with on_pc(""):
            d = self.c.get("/api/system/device-alert").json()
            self.assertFalse(d["other_pc"], d)
            r = self.confirm()                                    # and nothing empty is ever recorded
            self.assertEqual(r.status_code, 422, r.text)
        self.assertEqual(data_home.get(self.db, self.ctx.org_id)["name"], MAIN)

    def test_the_old_line_comes_from_the_owner_check_and_never_waits_on_the_network(self):
        self.http_login()
        c = self.cashier()
        with mock.patch("app.core.updater.follow", side_effect=AssertionError("network")) as net, \
                mock.patch.dict("os.environ", {"PHARM_TEST_OFFLINE_UPDATE": "1"}):
            d = c.get("/api/system/device-alert").json()
            net.assert_not_called()
        self.assertFalse(d["outdated"])
        # a release has been waiting for 8 days (as the owner's check left it)
        (self.tmp / data_home.SEEN_FILE).write_text(json.dumps({"at": time.time() - 8 * 86400}), encoding="utf-8")
        st = c.get("/api/system/update")                          # a cashier cannot run the owner's check
        self.assertEqual(st.status_code, 403)
        self.c.get("/api/system/update")                          # the owner's screen fills the cache (offline here)
        d = c.get("/api/system/device-alert").json()
        # offline here = a check that never reached the channel: the 8 days already counted stay (review round 2)
        self.assertTrue(d["outdated"], d)
        self.assertEqual(d["outdated_days"], 8)
        self.assertTrue((self.tmp / data_home.SEEN_FILE).exists())

    def test_moving_the_data_pc_is_audited_with_the_old_name(self):
        self.http_login()
        with on_pc(MAIN):
            self.assertEqual(self.confirm().status_code, 200)
        with on_pc("DESKTOP-NEW"):                               # a new PC after a disk failure
            r = self.confirm()
            self.assertEqual(r.status_code, 200, r.text)
            self.assertFalse(r.json()["other_pc"])
        rows = self.db.all("SELECT before_json, after_json FROM audit_log WHERE action='system.data_home' ORDER BY seq")
        self.assertEqual(len(rows), 2)
        self.assertEqual(json.loads(rows[1]["before_json"]), {"name": MAIN})
        self.assertEqual(json.loads(rows[1]["after_json"]), {"name": "DESKTOP-NEW"})

    def test_a_pin_session_cannot_record_it(self):
        ctx = dataclasses.replace(self.ctx, auth_method="pin")
        with on_pc(MAIN):
            with self.assertRaises(Exception) as e:
                data_home.confirm(self.db, ctx)
        self.assertEqual(getattr(e.exception, "code", None), "pin_session_limited")
        self.assertIsNone(data_home.get(self.db, self.ctx.org_id))


class TestOutdated(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.dir = Path(tempfile.mkdtemp(prefix="pharm-outdated-"))

    def tearDown(self):
        import shutil
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_a_release_waiting_a_week_marks_the_program_old(self):
        now = time.time()
        self.assertEqual(data_home.outdated_days(self.dir, True, now), 0)               # first seen now
        self.assertEqual(data_home.outdated_days(self.dir, True, now + 6 * 86400), 6)
        # newer releases keep coming out while this PC stays behind: the count does not start again (review)
        self.assertEqual(data_home.outdated_days(self.dir, True, now + 8 * 86400), 8)
        self.assertEqual(data_home.outdated_days(self.dir, False, now + 9 * 86400), 0)   # updated: cleared
        self.assertEqual(data_home.outdated_days(self.dir, True, now + 10 * 86400), 0)   # a new wait starts
        self.assertEqual(data_home.outdated_days(self.dir, True, now + 17 * 86400), 7)

    def test_a_failed_check_keeps_the_days_already_counted(self):
        now = time.time()
        data_home.outdated_days(self.dir, True, now)
        self.assertEqual(data_home.outdated_days(self.dir, False, now + 6 * 86400, known=False), 6)  # line down
        self.assertEqual(data_home.outdated_days(self.dir, True, now + 7 * 86400), 7)                # back: still 7
        self.assertEqual(data_home.outdated_days(self.dir, False, now + 8 * 86400, known=True), 0)   # really updated
        self.assertEqual(data_home.outdated_days(self.dir, False, now + 9 * 86400, known=False), 0)  # nothing counted

    def test_an_unwritable_folder_never_says_old(self):
        missing = self.dir / "no" / "such"
        self.assertEqual(data_home.outdated_days(missing, True, time.time() + 99 * 86400), 0)


class TestBackupNamesItsPC(DataHomeCase):
    def test_restore_preview_names_the_other_device(self):
        with on_pc(OTHER):
            archive = backup.create(self.db, self.s.upload_dir, self.s.backup_dir, tag="manual")
        with zipfile_manifest(archive) as m:
            self.assertEqual(m["device"], OTHER)
        with on_pc(MAIN):
            info = backup.inspect_file(archive)
        self.assertTrue(info["ok"], info)                       # told, never refused
        self.assertEqual(info["other_device"], OTHER)
        with on_pc(OTHER.lower()):
            self.assertIsNone(backup.inspect_file(archive)["other_device"])

    def test_an_old_backup_without_a_name_says_nothing(self):
        with on_pc(""):
            archive = backup.create(self.db, self.s.upload_dir, self.s.backup_dir, tag="manual")
        with on_pc(MAIN):
            info = backup.inspect_file(archive)
        self.assertTrue(info["ok"], info)
        self.assertIsNone(info["device"])
        self.assertIsNone(info["other_device"])


SCRIPT_LINE = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.goto(base + '/#/home');
  const out = {};
  try { await p.waitForSelector('#deviceAlert:not([hidden])', { timeout: 8000 }); out.shown = true; }
  catch { out.shown = false; }
  out.text = await p.locator('#deviceAlert').innerText().catch(() => '');
  await b.close();
  console.log(JSON.stringify(out));
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestTheLineOnScreen(DataHomeCase):
    def test_an_assistant_on_another_pc_sees_the_red_line(self):
        with on_pc(MAIN):
            data_home.confirm(self.db, self.ctx)
        people.add_user(self.db, self.ctx, username="cashier", full_name="كاشير", password=STAFF_PW,
                        role_code="assistant")
        with on_pc(OTHER):
            out = run_node(self, SCRIPT_LINE, "cashier", STAFF_PW)
        self.assertTrue(out["shown"], out)
        self.assertIn("مش جهاز بيانات الصيدلية", out["text"])
        self.assertIn(OTHER, out["text"])
        self.assertIn(MAIN, out["text"])

    def test_no_line_before_the_owner_records_it(self):
        with on_pc(MAIN):
            out = run_node(self, SCRIPT_LINE, "owner", OWNER_PW)
        self.assertFalse(out["shown"], out)                     # asked on the system screen only

    def test_no_line_on_the_data_pc_itself(self):
        with on_pc(MAIN):
            data_home.confirm(self.db, self.ctx)
            out = run_node(self, SCRIPT_LINE, "owner", OWNER_PW)
        self.assertFalse(out["shown"], out)


class zipfile_manifest:
    def __init__(self, path):
        import zipfile
        self.z = zipfile.ZipFile(path)

    def __enter__(self):
        return json.loads(self.z.read("manifest.json"))

    def __exit__(self, *a):
        self.z.close()


if __name__ == "__main__":
    unittest.main()
