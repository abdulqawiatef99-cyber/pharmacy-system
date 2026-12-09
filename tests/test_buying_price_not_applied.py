"""A purchase invoice approved by someone who may not change the public price: the new price is not applied
(#448), and the owner and managers are told.

Before, it was dropped without a word: the boxes went on the shelf at the old price while their cost was worked
out from the new one, the item card kept the old price, and nothing in the program said so. Synthetic data only."""
from dataclasses import replace
from datetime import timedelta

from app.sales.service import local_today
from tests.test_u2_purchase_base import PurchaseBase

EXP = (local_today() + timedelta(days=700)).strftime("%m/%Y")


class TestPriceNotAppliedIsSaid(PurchaseBase):
    def invoice(self, public_price):
        inv_id = self.p.create_manual(self.ctx)
        self.p.update_header(self.ctx, inv_id, {"supplier_id": self.sup, "invoice_no": f"N{public_price}"}, None)
        self.p.add_line(self.ctx, inv_id, {"item_id": self.item, "qty": 10, "public_price": public_price,
                                           "discount_bp": 2000, "batch_no": "B9", "expiry_date": EXP}, None)
        return inv_id

    def item_price(self):
        return self.db.one("SELECT public_price FROM items WHERE id=? AND org_id=?",
                           (self.item, self.ctx.org_id))["public_price"]

    def told(self, inv_id):
        return [dict(r) for r in self.db.all(
            "SELECT kind, severity, title, body FROM notifications WHERE org_id=? AND entity_id=?"
            " AND kind='price_not_applied'", (self.ctx.org_id, inv_id))]

    def test_approver_without_price_right_is_reported(self):
        inv_id = self.invoice(1200)                                   # the item card says 10.00
        pharmacist = replace(self.ctx, permissions=self.ctx.permissions - {"items.price"})
        self.p.approve(pharmacist, inv_id, None)
        self.assertEqual(self.item_price(), 1000)                  # unchanged behaviour: the price is not applied
        told = self.told(inv_id)
        self.assertEqual(len(told), 1)
        self.assertEqual(told[0]["severity"], "warning")
        self.assertIn("10.00 ← 12.00", told[0]["body"])
        self.assertIn("Guard Tab", told[0]["body"])

    def test_same_price_or_a_person_who_may_price_is_not_reported(self):
        same = self.invoice(1000)
        pharmacist = replace(self.ctx, permissions=self.ctx.permissions - {"items.price"})
        self.p.approve(pharmacist, same, None)
        self.assertEqual(self.told(same), [])
        new = self.invoice(1200)
        self.p.approve(self.ctx, new, None)                           # the owner: the price is applied, as before
        self.assertEqual(self.item_price(), 1200)
        self.assertEqual(self.told(new), [])
