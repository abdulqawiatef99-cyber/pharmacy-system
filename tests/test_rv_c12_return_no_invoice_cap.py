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

    def ret(self, ctx, value, note=None, item=None, qty=2):     # one whole box of 2 (owner 15/12/2026)
        return returns.create(self.db, ctx, self.sup, [{"item_id": item or self.pan, "qty_base": qty,
                                                        "reason": "damaged", "unit_value": value}],
                              note, explicit_unit_values=True)

    def test_up_to_the_average_cost_needs_nothing(self):
        r = self.ret(self.staff, 1500)
        self.assertEqual(r["total"], 3000)
        self.assertEqual(suppliers.balance(self.db, self.ctx.org_id, self.sup), -3000)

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
        self.assertEqual(r["total"], 4000)
        self.assertEqual(suppliers.balance(self.db, self.ctx.org_id, self.sup), -4000)
        audit = self.db.one("SELECT after_json FROM audit_log WHERE action='supplier.return' ORDER BY rowid DESC LIMIT 1")
        self.assertIn("approved_by", audit["after_json"])
        self.assertIn(self.ctx.user_id, audit["after_json"])

    def test_a_box_price_that_does_not_divide_by_its_pack_size_is_not_rounded_up(self):
        # Codex P1 on #690: 1,001 piasters a box of 3 is 333.67 a unit. Rounding the share up to 334 let three
        # units go back worth 1,002 — a piaster more than the supplier sells the box for — with no written
        # reason and nobody's approval, because the cap was compared as a rounded whole piaster.
        item = cat.create_item(self.db, self.ctx, {"name_en": "Odd box", "pack_size": 3, "public_price": 1001})
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=6, movement_type="opening")
        with self.assertRaises(AppError) as e:
            self.ret(self.staff, 334, qty=3, item=item)                     # 3 x 334 = 1,002 for a 1,001 box
        self.assertEqual(e.exception.code, "reason_required")
        self.assertEqual(e.exception.details["cap"], 333)                   # never the rounded-up 334
        with self.assertRaises(AppError) as e:                             # the reason alone is not the permission
            self.ret(self.staff, 334, qty=3, note="المورد هيحسبها بسعر أعلى", item=item)
        self.assertEqual(e.exception.code, "approval_required")
        self.assertEqual(e.exception.details["permission"], "purchases.return_over_cost")
        self.assertFalse(self.db.one("SELECT 1 FROM supplier_returns WHERE supplier_id=?", (self.sup,)))
        self.assertEqual(inv.batch_qty(self.db, self.ctx.org_id, self.ctx.branch_id, item, None), 6)
        # inside the box price, in whole piasters: 3 x 333 = 999 goes through with nothing written
        self.assertEqual(self.ret(self.staff, 333, qty=3, item=item)["total"], 999)

    def test_a_cost_that_is_not_a_whole_piaster_is_not_rounded_up(self):
        # Codex P1 on #690 (v3): 3.335 EGP a unit is 333.5 piasters. Rounding the cap up to 334 let two units go back
        # worth 668 where the two cost 667 — no written reason and nobody's approval.
        item = cat.create_item(self.db, self.ctx, {"name_en": "Half piaster cost", "pack_size": 1, "public_price": 500})
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=4, movement_type="opening",
                              unit_cost=Decimal("3.335"))
        with self.assertRaises(AppError) as e:
            self.ret(self.staff, 334, qty=2, item=item)                     # 2 x 334 = 668, the two cost 667
        self.assertEqual(e.exception.code, "reason_required")
        self.assertEqual(e.exception.details["cap"], 333)                   # never the rounded-up 334
        self.assertFalse(self.db.one("SELECT 1 FROM supplier_returns WHERE supplier_id=?", (self.sup,)))
        self.assertEqual(inv.batch_qty(self.db, self.ctx.org_id, self.ctx.branch_id, item, None), 4)
        self.assertEqual(self.ret(self.staff, 333, qty=2, item=item)["total"], 666)      # inside the cost

    def test_no_cost_at_all_caps_at_the_public_price_per_unit(self):
        item = cat.create_item(self.db, self.ctx, {"name_en": "No cost item", "pack_size": 4, "public_price": 2000})
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=4, movement_type="opening")
        self.assertEqual(self.ret(self.staff, 500, item=item, qty=4)["total"], 2000)     # 20 EGP a pack of 4
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=4, movement_type="opening")
        with self.assertRaises(AppError) as e:
            self.ret(self.staff, 501, note="سبب", item=item, qty=4)
        self.assertEqual(e.exception.code, "approval_required")
        self.assertEqual(e.exception.details["cap"], 500)


if __name__ == "__main__":
    import unittest
    unittest.main()
