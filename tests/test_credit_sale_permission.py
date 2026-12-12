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

    def test_a_pharmacist_cannot_sell_on_credit_by_default(self):
        # owner 11/12/2026: credit sale is on for the owner and the manager only; anyone else per person
        people.add_user(self.db, self.ctx, username="pharm", full_name="P", password=PW, role_code="pharmacist")
        with self.assertRaises(Forbidden):
            self.sell(self.login("pharm", PW), units=2, credit=4000, customer=self.cust)
        people.add_user(self.db, self.ctx, username="mgr", full_name="M", password=PW, role_code="manager")
        self.assertEqual(self.sell(self.login("mgr", PW), units=2, credit=4000, customer=self.cust)["status"],
                         "completed")

    def test_spending_a_prepaid_balance_needs_no_credit_permission(self):
        # Codex P2 on #790: the customer paid ahead (negative balance); using it is not new credit
        sid = self.s.create(self.ctx, self.cust)
        d = self.s.add_line(self.ctx, sid, self.pan, units=2)
        self.s.complete(self.ctx, sid, paid_cash=d["total"], change_to_credit=3000,
                        safety_decisions={i: "ok" for i in range(len(self.s.safety_check(self.ctx, sid)))})
        self.assertEqual(self.s.balance(self.ctx, self.cust), -3000)    # «خليها رصيد»: 30 EGP kept for him
        self.assertEqual(self.sell(self.asst, units=2, credit=2000, customer=self.cust)["status"], "completed")
        with self.assertRaises(Forbidden):                       # 1000 left: 2000 more would be new debt
            self.sell(self.asst, units=2, credit=2000, customer=self.cust)
        self.assertEqual(self.s.balance(self.ctx, self.cust), -1000)

    def test_an_exchange_onto_credit_counts_the_refund_it_spends(self):
        # Codex P1 on #790: the refund to credit is spent by the exchange itself; it is not a prepaid balance
        done = self.sell(self.asst, units=2, customer=self.cust)         # his own sale, paid in cash
        line = self.s.get(self.ctx, done["id"])["lines"][0]["id"]
        new = self.s.create(self.asst, self.cust)
        self.s.add_line(self.asst, new, self.pan, units=3)               # one unit more than the refund
        with self.assertRaises(Forbidden) as refused:
            self.s.exchange(self.asst, done["id"], {line: 2}, new, refund_method="credit", pay_method="credit",
                            reason="غيّر الصنف")
        self.assertEqual(refused.exception.details["permission"], "sales.credit")
        self.assertEqual(self.s.balance(self.ctx, self.cust), 0)          # both or neither

    def test_the_permission_opens_per_user(self):
        uid = self.db.one("SELECT id FROM users WHERE username='asst'")["id"]
        people.set_exception(self.db, self.ctx, uid, "sales.credit", "grant")
        self.assertEqual(self.sell(self.login("asst", PW), units=2, credit=4000, customer=self.cust)["status"],
                         "completed")


class TestCreditInPinSession(Base):
    def test_a_granted_credit_sale_works_in_a_quick_pin_session(self):
        from app.core import accounts
        self.cd.open(self.ctx, 0)
        cust = self.s.create_customer(self.ctx, name="عميل تجربة", credit_limit=100000)
        uid = people.add_user(self.db, self.ctx, username="pharm-pin", full_name="P", password=PW, role_code="pharmacist",
                              pin="5791")
        people.set_exception(self.db, self.ctx, uid, "sales.credit", "grant")   # off for a pharmacist by default
        token = people.pin_login(self.db, self.ctx.org_id, uid, "5791")["token"]
        pin_ctx = accounts.resolve_session(self.db, token)
        self.assertTrue(pin_ctx.can("sales.credit"))
        self.assertEqual(self.sell(pin_ctx, units=2, credit=4000, customer=cust)["status"], "completed")
        aid = people.add_user(self.db, self.ctx, username="asst-pin", full_name="A", password=PW, role_code="assistant",
                              pin="8642")
        asst = accounts.resolve_session(self.db, people.pin_login(self.db, self.ctx.org_id, aid, "8642")["token"])
        self.assertFalse(asst.can("sales.credit"))                    # never more than the person holds
