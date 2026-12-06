"""d-security 3: every signed-in person can change their own password from the account screen
(POST /api/me/password), not only users who manage users. Synthetic data only."""
from starlette.testclient import TestClient

from app.core import people, security
from tests.helpers import OWNER_PW
from tests.test_api import APICase, H

NEW = "New-Owner-Pass-1"


class TestMyPassword(APICase):
    def setUp(self):
        super().setUp()
        self.http_login()

    def _hash(self, uid):
        return self.db.one("SELECT password_hash FROM users WHERE id=?", (uid,))["password_hash"]

    def test_changes_the_password_and_keeps_this_device_only(self):
        other = TestClient(self.app)
        self.http_login(client=other)
        r = self.c.post("/api/me/password", json={"current_password": OWNER_PW, "password": NEW}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(security.verify_password(NEW, self._hash(self.ctx.user_id)))
        self.assertEqual(self.c.get("/api/me", headers=H).status_code, 200)
        self.assertEqual(other.get("/api/me", headers=H).status_code, 401)
        n = self.db.one("SELECT count(*) n FROM audit_log WHERE action='user.password_change'")["n"]
        self.assertEqual(n, 1)
        fresh = TestClient(self.app)
        self.assertEqual(fresh.post("/api/auth/login", json={"username": "owner", "password": NEW},
                                    headers=H).status_code, 200)

    def test_wrong_current_password_changes_nothing(self):
        before = self._hash(self.ctx.user_id)
        r = self.c.post("/api/me/password", json={"current_password": "nope", "password": NEW}, headers=H)
        self.assertEqual(r.status_code, 422, r.text)
        self.assertEqual(self._hash(self.ctx.user_id), before)

    def test_weak_new_password_is_refused(self):
        r = self.c.post("/api/me/password", json={"current_password": OWNER_PW, "password": "123"}, headers=H)
        self.assertEqual(r.status_code, 422, r.text)
        self.assertTrue(security.verify_password(OWNER_PW, self._hash(self.ctx.user_id)))

    def test_guessing_is_limited(self):
        for i in range(5):
            self.c.post("/api/me/password", json={"current_password": f"w{i}", "password": NEW}, headers=H)
        r = self.c.post("/api/me/password", json={"current_password": OWNER_PW, "password": NEW}, headers=H)
        self.assertEqual(r.status_code, 429, r.text)

    def test_a_user_without_user_management_can_change_their_own(self):
        PW = "Staff-Pass-2026"
        people.add_user(self.db, self.ctx, username="asst", full_name="مساعد", password=PW, role_code="assistant")
        a = TestClient(self.app)
        self.http_login("asst", PW, client=a)
        r = a.post("/api/me/password", json={"current_password": PW, "password": "Staff-Pass-2027"}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(a.get("/api/me", headers=H).status_code, 200)

    def test_requires_login(self):
        self.assertEqual(TestClient(self.app).post("/api/me/password", json={}, headers=H).status_code, 401)
