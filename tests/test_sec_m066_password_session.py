"""M-066 (review full-2026-12-04): changing your own password signs out every other device, not the one you are
standing at; the next click used to read «انتهت الجلسة» as if it were a fault."""
from starlette.testclient import TestClient

from tests.helpers import OWNER_PW
from tests.test_api import APICase, H


class TestPasswordChangeKeepsThisDevice(APICase):
    def test_the_device_that_changed_the_password_stays_signed_in(self):
        self.http_login()
        uid = self.c.get("/api/me", headers=H).json()["user"]["id"]
        other = TestClient(self.app)
        self.http_login(client=other)                                  # the same person on another device
        r = self.c.post(f"/api/users/{uid}/password",
                        json={"password": "New-Owner-Pass-1", "current_password": OWNER_PW}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.c.get("/api/me", headers=H).status_code, 200)     # this device: still in
        self.assertEqual(other.get("/api/me", headers=H).status_code, 401)      # every other one: out
