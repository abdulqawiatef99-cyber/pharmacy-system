"""Codex audit 10/12/2026, P1 (P1): a supplier return can take another supplier's stock and credit the wrong account.

A lot is not the property of one supplier: two suppliers deliver the same batch, the shelf is one number, and the
program's receipt ledger (`lot_receipts`) says what each receipt still "owns". That figure ignored sales, so a
receipt whose units were all sold still counted as fully returnable: the return took the units another supplier
delivered off the shelf and credited the first supplier's account for them.

Synthetic data only."""
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

from app import config
from app.catalog import service as cat
from app.core.errors import Conflict
from app.inventory import service as inv
from app.procurement import returns
from app.purchasing.service import Purchasing
from app.core.clock import local_today
from tests.helpers import DBTestCase

FUT = (date.today() + timedelta(days=400)).isoformat()


class TwoSuppliers(DBTestCase):
    def setUp(self):
        super().setUp()
        self.p = Purchasing(self.db, replace(config.load(), upload_dir=self.tmp / "u"))
        self.item = cat.create_item(self.db, self.ctx, {"name_en": "Panadol", "pack_size": 1, "public_price": 5000})
        self.s1 = cat.create_supplier(self.db, self.ctx, name="مورد أول")
        self.s2 = cat.create_supplier(self.db, self.ctx, name="مورد تاني")
        self.i1 = self.buy(self.s1, 10, "F-1")
        self.i2 = self.buy(self.s2, 10, "F-2")          # the same batch: one lot on the shelf

    def buy(self, supplier, qty, invoice_no):
        inv_id = self.p.create_manual(self.ctx, supplier_id=supplier)
        v = self.p.get(self.ctx, inv_id)["invoice"]["version"]
        self.p.update_header(self.ctx, inv_id, {"invoice_no": invoice_no, "invoice_date": local_today().isoformat()}, v)
        v = self.p.get(self.ctx, inv_id)["invoice"]["version"]
        self.p.add_line(self.ctx, inv_id, {"item_id": self.item, "qty": qty, "bonus_qty": 0, "unit_net_price": 1000,
                                           "line_total": 1000 * qty, "batch_no": "B1", "expiry_date": FUT}, v)
        d = self.p.get(self.ctx, inv_id)
        self.p.approve(self.ctx, inv_id, d["invoice"]["version"])
        return inv_id

    def lot(self):
        return self.db.one("SELECT id FROM batches WHERE org_id=? AND item_id=? AND batch_no='B1'",
                           (self.ctx.org_id, self.item))["id"]

    def shelf(self):
        return self.db.one("SELECT coalesce(sum(qty),0) q FROM stock_balances WHERE org_id=? AND item_id=?",
                           (self.ctx.org_id, self.item))["q"]

    def balance(self, supplier):
        return self.db.one("SELECT coalesce(sum(amount),0) b FROM supplier_ledger WHERE supplier_id=?",
                           (supplier,))["b"]

    def sell(self, qty):
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=self.item, qty_delta=-qty, batch_id=self.lot(),
                              movement_type="sale", unit_cost=Decimal("10"), ref_type="test", ref_id=None)

    def give_back(self, supplier, qty):
        return returns.create(self.db, self.ctx, supplier,
                              [{"item_id": self.item, "batch_id": self.lot(), "qty_base": qty, "reason": "expired"}])


class TestSupplierReturnOwnership(TwoSuppliers):
    def test_the_sold_suppliers_units_are_not_returned_and_credited_to_him(self):
        self.assertEqual(self.shelf(), 20)
        self.sell(15)                                   # the oldest receipt first: all of S1's 10 and 5 of S2's
        self.assertEqual(self.shelf(), 5)               # what is left on the shelf is the second supplier's
        before1, before2 = self.balance(self.s1), self.balance(self.s2)
        with self.assertRaises(Conflict) as refused:
            self.give_back(self.s1, 5)                  # nothing of the first supplier's is left on the shelf
        self.assertIn(refused.exception.code, ("return_exceeds", "insufficient_stock"))
        self.assertEqual((self.shelf(), self.balance(self.s1), self.balance(self.s2)), (5, before1, before2))
        ok = self.give_back(self.s2, 5)                 # his own five units, credited to his own account
        self.assertEqual(ok["total"], 5000)
        self.assertEqual(self.shelf(), 0)
        self.assertEqual((self.balance(self.s1), self.balance(self.s2)), (before1, before2 - 5000))

    def test_units_still_on_the_shelf_go_back_normally(self):
        """Before anything is sold, each supplier's units are his own: the ordinary return is untouched."""
        r = self.give_back(self.s1, 10)
        self.assertEqual((r["total"], self.shelf()), (10000, 10))
        self.assertEqual(self.balance(self.s1), 0)
