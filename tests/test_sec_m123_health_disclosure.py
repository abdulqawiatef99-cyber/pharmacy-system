"""Review full-2026-12-04 M-123: /api/health needs no login and answered with the program version, the schema
version, the boot id and the web build to anyone on the LAN. It now answers a remote machine that is not
signed in with "ok" only; the launcher, the local scripts and a signed-in screen still get the detail."""
from starlette.testclient import TestClient

from tests.test_api import APICase

REMOTE = ("10.0.0.9", 50000)          # a phone on the pharmacy's network, not this PC
THIS_PC = ("127.0.0.1", 50000)


class TestHealthDoesNotDescribeTheBuildToAStranger(APICase):
    def remote(self):
        return TestClient(self.app, client=REMOTE)

    def test_a_remote_machine_without_a_login_is_told_only_that_the_program_is_up(self):
        r = self.remote().get("/api/health")
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertTrue(body["ok"])
        for leaked in ("version", "schema", "boot_id", "web"):
            self.assertNotIn(leaked, body)
        self.assertIn("app_window_only", body)      # the login screen reads this one on purpose

    def test_a_signed_in_screen_still_gets_the_build(self):
        c = self.remote()
        self.http_login(client=c)
        body = c.get("/api/health").json()
        self.assertTrue(body["version"] and body["schema"] and "web" in body)

    def test_this_pc_still_gets_the_build_without_a_login(self):
        body = TestClient(self.app, client=THIS_PC).get("/api/health").json()
        self.assertTrue(body["ok"] and body["version"] and body["schema"])
