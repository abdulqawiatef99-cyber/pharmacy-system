"""Review c12: a supplier return with no purchase invoice behind it could credit any typed unit value."""
from dataclasses import replace
from decimal import Decimal

from app.catalog import service as cat
from app.core.errors import DomainError as AppError
from app.inventory import service as inv
from app.procurement import returns, suppliers
from tests.test_api import APICase


class ReturnWithoutInvoiceCap(APICase):
    def setUp(self):
        super().setUp()
        self.sup = cat.create_supplier(self.db, self.ctx, name="مورد مرتجع")
        # opening stock at 15 EGP a unit, no purchase invoice from anyone
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=self.pan, qty_delta=10, movement_type="opening",
                              unit_cost=Decimal("15"))
        self.staff = replace(self.ctx, role_code="pharmacist",
                             permissions=self.ctx.permissions - {"purchases.return_over_cost"})

    def ret(self, ctx, value, note=None, item=None):
        return returns.create(self.db, ctx, self.sup, [{"item_id": item or self.pan, "qty_base": 1,
                                                        "reason": "damaged", "unit_value": value}],
                              note, explicit_unit_values=True)

    def test_up_to_the_average_cost_needs_nothing(self):
        r = self.ret(self.staff, 1500)
        self.assertEqual(r["total"], 1500)
        self.assertEqual(suppliers.balance(self.db, self.ctx.org_id, self.sup), -1500)

    def test_a_typo_above_the_cost_is_refused_and_nothing_is_saved(self):
        with self.assertRaises(AppError) as e:
            self.ret(self.staff, 10_000_000, note="مرتجع تالف")
        self.assertEqual(e.exception.code, "approval_required")
        self.assertEqual(e.exception.details["permission"], "purchases.return_over_cost")
        self.assertEqual(e.exception.details["cap"], 1500)
        with self.assertRaises(AppError) as e:
            self.ret(self.staff, 1501)                                    # no written reason
        self.assertEqual(e.exception.code, "reason_required")
        self.assertEqual(suppliers.balance(self.db, self.ctx.org_id, self.sup), 0)
        self.assertEqual(inv.batch_qty(self.db, self.ctx.org_id, self.ctx.branch_id, self.pan, None), 10)
        self.assertFalse(self.db.one("SELECT 1 FROM supplier_returns WHERE supplier_id=?", (self.sup,)))

    def test_owner_or_manager_approval_with_a_reason_lets_it_through(self):
        with self.assertRaises(AppError) as e:
            self.ret(self.ctx, 2000)                                      # the owner: the reason is still needed
        self.assertEqual(e.exception.code, "reason_required")
        approved = replace(self.staff, approver_id=self.ctx.user_id,
                           approver_permissions=frozenset({"purchases.return_over_cost"}))
        r = self.ret(approved, 2000, note="المورد هيحسبها بسعر الفاتورة الجديدة")
        self.assertEqual(r["total"], 2000)
        self.assertEqual(suppliers.balance(self.db, self.ctx.org_id, self.sup), -2000)
        audit = self.db.one("SELECT after_json FROM audit_log WHERE action='supplier.return' ORDER BY rowid DESC LIMIT 1")
        self.assertIn("approved_by", audit["after_json"])
        self.assertIn(self.ctx.user_id, audit["after_json"])

    def test_no_cost_at_all_caps_at_the_public_price_per_unit(self):
        item = cat.create_item(self.db, self.ctx, {"name_en": "No cost item", "pack_size": 4, "public_price": 2000})
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=4, movement_type="opening")
        self.assertEqual(self.ret(self.staff, 500, item=item)["total"], 500)     # 20 EGP a pack of 4
        with self.assertRaises(AppError) as e:
            self.ret(self.staff, 501, note="سبب", item=item)
        self.assertEqual(e.exception.code, "approval_required")
        self.assertEqual(e.exception.details["cap"], 500)


if __name__ == "__main__":
    import unittest
    unittest.main()
