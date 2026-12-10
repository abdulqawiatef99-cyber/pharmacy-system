"""Codex audit 4 (10/12/2026) P1 2, the customer side of the same hole.

A customer file with an opening balance writes `customer_ledger` (kind 'adjustment', note «رصيد افتتاحي») and only
asked for `customers.manage` - so a user who may add customers could put 500 pounds of debt on one from the import
screen without `balances.correct`, the permission the ledger correction itself needs. The check sits inside the
apply transaction, so a refusal posts nothing at all: no customer, no ledger row, and the run stays 'analyzed' for
the owner to apply with his own approval.

Synthetic data only."""
import io
from dataclasses import replace

from openpyxl import Workbook

from app.core.errors import Forbidden
from app.core.permissions import DEFAULT_ROLES
from app.dataimport.service import DataImport
from app.sales.service import Sales
from tests.helpers import DBTestCase


def xlsx(rows):
    wb = Workbook()
    ws = wb.active
    for r in rows:
        ws.append(list(r))
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


# a customer that does not exist yet, carrying a 500.00 balance: the create and the ledger row are one row
NEW_CUSTOMER = [["اسم العميل", "هاتف", "الرصيد"], ["عميل جديد", "0100000001", "500.00"]]
# the same file without a balance: nothing touches a ledger
NO_BALANCE = [["اسم العميل", "هاتف"], ["عميل تاني", "0100000002"]]


class CustomerOpeningBalance(DBTestCase):
    def setUp(self):
        super().setUp()
        self.di = DataImport(self.db)
        # a cashier who may import files and add customers, may not correct a balance
        self.importer = replace(self.ctx, role_code="assistant",
                                permissions=frozenset(DEFAULT_ROLES["assistant"][1])
                                | {"items.import", "customers.manage"})
        self.assertNotIn("balances.correct", self.importer.permissions)

    def ledger_rows(self) -> int:
        return self.db.one("SELECT count(*) FROM customer_ledger")[0]

    def test_a_customer_file_with_a_balance_is_refused_without_balances_correct(self):
        run = self.di.analyze(self.importer, xlsx(NEW_CUSTOMER), "c.xlsx", kind="customers")
        with self.assertRaises(Forbidden) as refused:
            self.di.apply(self.importer, run)
        self.assertEqual(refused.exception.code, "approval_required")
        self.assertEqual(refused.exception.details["permission"], "balances.correct")

    def test_a_refused_file_posts_nothing_at_all(self):
        run = self.di.analyze(self.importer, xlsx(NEW_CUSTOMER), "c.xlsx", kind="customers")
        with self.assertRaises(Forbidden):
            self.di.apply(self.importer, run)
        self.assertEqual(self.db.one("SELECT count(*) FROM customers")[0], 0, "a customer was created")
        self.assertEqual(self.ledger_rows(), 0, "an opening balance was posted")
        self.assertEqual(self.db.one("SELECT status FROM import_runs WHERE id=?", (run,))["status"], "analyzed")

    def test_the_owners_approval_lets_the_same_file_through(self):
        # the standard refusal path: the owner types his PIN, the request is retried with his permission
        approved = replace(self.importer, approver_id=self.ctx.user_id,
                           approver_permissions=frozenset({"balances.correct"}))
        run = self.di.analyze(approved, xlsx(NEW_CUSTOMER), "c.xlsx", kind="customers")
        report = self.di.apply(approved, run)
        self.assertTrue(report["reconciliation"]["ok"])
        cid = self.db.one("SELECT id FROM customers WHERE phone='0100000001'")["id"]
        self.assertEqual(Sales(self.db).balance(self.ctx, cid), 50000)

    def test_the_owner_still_applies_a_balance_file_as_before(self):
        run = self.di.analyze(self.ctx, xlsx(NEW_CUSTOMER), "c.xlsx", kind="customers")
        report = self.di.apply(self.ctx, run)
        self.assertTrue(report["reconciliation"]["ok"])
        self.assertEqual(self.ledger_rows(), 1)

    def test_a_customer_file_without_a_balance_needs_no_balance_permission(self):
        run = self.di.analyze(self.importer, xlsx(NO_BALANCE), "c2.xlsx", kind="customers")
        self.di.apply(self.importer, run)          # no refusal: nothing is posted to a ledger
        self.assertEqual(self.ledger_rows(), 0)
        self.assertEqual(self.db.one("SELECT count(*) FROM customers WHERE phone='0100000002'")[0], 1)
