"""Review a-money 1, soft form: a shift whose opening balance differs from the float the last shift of the drawer
left still opens. The gap is audited, the owner gets a notification and the screen is told to warn. Nothing is
refused, no new permission and no required field. Synthetic data only."""
import json

from app.core import people
from app.sales.cash import CashDrawer
from tests.test_api import APICase, H
from tests.test_cashier_acceptance import Base

PW = "Staff-Pass-2026"


class TestOpeningFloat(Base):
    def setUp(self):
        super().setUp()
        people.add_user(self.db, self.ctx, username="asst", full_name="A", password=PW, role_code="assistant")
        self.asst = self.login("asst", PW)

    def _close_a_shift_leaving(self, left=5000):
        self.cd.open(self.ctx, left)                    # the first shift: nothing to compare with
        # a5291c3 (#677) needs a written reason when a close leaves less than the owner's float target
        self.cd.close(self.ctx, left, float_left=left, note="فكة أقل من المستهدف — تجربة", float_ack=True)

    def _after(self, sid):
        row = self.db.one("SELECT after_json FROM audit_log WHERE action='cash.shift_open' AND entity_id=?", (sid,))
        return json.loads(row["after_json"])

    def test_the_last_float_is_not_read_without_the_right_to_open_a_shift(self):
        # Codex P1 on #691: the service method checks the right itself, not only the route that calls open()
        from dataclasses import replace
        from app.core.errors import Forbidden
        self._close_a_shift_leaving(5000)
        no_right = replace(self.ctx, role_code="viewer", permissions=frozenset(p for p in self.ctx.permissions
                                                                                if p != "sales.create"))
        with self.assertRaises(Forbidden):
            self.cd.opening_warning(no_right, 4000)

    def test_a_drawer_with_no_closed_shift_has_nothing_to_compare(self):
        self.assertIsNone(self.cd.opening_warning(self.ctx, 12345))

    def test_the_float_left_opens_with_no_warning(self):
        self._close_a_shift_leaving()
        sid = self.cd.open(self.asst, 5000)
        self.assertEqual({"opening_cash": 5000}, self._after(sid))
        self.assertEqual(0, self.db.one("SELECT count(*) n FROM notifications WHERE kind='cash.opening_difference'")["n"])

    def test_another_figure_opens_with_the_gap_audited_and_the_owner_told(self):
        self._close_a_shift_leaving()
        self.assertEqual({"float_left": 5000, "opening_cash": 99999, "difference": 94999},
                         self.cd.opening_warning(self.asst, 99999))
        sid = self.cd.open(self.asst, 99999)             # no reason, no extra permission, no 422: the shift opens
        self.assertEqual({"opening_cash": 99999, "float_left": 5000, "difference": 94999}, self._after(sid))
        self.assertEqual("open", self.db.one("SELECT status FROM cash_shifts WHERE id=?", (sid,))["status"])
        n = self.db.one("SELECT severity, entity_id, title, body FROM notifications WHERE kind='cash.opening_difference'")
        self.assertEqual("warning", n["severity"])
        self.assertEqual(sid, n["entity_id"])
        self.assertIn("949.99", n["title"])              # the gap the owner is told about, in pounds
        self.assertIn("50.00", n["body"])                # the float the drawer was left with


class TestOpeningFloatScreen(APICase):
    def _close_a_shift_leaving(self, left=5000):
        cd = CashDrawer(self.db)
        cd.open(self.ctx, left)
        cd.close(self.ctx, left, float_left=left, note="فكة أقل من المستهدف — تجربة", float_ack=True)

    def test_the_open_response_carries_the_warning(self):
        self._close_a_shift_leaving()
        self.http_login()
        r = self.c.post("/api/cash/open", headers=H, json={"opening_cash": 99999})
        self.assertEqual(201, r.status_code, r.text)
        self.assertEqual({"float_left": 5000, "opening_cash": 99999, "difference": 94999}, r.json()["opening_warning"])

    def test_the_matching_figure_carries_no_warning(self):
        self._close_a_shift_leaving()
        self.http_login()
        r = self.c.post("/api/cash/open", headers=H, json={"opening_cash": 5000})
        self.assertEqual(201, r.status_code, r.text)
        self.assertNotIn("opening_warning", r.json())
