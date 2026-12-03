"""Review d-security 6: signing out wrote no audit row, so the owner could not show when someone left."""
from tests.test_api import APICase, H


class TestLogoutAudit(APICase):
    def test_logout_is_in_the_audit_log_once(self):
        self.http_login()
        r = self.c.post("/api/auth/logout", headers=H)
        self.assertLess(r.status_code, 300, r.text)
        rows = self.db.all("SELECT entity_id FROM audit_log WHERE org_id=? AND action='auth.logout'", (self.ctx.org_id,))
        self.assertEqual([x["entity_id"] for x in rows], [self.ctx.user_id])
        self.c.post("/api/auth/logout", headers=H)                  # an ended session: nothing more
        self.assertEqual(len(self.db.all("SELECT 1 FROM audit_log WHERE action='auth.logout'")), 1)
