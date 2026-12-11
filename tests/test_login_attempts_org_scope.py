"""The sign-in counter is one pharmacy's business (SD-04b): an attempt on one pharmacy's account must not appear on
another pharmacy's log, and an attempt on a name that belongs to no pharmacy appears on no screen. Two pharmacies
in one database is what `accounts.login` already supports (it asks which one when a user belongs to more than
one). Synthetic data only."""
from datetime import date

from app.core import audit, login_attempts
from tests.helpers import DBTestCase
from app.core.clock import local_today


def failures(listing: dict) -> list[dict]:
    return [r for r in listing["rows"] if r["action"] == "auth.login_failed"]


class OrgScope(DBTestCase):
    def setUp(self):
        super().setUp()
        org_b, self.ctx_b = self.second_tenant()
        self.org_b = org_b["org_id"] if isinstance(org_b, dict) else org_b
        self.today = local_today().isoformat()

    def test_one_pharmacys_refusal_is_not_on_another_pharmacys_screen(self):
        login_attempts.bump(self.db, "10.0.0.44", "owner", self.ctx.org_id, "refused")
        self.assertEqual(failures(audit.listing(self.db, self.ctx_b, self.today, self.today)), [])
        rows = failures(audit.listing(self.db, self.ctx, self.today, self.today))
        self.assertEqual(len(rows), 1, rows)
        self.assertEqual((rows[0]["attempts"], rows[0]["refused"]), (0, 1))
        self.assertEqual(rows[0]["account"], "owner")

    def test_an_attempt_on_no_pharmacys_account_is_on_no_screen(self):
        login_attempts.bump(self.db, "10.0.0.45", "ghost", None, "refused")
        self.assertEqual(failures(audit.listing(self.db, self.ctx, self.today, self.today)), [])
        self.assertEqual(failures(audit.listing(self.db, self.ctx_b, self.today, self.today)), [])

    def test_org_for_answers_only_for_an_account_that_belongs_to_one_pharmacy(self):
        self.assertEqual(login_attempts.org_for(self.db, "owner"), self.ctx.org_id)
        self.assertIsNone(login_attempts.org_for(self.db, "nobody"))
        # one username in two pharmacies: it belongs to two, so the counter files it under none (no guessing)
        role_b = self.db.one("SELECT id FROM roles WHERE org_id = ? LIMIT 1", (self.org_b,))["id"]
        with self.db.transaction():
            self.db.execute("INSERT INTO memberships (id, user_id, org_id, role_id) VALUES (?,?,?,?)",
                            ("m-scope-test", self.ctx.user_id, self.org_b, role_b))
        self.assertIsNone(login_attempts.org_for(self.db, "owner"))
