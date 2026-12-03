"""Review c14: «مرات البيع» on the order screen does not count an invoice whose units of the item all came
back (returned or voided); a partly returned invoice still counts."""
from app.catalog import card
from app.catalog import service as cat
from app.db import new_id
from app.inventory import service as inv
from tests.test_smart_order import TODAY, SmartCase
from app.procurement import smart_order as so


class TestTimesSoldNetOfReturns(SmartCase):
    def _sold_back(self, item, n, *, back, ref_type="sale"):
        """n invoices of 2 units each; `back` units of each come back."""
        with self.db.transaction():
            for _ in range(n):
                sid = new_id()
                inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=-2, movement_type="sale",
                                  ref_type="sale", ref_id=sid, allow_negative=True)
                if back:
                    inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=back, movement_type="sale_return",
                                      ref_type=ref_type, ref_id=sid, allow_negative=True)

    def test_fully_returned_invoices_not_counted(self):
        it = cat.create_item(self.db, self.ctx, {"name_en": "Returned Gel", "public_price": 3000})
        self._sold_back(it, 10, back=2)                         # sold and all returned
        self._sold_back(it, 4, back=2, ref_type="sale_void")    # voided the same day
        self._sold_back(it, 2, back=0)                          # kept
        card.set_shortage(self.db, self.ctx, it, True)
        r = {x["item_id"]: x for x in so.smart_order(self.db, self.ctx, today=TODAY, scope="all")["rows"]}[it]
        self.assertEqual(r["movement"], "slow")                 # 2 invoices, not 16

    def test_partly_returned_invoice_still_counts(self):
        it = cat.create_item(self.db, self.ctx, {"name_en": "Half Back Tab", "public_price": 3000})
        self._sold_back(it, 12, back=1)                         # one of two units back: still 12 sales
        r = {x["item_id"]: x for x in so.smart_order(self.db, self.ctx, today=TODAY, scope="all")["rows"]}[it]
        self.assertEqual(r["movement"], "fast")


if __name__ == "__main__":
    import unittest
    unittest.main()
