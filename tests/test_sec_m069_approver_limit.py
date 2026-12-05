"""M-069 (review full-2026-12-04): the approval PIN's attempt budget belongs to the PIN (the approver), not to the
cashier asking, so a second cashier account cannot start again from zero against the same manager's PIN."""
from starlette.testclient import TestClient

from app.core import people
from tests.test_api import APICase, H

PW = "Staff-Pass-2026"
WRONG = {"permission": "items.price", "path": "/api/items/x", "method": "POST", "challenge": "x"}


class TestApproverBudget(APICase):
    def setUp(self):
        super().setUp()
        self.http_login()
        uid = people.add_user(self.db, self.ctx, username="mgr", full_name="Manager", password=PW,
                              role_code="manager", pin="4826")
        self.mgr = uid["id"] if isinstance(uid, dict) else uid
        for name in ("cash1", "cash2"):
            people.add_user(self.db, self.ctx, username=name, full_name=name, password=PW, role_code="assistant")

    def _as(self, username):
        c = TestClient(self.app)
        self.http_login(username=username, password=PW, client=c)
        return c

    def _try(self, client, pin):
        return client.post("/api/approvals/check", json=WRONG,
                           headers={**H, "X-Approver": self.mgr, "X-Approver-Pin": pin})

    def test_a_second_cashier_cannot_guess_the_same_pin_from_zero(self):
        cash1 = self._as("cash1")
        for _ in range(20):
            self._try(cash1, "0000")
        r = self._try(self._as("cash2"), "4826")           # the right PIN, another cashier account
        self.assertEqual(r.status_code, 429, r.text)
        self.assertEqual(r.json()["error"]["code"], "rate_limited")
