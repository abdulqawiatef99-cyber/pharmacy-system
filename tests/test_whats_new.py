"""«التحديث الجديد كنا عايزين ان هو يبقى دايما يقول ايه اللي تم» (the owner, 23/12/2026).

After an update the owner reads what it brought, once, and «البرنامج والنسخ الاحتياطي» keeps the last updates with their
dates and lines. While one waits, the badge is told to whoever presses it, and to someone whose quick PIN sign-in does not
carry that right, whose session gains nothing."""
import hashlib
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from starlette.testclient import TestClient

import manage
import release_bootstrap as releases
from app.core import people, whats_new
from tests.helpers import DBTestCase
from tests.test_api import APICase, H

STAFF_PW = "Cashier-Pass-2026"


class Pc:
    """The program's folder of one PC, as the installed launcher and the signed update leave it."""

    def __init__(self, data_dir: Path, installer: Path):
        self.data, self.home, self.installer = data_dir, releases.code_home(data_dir), installer
        self.write(installer, [])

    @staticmethod
    def write(root: Path, lines):
        (root / "docs").mkdir(parents=True, exist_ok=True)
        (root / "docs" / "CHANGES_AR.md").write_text(
            "# التغييرات\n\nسطر واحد لكل تغيير.\n\n" + "\n".join(f"- {x}" for x in ["أول سطر", *lines]) + "\n", encoding="utf-8")

    def update(self, name, lines, *, starts=True):
        """Select a release whose list is `lines`; `starts=False`: its first start fails and the old one comes back."""
        rid = hashlib.sha256(name.encode()).hexdigest()
        self.write(releases.release_path(self.home, rid), lines)
        before = releases.read_state(self.home)
        releases.log_event(self.home, step="select", ok=True, release=rid, needs_db=False)
        self.run(rid)
        if not starts:
            releases.log_event(self.home, step="rollback", ok=True, release=rid, database=False)
            releases.atomic_json(self.home / "active-release.json", before)
        return rid

    def run(self, rid):
        releases.atomic_json(self.home / "active-release.json",
                             {"protocol": 1, "active": {"id": rid}, "previous": None, "pending": False})

    def updates(self):
        return whats_new.updates(self.data, self.installer)


