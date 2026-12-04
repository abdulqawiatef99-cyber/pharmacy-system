"""M-030 (review full-2026-12-04): a customer's medicine history and money ledger are for whoever runs the
account (customers.manage), not for every screen that may read a sale."""
from starlette.testclient import TestClient

from app.core import people
from tests.test_api import APICase, H

PW = "Staff-Pass-2026"


class TestCustomerHistory(APICase):
    def setUp(self):
        super().setUp()
        self.http_login()
        self.cid = self.c.post("/api/customers", json={"name": "عميل تجربة"}, headers=H).json()["id"]
        for role in ("assistant", "pharmacist"):
            people.add_user(self.db, self.ctx, username=role, full_name=role, password=PW, role_code=role)

    def _as(self, username):
        c = TestClient(self.app)
        self.http_login(username=username, password=PW, client=c)
        return c

    def test_the_medicine_history_needs_customers_manage(self):
        self.assertEqual(self._as("pharmacist").get(f"/api/customers/{self.cid}/usual", headers=H).status_code, 200)
        r = self._as("assistant").get(f"/api/customers/{self.cid}/usual", headers=H)
        self.assertEqual(r.status_code, 403, r.text)

    def test_the_money_ledger_is_not_in_the_profile_without_customers_manage(self):
        self.assertIn("ledger", self._as("pharmacist").get(f"/api/customers/{self.cid}", headers=H).json())
        self.assertNotIn("ledger", self._as("assistant").get(f"/api/customers/{self.cid}", headers=H).json())
