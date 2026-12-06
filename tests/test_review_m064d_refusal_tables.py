"""Review full-2026-12-04, M-064 (P2, sub-item): the E-Stock refusal named the table in English inside an Arabic
sentence - «قاعدة البيانات فيها بيانات (items) مش من النقل ده» - and gave the rule with no next step, so the
owner read an English word and did not know what to do. Each table now has its Arabic noun, and every refusal in
refusal() ends with the same next step. Fails on develop 3670561."""
import unittest
from uuid import uuid4

from app.dataimport import estock_db
from tests.helpers import DBTestCase

NEXT = "قاعدة جديدة فاضية"


class RefusalCase(DBTestCase):
    def insert(self, table, **cols):
        cols.setdefault("id", uuid4().hex)
        cols.setdefault("org_id", self.ctx.org_id)
        with self.db.transaction():
            self.db.execute(f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                            tuple(cols.values()))

    def shift(self):
        sid = uuid4().hex
        self.insert("cash_shifts", id=sid, branch_id=self.ctx.branch_id, opening_cash=0,
                    opened_by=self.ctx.user_id, opened_at="2026-12-04T09:00:00Z")
        return sid

    def refusal(self):
        return estock_db.refusal(self.db, self.ctx, None)

    def assert_refused(self, table, noun):
        """The owner reads the Arabic noun, no English table name, and the same next step every time."""
        why = self.refusal()
        self.assertIsNotNone(why, table)
        self.assertIn(noun, why)
        self.assertNotIn(table, why)                    # neither bare nor in parentheses
        self.assertIn(NEXT, why)
        return why


class TestEveryTableInArabic(RefusalCase):
    def test_items(self):
        self.insert("items", name_norm="صنف تجربة", dedupe_key=uuid4().hex)
        self.assert_refused("items", "الأصناف")

    def test_customers(self):
        self.insert("customers", name="عميل تجربة")
        self.assert_refused("customers", "العملاء")

    def test_suppliers(self):
        self.insert("suppliers", name="مورد تجربة", name_norm="مورد تجربة")
        self.assert_refused("suppliers", "الموردين")

    def test_cash_movements(self):
        self.insert("cash_movements", shift_id=self.shift(), amount=10000, kind="deposit",
                    created_by=self.ctx.user_id)
        self.assert_refused("cash_movements", "حركات الخزنة")

    def test_purchase_invoices(self):
        self.insert("purchase_invoices", branch_id=self.ctx.branch_id, source_type="manual")
        self.assert_refused("purchase_invoices", "فواتير الشراء")

    def test_expenses(self):
        category = uuid4().hex
        self.insert("expense_categories", id=category, name="مصروف تجربة")
        self.insert("expenses", branch_id=self.ctx.branch_id, category_id=category, amount=500,
                    spent_on="2026-12-04", paid_from="outside", created_by=self.ctx.user_id)
        self.assert_refused("expenses", "المصروفات")


class TestTheOtherRefusalsGetTheSameNextStep(RefusalCase):
    def test_a_database_with_sales(self):
        why = self.refusal()
        self.assertIsNone(why)                          # nothing sold in this fresh database
        self.insert("sales", branch_id=self.ctx.branch_id, status="completed", created_by=self.ctx.user_id)
        why = self.refusal()
        self.assertIn("فواتير بيع", why)
        self.assertIn(NEXT, why)

    def test_an_export_that_is_not_the_same_one(self):
        self.insert("import_runs", branch_id=self.ctx.branch_id, kind="items", source_system="estock_db",
                    status="applied", filename="synthetic", file_sha256="a" * 64, mapping="{}",
                    options='{"export_sha": "' + "a" * 64 + '"}', created_by=self.ctx.user_id)
        self.assertIsNone(self.refusal())
        why = estock_db.refusal(self.db, self.ctx, "b" * 64)
        self.assertIn("تصدير تاني", why)
        self.assertIn(NEXT, why)


if __name__ == "__main__":
    unittest.main()
