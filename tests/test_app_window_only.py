"""The program opens in its own window on the pharmacy PCs, never in a browser tab (owner 04/12/2026: «امنعه ع
الكومبيوتر»); a phone on the pharmacy Wi-Fi is never blocked, and a tab is never a dead end. Synthetic data only."""
import os
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from starlette.testclient import TestClient

from app import config
from app.api.app import create_app
from app.core import app_window
from app.purchasing.service import Purchasing
from tests.helpers import OWNER_PW
from tests.test_cashier_v2 import V2

H = {"X-Requested-With": "pharm"}
JS = (Path(__file__).resolve().parents[1] / "app" / "web" / "app.js").read_text(encoding="utf-8")


class TestTheSwitch(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.d = Path(tempfile.mkdtemp())

    def test_a_real_install_blocks_tabs_by_default(self):
        self.assertTrue(app_window.only(self.d, launched=True))

    def test_a_test_or_developer_server_never_blocks(self):
        self.assertFalse(app_window.only(self.d, launched=False))
        with mock.patch.dict(os.environ, {"PHARM_LAUNCHER": ""}):
            self.assertFalse(app_window.only(self.d))

    def test_the_owner_can_turn_it_off(self):
        app_window.set_only(self.d, False)
        self.assertFalse(app_window.only(self.d, launched=True))
        app_window.set_only(self.d, True)
        self.assertTrue(app_window.only(self.d, launched=True))

    def test_a_broken_file_keeps_the_default(self):
        (self.d / "app_window.json").write_text("{not json", encoding="utf-8")
        self.assertTrue(app_window.only(self.d, launched=True))

    def test_the_window_is_the_launchers_own(self):
        calls = []
        out = app_window.open_window(self.d / "data", "http://127.0.0.1:8000/", exe="C:/edge.exe",
                                     popen=lambda cmd, **kw: calls.append(cmd))
        self.assertEqual(out, {"ok": True})
        self.assertEqual(calls[0][:2], ["C:/edge.exe", "--app=http://127.0.0.1:8000/"])
        self.assertIn(f"--user-data-dir={self.d / 'app-window'}", calls[0])

    def test_no_browser_says_so_and_never_raises(self):
        with mock.patch.object(app_window, "browser", return_value=None):
            self.assertEqual(app_window.open_window(self.d, "http://x/")["ok"], False)

        def boom(*a, **k):
            raise OSError("cannot start")
        self.assertEqual(app_window.open_window(self.d, "http://x/", exe="e", popen=boom), {"ok": False, "reason": "failed"})


class TestTheRoutes(V2):
    def setUp(self):
        super().setUp()
        st = replace(config.load(), upload_dir=self.tmp / "up", anthropic_api_key=None, data_dir=self.tmp,
                     backup_dir=self.tmp / "backups")
        self.c = TestClient(create_app(self.db, st, Purchasing(self.db, st)))

    def test_health_tells_the_screen(self):
        with mock.patch.dict(os.environ, {"PHARM_LAUNCHER": "1"}):
            self.assertIs(self.c.get("/api/health").json()["app_window_only"], True)
        with mock.patch.dict(os.environ, {"PHARM_LAUNCHER": ""}):
            self.assertIs(self.c.get("/api/health").json()["app_window_only"], False)

    def test_open_window_needs_the_programs_screen(self):
        self.assertEqual(self.c.post("/api/system/open-window").status_code, 403)
        self.assertEqual(self.c.post("/api/system/open-window", content=b"{}",
                                     headers={"Content-Type": "application/json"}).status_code, 403)

    def test_open_window_from_this_pc(self):
        with mock.patch.dict(os.environ, {"PHARM_LAUNCHER": "1"}), \
                mock.patch.object(app_window, "open_window", return_value={"ok": True}) as ow:
            r = self.c.post("/api/system/open-window", json={}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(ow.called)

    def test_a_test_server_never_starts_a_window(self):
        with mock.patch.dict(os.environ, {"PHARM_LAUNCHER": ""}), \
                mock.patch.object(app_window, "open_window") as ow:
            r = self.c.post("/api/system/open-window", json={}, headers=H)
        self.assertEqual(r.status_code, 503)
        self.assertFalse(ow.called)

    def test_the_setting_is_the_owners(self):
        self.assertEqual(self.c.get("/api/system/app-window", headers=H).status_code, 401)
        self.c.post("/api/auth/login", json={"username": "owner", "password": OWNER_PW}, headers=H)
        with mock.patch.dict(os.environ, {"PHARM_LAUNCHER": "1"}):
            self.assertIs(self.c.get("/api/system/app-window", headers=H).json()["only"], True)
            r = self.c.put("/api/system/app-window", json={"only": False}, headers={**H, "Idempotency-Key": "aw-1"})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertIs(r.json()["only"], False)
            self.assertIs(self.c.get("/api/health").json()["app_window_only"], False)
        self.assertTrue(self.db.one("SELECT 1 FROM audit_log WHERE action='system.app_window'"))


class TestTheScreen(unittest.TestCase):
    def test_only_a_tab_on_this_pc_is_blocked(self):
        self.assertIn('const IS_THIS_PC = ["127.0.0.1", "localhost", "[::1]"].includes(location.hostname);', JS)
        self.assertIn('matchMedia("(display-mode: browser)")', JS)          # the --app window is «standalone»
        self.assertIn("if (IS_THIS_PC && IN_A_TAB) {", JS)

    def test_no_screen_behind_a_blocked_tab(self):
        at = JS.index("async function route() {")
        self.assertIn("if (TAB_BLOCKED) return;", JS[at:at + 120])

    def test_never_a_dead_end(self):
        at = JS.index("function tabBlocked() {")
        body = JS[at:at + 2200]
        self.assertIn("TAB_BLOCKED = false;", body)                         # the window failed: the tab works
        self.assertIn("catch { /* no answer: never block on a guess */ }", JS)
