"""Review full-2026-12-04 M-016 (soft form): a drawer deposit has no account the money came from, so it adds
money to the program with nothing behind it. It is still accepted (refusing it is the owner's decision), but
the owner is told every time, in the same transaction as the deposit. Synthetic data only."""
from app.core import people
from app.core.errors import ValidationFailed
from app.finance import money
from app.sales.cash import CashDrawer
from tests.helpers import DBTestCase

PW = "Staff-Pass-2026"


class TestDepositOwnerTold(DBTestCase):
    def setUp(self):
        super().setUp()
        self.cd = CashDrawer(self.db)
        people.add_user(self.db, self.ctx, username="mgr", full_name="M", password=PW, role_code="manager")
        self.mgr = self.login("mgr", PW)
        self.shift = self.cd.open(self.ctx, 10000)

    def told(self):
        return [dict(r) for r in self.db.all(
            "SELECT severity, title, body, entity_type, entity_id, actor_id FROM notifications WHERE kind='cash.deposit'")]

    def test_a_deposit_is_accepted_and_the_owner_is_told(self):
        self.cd.movement(self.mgr, 500001, "deposit", "فكة من خارج الصيدلية")
        self.assertEqual(self.cd.summary(self.ctx)["expected_cash"], 510001)      # unchanged rule: it is accepted
        n = self.told()
        self.assertEqual(len(n), 1)
        self.assertEqual((n[0]["severity"], n[0]["entity_type"], n[0]["entity_id"], n[0]["actor_id"]),
                         ("warning", "cash_shift", self.shift, self.mgr.user_id))
        self.assertIn("5,000.01", n[0]["title"])                    # the amount, from integer piasters
        self.assertIn("فكة من خارج الصيدلية", n[0]["body"])          # the reason the user wrote

    def test_every_deposit_tells_the_owner_again(self):
        self.cd.movement(self.mgr, 100, "deposit", "إيداع أول")
        self.cd.movement(self.mgr, 200, "deposit", "إيداع ثان")
        self.assertEqual(len(self.told()), 2)

    def test_a_payout_does_not_raise_the_deposit_notice(self):
        self.cd.movement(self.mgr, 500, "payout", "شراء أكياس")
        self.assertEqual(self.told(), [])

    def test_a_refused_deposit_tells_nobody(self):
        for amount, note in ((0, "سبب مكتوب"), (-5, "سبب مكتوب"), (500, "  "), (1.5, "سبب مكتوب")):
            with self.assertRaises(ValidationFailed):
                self.cd.movement(self.mgr, amount, "deposit", note)
        self.assertEqual(self.told(), [])
        self.assertEqual(self.cd.summary(self.ctx)["expected_cash"], 10000)

    def test_the_owners_own_named_deposit_is_not_this_notice(self):
        money.owner_movement(self.db, self.ctx, money.DRAWER, 700, "owner_deposit", "من المالك")
        self.assertEqual(self.told(), [])

    def test_pounds_are_written_from_integers(self):
        from app.sales.cash import _pounds
        self.assertEqual([_pounds(v) for v in (5, 100, 500001, 123456789)],
                         ["0.05", "1.00", "5,000.01", "1,234,567.89"])
