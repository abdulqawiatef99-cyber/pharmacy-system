"""Review a-money 1: a shift opens with the float the last shift of the drawer left; another figure needs a
written reason and the owner or a manager. Synthetic data only."""
from app.core import people
from app.core.errors import Forbidden, ValidationFailed
from tests.test_cashier_acceptance import Base

PW = "Staff-Pass-2026"


class TestOpeningFloat(Base):
    def setUp(self):
        super().setUp()
        people.add_user(self.db, self.ctx, username="asst", full_name="A", password=PW, role_code="assistant")
        self.asst = self.login("asst", PW)
        self.cd.open(self.ctx, 5000)                         # the first shift: nothing to compare with
        self.cd.close(self.ctx, 5000, float_left=5000)

    def test_the_float_left_opens_without_a_question(self):
        self.assertTrue(self.cd.open(self.asst, 5000))

    def test_another_figure_needs_a_reason_and_the_owner_or_a_manager(self):
        with self.assertRaises(ValidationFailed) as no_reason:
            self.cd.open(self.asst, 99999)
        self.assertEqual(no_reason.exception.code, "opening_reason_required")
        with self.assertRaises(Forbidden) as refused:
            self.cd.open(self.asst, 0, "الفكة اتسلمت للمالك")
        self.assertEqual(refused.exception.details["permission"], "cash.manage")
        sid = self.cd.open(self.ctx, 0, "الفكة اتسلمت للمالك")
        row = self.db.one("SELECT after_json FROM audit_log WHERE action='cash.shift_open' AND entity_id=?", (sid,))
        self.assertIn("الفكة اتسلمت للمالك", row["after_json"])
