"""#243: the shift-close health list remembers cash still with a delivery courier. It only warns, never blocks;
a settled delivery or a non-cash delivery is ignored; the amount shows only to who may see totals. Synthetic data."""
from dataclasses import replace

from app.core import people
from app.reports import dayhealth
from tests.test_cashier_v2 import V2


class TestCourierCash(V2):
    def delivery(self, payments):
        d = self.draft()
        self.s.set_details(self.ctx, d["id"], {"kind": "delivery", "delivery": {"address": "شارع تجربة", "phone": "0100",
                                                                              "courier": "مندوب تجربة", "fee": 1000}})
        self.done(d, payments)
        return d

    def courier(self, ctx=None):
        return {c["key"]: c for c in dayhealth.day_checks(self.db, ctx or self.ctx)}["couriers"]

    def test_no_delivery_is_ok(self):
        self.assertEqual(self.courier()["status"], "ok")

    def test_cash_with_courier_warns_with_count_and_amount(self):
        self.delivery([{"method": "cash", "amount": 5000}])
        c = self.courier()
        self.assertEqual(c["status"], "warn")
        self.assertIn("1 فاتورة", c["text"])
        self.assertIn("50.00 ج", c["text"])

    def test_settled_delivery_is_forgotten(self):
        d = self.delivery([{"method": "cash", "amount": 5000}])
        self.s.delivery_status(self.ctx, d["id"], "settled")
        self.assertEqual(self.courier()["status"], "ok")

    def test_non_cash_delivery_is_ignored(self):
        self.delivery([{"method": "transfer", "amount": 5000, "channel_id": self.insta}])
        self.assertEqual(self.courier()["status"], "ok")

    def test_a_cashier_without_totals_sees_the_warning_but_no_amount(self):
        self.delivery([{"method": "cash", "amount": 5000}])
        people.add_user(self.db, self.ctx, username="cashier1", full_name="ك", password="Staff-Pass-2026",
                        role_code="assistant")
        c = self.courier(self.login("cashier1", "Staff-Pass-2026"))
        self.assertEqual(c["status"], "warn")
        self.assertNotIn(" ج", c["text"])

    def test_only_warns_writes_nothing(self):
        self.delivery([{"method": "cash", "amount": 5000}])
        n = self.db.one("SELECT count(*) n FROM audit_log")["n"]
        self.courier()
        self.assertEqual(self.db.one("SELECT count(*) n FROM audit_log")["n"], n)

    def test_delivered_but_not_settled_still_warns(self):
        d1 = self.delivery([{"method": "cash", "amount": 5000}])
        d2 = self.delivery([{"method": "cash", "amount": 5000}])
        self.s.delivery_status(self.ctx, d1["id"], "delivered")          # at the customer, cash still with the courier
        self.assertEqual(self.db.one("SELECT status FROM sale_deliveries WHERE sale_id=?", (d1["id"],))["status"], "delivered")
        c = self.courier()
        self.assertEqual(c["status"], "warn")
        self.assertIn("2 فاتورة", c["text"])
        self.assertIn("100.00 ج", c["text"])
        self.s.delivery_status(self.ctx, d2["id"], "delivered")
        self.s.delivery_status(self.ctx, d1["id"], "settled")
        c = self.courier()                                               # one delivered, one settled: one left
        self.assertIn("1 فاتورة", c["text"])
        self.assertIn("50.00 ج", c["text"])

    def test_another_branchs_courier_cash_does_not_warn_this_branch(self):
        self.delivery([{"method": "cash", "amount": 5000}])
        self.assertEqual(self.courier()["status"], "warn")               # this branch
        other = replace(self.ctx, branch_id="another-branch")             # the same cash seen from another branch
        self.assertEqual(self.courier(other)["status"], "ok")
