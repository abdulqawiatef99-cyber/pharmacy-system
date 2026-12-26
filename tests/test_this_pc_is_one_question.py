"""«Is it this PC itself?» is one question, `own_pc`, wherever the program asks it (26/12/2026): the peer's address and that nothing stood in
between. Nine places asked for the address alone. Synthetic data."""
import re
import unittest
from pathlib import Path

from tests.helpers import OWNER_PW
from tests.test_api import APICase, H

BETWEEN = {**H, "X-Forwarded-For": "192.0.2.2"}


class TestThisPcIsOneQuestion(APICase):
    def both(self, method, path, **kw):
        """(status, code) asked from this PC, and asked with something in between."""
        out = []
        for headers in (H, BETWEEN):
            r = self.c.request(method, path, headers=headers, **kw)
            body = r.json()
            out.append((r.status_code, (body.get("error") or {}).get("code") if isinstance(body.get("error"), dict) else body.get("reason") or body.get("detail")))
        return out

    def test_before_anybody_signs_in(self):
        self.assertEqual(self.both("POST", "/api/setup", json={}), [(409, "already_setup"), (403, "forbidden")])
        self.assertEqual(self.both("POST", "/api/setup/restore"), [(409, "already_setup"), (403, "forbidden")])
        self.assertEqual(self.both("GET", "/api/auth/quick-users"), [(200, None), (403, "local_only")])
        self.assertEqual(self.both("POST", "/api/auth/pin", json={"user_id": "x", "pin": "1"}), [(401, "invalid_pin"), (403, "local_only")])
        self.assertEqual(self.both("POST", "/api/system/open-window", json={}), [(503, "not_installed"), (403, "not_local")])
        self.assertEqual([r.json()["detail"] for r in (self.c.post("/api/system/keyboard-layout", json={"lang": "xx"}, headers=h) for h in (H, BETWEEN))][1], "not_local")

    def test_after_the_owner_signed_in(self):
        self.http_login()
        self.assertEqual(self.both("GET", "/api/estock/move"), [(200, None), (403, "local_only")])
        self.assertEqual(self.both("POST", "/api/backup/inspect"), [(422, "validation_failed"), (403, "forbidden")])
        self.assertEqual(self.both("GET", "/api/backup/restore-result"), [(200, None), (403, "forbidden")])

    def test_an_attendance_says_where_it_was_written(self):
        self.http_login()
        for headers, action in ((H, "in"), (H, "out"), (BETWEEN, "in")):
            r = self.c.post("/api/attendance", json={"action": action}, headers=headers)
            self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual([r["source"] for r in self.db.all("SELECT source FROM attendance ORDER BY rowid")], ["pc", "phone"])

    def test_a_password_is_still_asked_for_and_enough(self):
        r = self.c.post("/api/auth/login", json={"username": "owner", "password": OWNER_PW}, headers=BETWEEN)
        self.assertEqual(r.status_code, 200, r.text)

    def test_no_place_compares_the_address_by_itself(self):
        source = (Path(__file__).resolve().parent.parent / "app/api/app.py").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"client_ip\(req\)\s*(?:not\s+in|in|==|!=)[^\n]*", source), [])


if __name__ == "__main__":
    unittest.main()
