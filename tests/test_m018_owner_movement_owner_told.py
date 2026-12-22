"""Review full-2026-12-04 M-018 (soft form): "owner withdrawals" and "owner deposits" carry the owner's name and
stay out of the profit report, yet anyone with cash.manage may record them. Who may do so is the owner's
decision and is unchanged; the owner is now told whenever it was not him and his PIN was not typed.
Synthetic data only."""
from dataclasses import replace

from app.core import people
from app.core.errors import Conflict, ValidationFailed
from app.core.permissions import OWNER_DECISION
from app.finance import money
from app.sales.cash import CashDrawer
from tests.helpers import DBTestCase

PW = "Staff-Pass-2026"


class TestOwnerMovementOwnerTold(DBTestCase):
    def setUp(self):
        super().setUp()
        people.add_user(self.db, self.ctx, username="mgr", full_name="Manager Test", password=PW, role_code="manager")
        self.mgr = self.login("mgr", PW)
        self.t = money.treasury_id(self.db, self.ctx)
        money.owner_movement(self.db, self.ctx, self.t, 1000000, "owner_deposit")     # the owner himself: 10,000.00

    def told(self):
        return [dict(r) for r in self.db.all(
            "SELECT severity, title, body, entity_type, entity_id, actor_id FROM notifications"
            " WHERE kind='money.owner_movement_by_other' ORDER BY rowid")]

    def test_the_owner_himself_raises_no_notice(self):
        money.owner_movement(self.db, self.ctx, self.t, 5000, "owner_withdrawal", "مصروف البيت")
        self.assertEqual(self.told(), [])

    def test_a_managers_owner_withdrawal_is_recorded_and_the_owner_is_told(self):
        r = money.owner_movement(self.db, self.mgr, self.t, 500001, "owner_withdrawal", "طلبها المالك")
        self.assertEqual(r["kind"], "owner_withdrawal")                               # unchanged rule: it is accepted
        self.assertEqual(money.balance(self.db, self.ctx.org_id, self.t), 1000000 - 500001)
        n = self.told()
        self.assertEqual(len(n), 1)
        self.assertEqual((n[0]["severity"], n[0]["entity_type"], n[0]["entity_id"], n[0]["actor_id"]),
                         ("warning", "money_account", self.t, self.mgr.user_id))
        self.assertIn("مسحوبات المالك", n[0]["title"])
        self.assertIn("5,000.01", n[0]["title"])                  # the amount, from integer piasters
        self.assertIn("Manager Test", n[0]["title"])              # who really recorded it
        self.assertIn("طلبها المالك", n[0]["body"])

    def test_a_managers_owner_deposit_is_told_too(self):
        money.owner_movement(self.db, self.mgr, self.t, 2500, "owner_deposit")
        n = self.told()
        self.assertEqual(len(n), 1)
        self.assertIn("إيداع من المالك", n[0]["title"])
        self.assertIn("25.00", n[0]["title"])

    def test_from_the_drawer_the_notice_names_the_drawer(self):
        CashDrawer(self.db).open(self.ctx, 30000)
        money.owner_movement(self.db, self.mgr, money.DRAWER, 1000, "owner_withdrawal")
        n = self.told()
        self.assertEqual(len(n), 1)
        self.assertIn(money.DRAWER_NAME, n[0]["body"])

    def test_the_owners_pin_on_the_managers_screen_raises_no_notice(self):
        with_pin = replace(self.mgr, approver_id=self.ctx.user_id, approver_permissions=frozenset({OWNER_DECISION}))
        money.owner_movement(self.db, with_pin, self.t, 700, "owner_withdrawal")
        self.assertEqual(self.told(), [])

    def test_a_refused_movement_tells_nobody(self):
        with self.assertRaises(ValidationFailed):
            money.owner_movement(self.db, self.mgr, self.t, 0, "owner_withdrawal")
        with self.assertRaises(ValidationFailed):
            money.owner_movement(self.db, self.mgr, self.t, 500, "expense")
        with self.assertRaises(Conflict):                         # more than the account holds
            money.owner_movement(self.db, self.mgr, self.t, 1000001, "owner_withdrawal")
        self.assertEqual(self.told(), [])
        self.assertEqual(money.balance(self.db, self.ctx.org_id, self.t), 1000000)