class TestTheLastUpdates(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pharm-news-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.pc = Pc(self.tmp / "data", self.tmp / "installer")

    def test_a_pc_that_was_never_updated_has_nothing_to_say(self):
        self.assertEqual(self.pc.updates(), [])

    def test_each_update_with_the_lines_the_release_before_it_did_not_have(self):
        a = self.pc.update("a", ["سطر أ"])
        b = self.pc.update("b", ["سطر أ", "سطر ب", "سطر ج"])
        c = self.pc.update("c", ["سطر أ", "سطر ب", "سطر ج"])
        got = self.pc.updates()
        self.assertEqual([(u["release"], u["lines"]) for u in got],
                         [(c, []), (b, ["سطر ب", "سطر ج"]), (a, ["سطر أ"])])
        self.assertTrue(all(u["at"] for u in got))

    def test_a_start_that_failed_is_no_update(self):
        a = self.pc.update("a", ["سطر أ"])
        self.pc.update("bad", ["سطر أ", "سطر ب"], starts=False)
        self.assertEqual([u["release"] for u in self.pc.updates()], [a])
        c = self.pc.update("c", ["سطر أ", "سطر ب", "سطر ج"])          # the next one brings both lines
        self.assertEqual(self.pc.updates()[0], {**self.pc.updates()[0], "release": c, "lines": ["سطر ب", "سطر ج"]})

    def test_a_release_taken_back_by_hand_is_not_shown(self):
        a = self.pc.update("a", ["سطر أ"])
        self.pc.update("b", ["سطر أ", "سطر ب"])
        self.pc.run(a)                                                # by a release that did not write the event yet
        self.assertEqual([u["release"] for u in self.pc.updates()], [a])

    def test_what_comes_after_a_going_back_by_hand_is_counted_from_the_release_he_went_back_to(self):
        a = self.pc.update("a", ["سطر أ"])
        b = self.pc.update("b", ["سطر أ", "سطر ب"])
        releases.atomic_json(self.pc.home / "active-release.json",
                             {"protocol": 1, "active": {"id": b}, "previous": {"id": a}, "pending": False})
        with mock.patch("app.core.smart_update.verify_selected_release"), mock.patch.object(releases, "verify_release"):
            manage.cmd_update(SimpleNamespace(rollback=True, from_zip=None, check=False), SimpleNamespace(data_dir=self.pc.data))
        self.assertEqual([u["release"] for u in self.pc.updates()], [a])
        c = self.pc.update("c", ["سطر أ", "سطر ب", "سطر ج"])
        self.assertEqual([(u["release"], u["lines"]) for u in self.pc.updates()], [(c, ["سطر ب", "سطر ج"]), (a, ["سطر أ"])])

    def test_a_list_that_is_gone_or_damaged_never_makes_every_line_look_new(self):
        a = self.pc.update("a", ["سطر أ"])
        self.pc.update("b", ["سطر أ", "سطر ب"])
        (releases.release_path(self.pc.home, a) / "docs" / "CHANGES_AR.md").write_bytes(b"\xff\xfe- \x00")
        self.assertEqual([u["lines"] for u in self.pc.updates()], [[], []])
        shutil.rmtree(releases.release_path(self.pc.home, a))
        self.assertEqual([u["lines"] for u in self.pc.updates()], [[], []])

    def test_only_the_last_ten_are_kept_on_the_page_and_a_broken_line_of_the_log_is_passed_over(self):
        for i in range(12):
            last = self.pc.update(f"r{i}", [f"سطر {n}" for n in range(i + 1)])
        with open(self.pc.home / "update-log.jsonl", "a", encoding="utf-8") as f:
            f.write("{half a line\n[]\n")
        got = self.pc.updates()
        self.assertEqual((len(got), got[0]["release"], got[0]["lines"]), (10, last, ["سطر 11"]))


class TestTheCard(DBTestCase):
    def setUp(self):
        super().setUp()
        self.pc = Pc(self.tmp / "data", self.tmp / "installer")
        uid = people.add_user(self.db, self.ctx, username="manager", full_name="مدير", password=STAFF_PW, role_code="manager")
        self.assertTrue(uid)
        self.manager = self.login("manager", STAFF_PW)

    def card(self, ctx=None):
        return whats_new.card(self.db, ctx or self.ctx, self.pc.data, self.pc.installer)

    def close(self, release, ctx=None):
        whats_new.close(self.db, ctx or self.ctx, self.pc.data, self.pc.installer, release)

    def test_once_for_each_person(self):
        self.assertEqual(self.card(), {})                             # no update yet, no card
        self.pc.update("a", ["سطر أ"])
        b = self.pc.update("b", ["سطر أ", "سطر ب"])
        self.assertEqual((self.card()["release"], self.card()["lines"]), (b, ["سطر ب"]))     # the first card: this update alone
        self.close(b)
        self.assertEqual(self.card(), {})
        self.assertEqual(self.card(self.manager)["lines"], ["سطر ب"])  # the manager reads his own
        self.pc.update("c", ["سطر أ", "سطر ب", "سطر ج"])
        d = self.pc.update("d", ["سطر أ", "سطر ب", "سطر ج", "سطر د"])
        self.assertEqual((self.card()["release"], self.card()["lines"]), (d, ["سطر ج", "سطر د"]))    # both he missed

    def test_an_update_with_no_line_for_him_shows_no_card(self):
        self.pc.update("a", ["سطر أ"])
        self.pc.update("b", ["سطر أ"])
        self.assertEqual(self.card(), {})

    def test_a_page_left_open_since_the_update_before_never_hides_the_new_lines(self):
        a = self.pc.update("a", ["سطر أ"])
        self.pc.update("b", ["سطر أ", "سطر ب"])
        self.close(a)
        self.assertEqual(self.card()["lines"], ["سطر ب"])
        self.close("0" * 64)                                          # one this PC never ran marks nothing
        self.assertEqual(self.card()["lines"], ["سطر ب"])


class TestWhoIsTold(APICase):
    """The badge's answer and the card through the API. The check of the channel itself is stood in for: no network."""

    def setUp(self):
        super().setUp()
        self.http_login()
        for name, value in (("app.core.updater.follow", "main"), ("app.core.update_sign.trusted_keys", [b"k"]),
                            ("app.core.smart_update.bootstrap_level", 2), ("app.core.smart_update.meets_version_floor", True),
                            ("app.core.smart_update.read_manifest",
                             {"channel": "main", "sha": "b" * 40, "python": "3.13", "migrations": [], "notes": ["سطر"]})):
            patch = mock.patch(name, return_value=value)
            patch.start()
            self.addCleanup(patch.stop)
        env = mock.patch.dict("os.environ", {"PHARM_TEST_OFFLINE_UPDATE": "0"})
        env.start()
        self.addCleanup(env.stop)

    def person(self, role, *, pin=None, grant=None):
        uid = people.add_user(self.db, self.ctx, username=role, full_name=role, password=STAFF_PW, role_code=role)
        if grant:
            people.set_exception(self.db, self.ctx, uid, grant, "grant")
        c = TestClient(self.app, client=("127.0.0.1", 50000))
        if pin:
            people.set_pin(self.db, self.ctx, uid, pin)
            r = c.post("/api/auth/pin", json={"user_id": uid, "pin": pin}, headers=H)
            self.assertEqual(r.status_code, 200, r.text)
        else:
            self.http_login(role, STAFF_PW, client=c)
        return c

    def told(self, client):
        a = client.get("/api/system/device-alert").json()
        return a.get("update"), a.get("update_by_password")

    def test_the_badge_is_told_to_whoever_presses_it(self):
        self.assertTrue(self.c.get("/api/system/update").json()["available"])       # the check has run
        self.assertEqual(self.told(self.c), (True, False))
        self.assertEqual(self.told(self.person("assistant")), (None, None))        # not his to press

    def test_a_pin_sign_in_is_told_to_come_back_with_the_password_and_gains_nothing(self):
        self.c.get("/api/system/update")
        c = self.person("pharmacist", pin="7391", grant="settings.manage")
        self.assertEqual(self.told(c), (True, True))
        self.assertNotIn("settings.manage", c.get("/api/me").json()["permissions"])
        self.assertEqual(c.get("/api/system/update").status_code, 403)
        self.assertEqual(c.post("/api/system/update", json={"action": "prepare"}, headers=H).status_code, 403)
        self.assertEqual(c.get("/api/system/whats-new").status_code, 403)

    def test_a_check_that_did_not_get_through_says_nothing_new(self):
        from app.core.updater import UpdateError
        with mock.patch("app.core.smart_update.read_manifest", side_effect=UpdateError("مفيش إنترنت")):
            self.assertFalse(self.c.get("/api/system/update").json()["available"])
            self.assertEqual(self.told(self.c), (None, False))                      # the badge stays as it was

    def test_nothing_is_known_before_the_first_check_and_nobody_waits_for_it(self):
        with mock.patch("app.api.app.threading.Thread") as thread:                  # the check in the background never ends
            self.assertEqual(self.c.get("/api/system/device-alert").json()["update"], None)
        thread.return_value.start.assert_called()

    def test_the_card_and_the_list_through_the_api(self):
        pc = Pc(self.tmp, self.tmp / "installer")
        pc.update("a", ["سطر أ"])
        b = pc.update("b", ["سطر أ", "سطر ب"])
        self.assertEqual(self.c.get("/api/system/whats-new").json()["lines"], ["سطر ب"])
        history = self.c.get("/api/system/update").json()["history"]
        self.assertEqual((history[0]["release"], history[0]["lines"], len(history)), (b, ["سطر ب"], 2))
        cashier = self.person("assistant")
        self.assertEqual(cashier.get("/api/system/whats-new").status_code, 403)
        self.assertEqual(cashier.post("/api/system/whats-new", json={"release": b}, headers=H).status_code, 403)
        manager = self.person("manager")
        self.assertEqual(self.c.post("/api/system/whats-new", json={"release": b}, headers=H).json(), {})
        self.assertEqual(self.c.get("/api/system/whats-new").json(), {})
        self.assertEqual(manager.get("/api/system/whats-new").json()["lines"], ["سطر ب"])


if __name__ == "__main__":
    unittest.main()
