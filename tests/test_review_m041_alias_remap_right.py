"""Review full-2026-12-04, M-041 (P2, security): a user with purchases.create alone could re-point an existing
supplier alias to another item from the purchase screen (remember_name -> add_alias), and every later invoice
line for that supplier name then landed on the wrong item. Re-pointing now needs a catalogue right (items.write);
adding a new name from the purchase screen still needs only purchases.create. Fails on develop 3670561."""
import unittest

from app.catalog import service as cat
from app.core import accounts
from app.core.errors import Forbidden
from app.procurement import purchase_plan as pp
from tests.helpers import DBTestCase


class TestAliasRemapRight(DBTestCase):
    def setUp(self):
        super().setUp()
        self.a = cat.create_item(self.db, self.ctx, {"name_en": "Panadol 500mg 24 tab"})
        self.b = cat.create_item(self.db, self.ctx, {"name_en": "Cataflam 50mg 20 tab"})
        self.supplier = cat.create_supplier(self.db, self.ctx, name="Synthetic supplier")
        cat.add_alias(self.db, self.ctx, self.a, "بنادول ٥٠٠ مورد", supplier_id=self.supplier)
        accounts.add_user(self.db, self.ctx, username="asst", full_name="a",
                          password="Assist-Pass-2026", role_code="assistant")
        self.actx = self.login("asst", "Assist-Pass-2026")

    def alias_item(self):
        return self.db.one("SELECT item_id FROM item_aliases WHERE org_id=? AND supplier_key=? AND alias_norm=?",
                           (self.ctx.org_id, self.supplier, "بنادول 500 مورد"))["item_id"]

    def test_the_purchase_screen_alone_cannot_re_point_an_existing_alias(self):
        with self.assertRaises(Forbidden):
            pp.remember_name(self.db, self.actx, self.supplier, self.b, "بنادول ٥٠٠ مورد")
        self.assertEqual(self.alias_item(), self.a)                 # the alias still means item A

    def test_a_new_name_from_the_purchase_screen_still_needs_only_purchases_create(self):
        pp.remember_name(self.db, self.actx, self.supplier, self.b, "كاتافلام ٥٠")
        self.assertEqual(self.alias_item(), self.a)                 # untouched
        row = self.db.one("SELECT item_id FROM item_aliases WHERE org_id=? AND supplier_key=? AND alias_norm=?",
                          (self.ctx.org_id, self.supplier, "كاتافلام 50"))
        self.assertEqual(row["item_id"], self.b)

    def test_an_owner_can_still_re_point_a_wrong_name(self):
        pp.remember_name(self.db, self.ctx, self.supplier, self.b, "بنادول ٥٠٠ مورد")
        self.assertEqual(self.alias_item(), self.b)


if __name__ == "__main__":
    unittest.main()
