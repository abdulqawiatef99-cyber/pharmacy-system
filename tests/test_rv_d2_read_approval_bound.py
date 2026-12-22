"""Review d-security item 2: a supervisor's approval for a read (GET) is bound to the read the server refused.

Before: /api/approvals/check issued a read grant for any /api/* path, method and permission the screen
sent, with no server challenge: a misleading screen could show an innocent request and get a 90 s read
of the profit report or the audit log. Now a read, like a write (SEC-11), needs the challenge the server
gave when it refused that exact method + path for that permission. Synthetic data only.
"""
from starlette.testclient import TestClient

from app.core import approvals, people
from tests.test_api import APICase, H

PW = "Staff-Pass-2026"
AUDIT, MONEY = "/api/audit", "/api/money/accounts"          # audit.read / cash.see_expected


class ReadApprovalBound(APICase):
    def setUp(self):
        super().setUp()
        approvals.clear()
        people.set_pin(self.db, self.ctx, self.ctx.user_id, "9753")
        people.add_user(self.db, self.ctx, username="asst", full_name="مساعد", password=PW, role_code="assistant")
        self.a = TestClient(self.app)
        self.http_login("asst", PW, client=self.a)
        self.owner = self.ctx.user_id

    def check(self, **body):
        return self.a.post("/api/approvals/check", json={"method": "GET", **body},
                           headers={**H, "X-Approver": self.owner, "X-Approver-Pin": "9753"})

    def refusal(self, path):
        r = self.a.get(path, headers=H)
        self.assertEqual(r.status_code, 403, r.text)
        return r.json()["error"]["details"]

    def test_a_read_grant_without_a_server_challenge_is_refused(self):
        r = self.check(permission="audit.read", path=AUDIT)
        self.assertNotIn("token", r.json())
        self.assertEqual(r.json()["error"]["code"], "approval_intent_required")

    def test_the_challenge_of_one_read_gives_no_grant_for_another(self):
        shown = self.refusal(MONEY)                     # the approver is shown the money screen's read
        self.assertEqual(shown["permission"], "cash.see_expected")
        self.assertEqual(shown["summary"], {"method": "GET", "target": MONEY})
        for perm, path in (("audit.read", AUDIT), ("cash.see_expected", AUDIT), ("audit.read", MONEY)):
            r = self.check(permission=perm, path=path, challenge=shown["challenge"])
            self.assertNotIn("token", r.json(), (perm, path))
        r = self.check(permission="cash.see_expected", path=MONEY, method="POST", challenge=shown["challenge"])
        self.assertNotIn("token", r.json())

    def test_the_read_the_server_refused_is_approved_on_its_path_only(self):
        shown = self.refusal(AUDIT)
        r = self.check(permission=shown["permission"], path=AUDIT, challenge=shown["challenge"])
        self.assertIn("token", r.json(), r.text)
        hdr = {**H, "X-Approval": r.json()["token"]}
        self.assertEqual(self.a.get(AUDIT + "?from=2026-01-01&to=2026-01-02", headers=hdr).status_code, 200)
        self.assertEqual(self.a.get(MONEY, headers=hdr).json()["error"]["code"], "approval_mismatch")

    def test_a_challenge_belongs_to_the_session_that_was_refused(self):
        shown = self.refusal(AUDIT)
        other = TestClient(self.app)
        self.http_login("asst", PW, client=other)
        r = other.post("/api/approvals/check", json={"method": "GET", "permission": "audit.read", "path": AUDIT,
                                                     "challenge": shown["challenge"]},
                       headers={**H, "X-Approver": self.owner, "X-Approver-Pin": "9753"})
        self.assertNotIn("token", r.json())
