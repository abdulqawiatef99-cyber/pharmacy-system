"""A row the counter adds to the log screen must obey the filters the log query obeyed, carry the log's own time
shape, and say where its number came from. Synthetic data only."""
from datetime import date

from app.core import audit, login_attempts
from tests.helpers import DBTestCase
from app.core.clock import local_today


class ScreenRows(DBTestCase):
    def setUp(self):
        super().setUp()
        self.today = local_today().isoformat()
        # one refused attempt: no audit row exists for it, so the only trace is the counter
        login_attempts.bump(self.db, "10.0.0.44", "owner", self.ctx.org_id, "refused")

    def rows(self, **kw):
        return [r for r in audit.listing(self.db, self.ctx, self.today, self.today, **kw)["rows"]
                if r["action"] == "auth.login_failed"]

    def test_a_counter_row_is_hidden_by_a_group_filter_it_does_not_belong_to(self):
        self.assertEqual(self.rows(group="stock"), [])
        self.assertEqual(len(self.rows(group="auth")), 1)

    def test_a_counter_row_is_hidden_by_a_user_filter(self):
        self.assertEqual(self.rows(user_id=self.ctx.user_id), [])

    def test_a_counter_row_carries_the_logs_own_time_shape(self):
        row = self.rows()[0]
        self.assertRegex(row["at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:00\.000Z$", row["at"])

    def test_the_row_says_whether_its_number_came_from_the_log_or_the_counter(self):
        self.assertEqual(self.rows()[0]["attempts_from"], "counter")
