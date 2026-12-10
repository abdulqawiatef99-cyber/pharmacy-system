"""Codex audit 4 (10/12/2026) P1 2: a supplier file with an opening balance writes the supplier's ledger.

An opening balance is a correction of the supplier's ledger, so applying it needs `balances.correct` - the
permission the ledger correction itself needs. `items.import` + `suppliers.write` must not be enough: a stock
keeper could otherwise post 100 000 piastres onto a supplier's payable from the import screen. The check sits
inside the apply transaction, so a refusal posts nothing at all - no supplier, no ledger row, and the run stays
'analyzed' for the owner to apply with his own approval.

Synthetic data only."""
import io
from dataclasses import replace

from openpyxl import Workbook

from app.core.errors import Forbidden
from app.core.permissions import DEFAULT_ROLES
from app.dataimport.service import DataImport
from tests.helpers import DBTestCase


def xlsx(rows):
    wb = Workbook()
    ws = wb.active
    for r in rows:
        ws.append(list(r))
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


# a supplier that does not exist yet, carrying a 1 000.00 balance: the create and the ledger row are one row
NEW_SUPPLIER = [["اسم المورد", "التليفون", "الرصيد"], ["مورد جديد", "0100000000", "1,000.00"]]
# the same file without a balance: nothing touches a ledger
NO_BALANCE = [["اسم المورد", "التليفون"], ["مورد تاني", "0111111111"]]


class SupplierOpeningBalance(DBTestCase):
    def setUp(self):
        super().setUp()
        self.di = DataImport(self.db)
        # a stock keeper: may import files and edit supplier details, may not correct a balance
        self.importer = replace(self.ctx, role_code="assistant",
                                permissions=frozenset(DEFAULT_ROLES["assistant"][1])
                                | {"items.import", "suppliers.write"})
        self.assertNotIn("balances.correct", self.importer.permissions)

    def ledger_rows(self) -> int:
        return self.db.one("SELECT count(*) FROM supplier_ledger")[0]

    def test_a_supplier_file_with_a_balance_is_refused_without_balances_correct(self):
        run = self.di.analyze(self.importer, xlsx(NEW_SUPPLIER), "s.xlsx", kind="suppliers")
        with self.assertRaises(Forbidden) as refused:
            self.di.apply(self.importer, run)
        self.assertEqual(refused.exception.code, "approval_required")
        self.assertEqual(refused.exception.details["permission"], "balances.correct")

    def test_a_refused_file_posts_nothing_at_all(self):
        run = self.di.analyze(self.importer, xlsx(NEW_SUPPLIER), "s.xlsx", kind="suppliers")
        with self.assertRaises(Forbidden):
            self.di.apply(self.importer, run)
        self.assertEqual(self.db.one("SELECT count(*) FROM suppliers")[0], 0, "a supplier was created")
        self.assertEqual(self.ledger_rows(), 0, "an opening balance was posted")
        self.assertEqual(self.db.one("SELECT status FROM import_runs WHERE id=?", (run,))["status"], "analyzed")

    def test_the_owners_approval_lets_the_same_file_through(self):
        # the standard refusal path: the owner types his PIN, the request is retried with his permission
        approved = replace(self.importer, approver_id=self.ctx.user_id,
                           approver_permissions=frozenset({"balances.correct"}))
        run = self.di.analyze(approved, xlsx(NEW_SUPPLIER), "s.xlsx", kind="suppliers")
        report = self.di.apply(approved, run)
        self.assertTrue(report["reconciliation"]["ok"])
        self.assertEqual(report["reconciliation"]["ledger_balance_total"], 100000)

    def test_the_owner_still_applies_a_balance_file_as_before(self):
        run = self.di.analyze(self.ctx, xlsx(NEW_SUPPLIER), "s.xlsx", kind="suppliers")
        report = self.di.apply(self.ctx, run)
        self.assertEqual(report["reconciliation"]["ledger_balance_total"], 100000)
        self.assertEqual(self.ledger_rows(), 1)

    def test_a_supplier_file_without_a_balance_needs_no_balance_permission(self):
        run = self.di.analyze(self.importer, xlsx(NO_BALANCE), "s2.xlsx", kind="suppliers")
        self.di.apply(self.importer, run)          # no refusal: nothing is posted to a ledger
        self.assertEqual(self.ledger_rows(), 0)
        self.assertEqual(self.db.one("SELECT count(*) FROM suppliers WHERE name LIKE '%مورد تاني%'")[0], 1)
