"""Review a-money 3 / owner 29/11: selling on credit is a permission of its own, per user. Synthetic data only."""
from app.core import people
from app.core.errors import Forbidden
from tests.test_cashier_acceptance import Base

PW = "Staff-Pass-2026"


class TestCreditSalePermission(Base):
    def setUp(self):
        super().setUp()
        self.cd.open(self.ctx, 0)
        self.cust = self.s.create_customer(self.ctx, name="عميل تجربة", credit_limit=100000)
        people.add_user(self.db, self.ctx, username="asst", full_name="A", password=PW, role_code="assistant")
        self.asst = self.login("asst", PW)

    def test_an_assistant_cannot_sell_on_credit(self):
        with self.assertRaises(Forbidden) as refused:
            self.sell(self.asst, units=2, credit=4000, customer=self.cust)
        self.assertEqual(refused.exception.details["permission"], "sales.credit")
        self.assertEqual(self.db.one("SELECT count(*) n FROM customer_ledger WHERE customer_id=?", (self.cust,))["n"], 0)

    def test_the_assistant_still_sells_for_cash_and_the_owner_on_credit(self):
        self.assertEqual(self.sell(self.asst, units=2)["status"], "completed")
        self.assertEqual(self.sell(units=2, credit=4000, customer=self.cust)["status"], "completed")

    def test_the_permission_opens_per_user(self):
        uid = self.db.one("SELECT id FROM users WHERE username='asst'")["id"]
        people.set_exception(self.db, self.ctx, uid, "sales.credit", "grant")
        self.assertEqual(self.sell(self.login("asst", PW), units=2, credit=4000, customer=self.cust)["status"],
                         "completed")
