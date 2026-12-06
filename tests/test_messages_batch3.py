"""Batch three: the items screen and the suppliers screen.

Each refusal names the field or the screen it is about, and says what to do next. Nothing here
shows the cashier a database key or a raw exception.
"""
import unittest
from decimal import Decimal

from app.catalog import service as cat
from app.core.errors import Conflict, NotFound, ValidationFailed
from app.core.messages import MESSAGES
from app.inventory import service as inv
from tests.helpers import DBTestCase


class Catalog(DBTestCase):
    def said(self, exc, fn, *a, **kw):
        with self.assertRaises(exc) as e:
            fn(*a, **kw)
        return str(e.exception)

    def test_the_supplier_name_is_required(self):
        self.assertEqual(self.said(ValidationFailed, cat.create_supplier, self.db, self.ctx, name=" "),
                         MESSAGES["catalog.supplier_name_required"]["ar"])

    def test_the_supplier_discount_says_the_range(self):
        self.assertEqual(self.said(ValidationFailed, cat.create_supplier, self.db, self.ctx, name="شركة النيل",
                                   base_discount_local_bp=20000),
                         MESSAGES["catalog.supplier_discount_invalid"]["ar"])

    def test_a_repeated_supplier_points_at_the_existing_one(self):
        cat.create_supplier(self.db, self.ctx, name="شركة النيل")
        self.assertEqual(self.said(Conflict, cat.create_supplier, self.db, self.ctx, name="شركة النيل"),
                         MESSAGES["catalog.supplier_exists"]["ar"])

    def test_a_missing_supplier_says_to_reload(self):
        self.assertEqual(self.said(NotFound, cat.get_supplier, self.db, self.ctx, "no-such-supplier"),
                         MESSAGES["catalog.supplier_not_found"]["ar"])

    def test_a_bad_number_names_the_field_the_owner_sees(self):
        said = self.said(ValidationFailed, cat.create_item, self.db, self.ctx,
                         {"name_en": "Panadol 500mg 24 tab", "vat_bp": "abc"})
        self.assertEqual(said, MESSAGES["catalog.field_invalid"]["ar"].format(field="الضريبة"))
        self.assertIn("الضريبة", said)
        self.assertNotIn("vat_bp", said)

    def test_the_pack_size_says_one_or_more(self):
        self.assertEqual(self.said(ValidationFailed, cat.create_item, self.db, self.ctx,
                                   {"name_en": "Panadol 500mg 24 tab", "pack_size": 0}),
                         MESSAGES["catalog.pack_size_invalid"]["ar"])

    def test_a_negative_price_is_refused_in_words(self):
        self.assertEqual(self.said(ValidationFailed, cat.create_item, self.db, self.ctx,
                                   {"name_en": "Panadol 500mg 24 tab", "public_price": -1}),
                         MESSAGES["catalog.price_negative"]["ar"])

    def test_the_item_needs_a_name(self):
        self.assertEqual(self.said(ValidationFailed, cat.create_item, self.db, self.ctx, {"public_price": 100}),
                         MESSAGES["catalog.item_name_required"]["ar"])

    def test_a_duplicate_item_points_at_the_existing_one(self):
        cat.create_item(self.db, self.ctx, {"name_en": "Panadol 500mg 24 tab", "public_price": 4000})
        self.assertEqual(self.said(Conflict, cat.create_item, self.db, self.ctx,
                                   {"name_en": "Panadol 500mg 24 tab", "public_price": 4100}, force=True),
                         MESSAGES["catalog.item_exists"]["ar"])

    def test_a_used_code_says_what_to_write_instead(self):
        cat.create_item(self.db, self.ctx, {"name_en": "Panadol 500mg 24 tab", "code": "P-1", "public_price": 4000})
        self.assertEqual(self.said(Conflict, cat.create_item, self.db, self.ctx,
                                   {"name_en": "Panadol Extra 24 tab", "code": "P-1", "public_price": 4000}),
                         MESSAGES["catalog.code_used"]["ar"])

    def test_the_pack_size_of_an_item_with_stock_is_locked(self):
        it = cat.create_item(self.db, self.ctx, {"name_en": "Panadol 500mg 24 tab", "public_price": 4000})
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=it, qty_delta=3, movement_type="opening",
                              unit_cost=Decimal("20"))
        self.assertEqual(self.said(Conflict, cat.update_item, self.db, self.ctx, it, {"pack_size": 20}),
                         MESSAGES["catalog.pack_size_locked"]["ar"])

    def test_an_edit_that_duplicates_another_item_says_which_way_out(self):
        cat.create_item(self.db, self.ctx, {"name_en": "Panadol 500mg 24 tab", "public_price": 4000})
        other = cat.create_item(self.db, self.ctx, {"name_en": "Panadol Extra 24 tab", "public_price": 4000})
        self.assertEqual(self.said(Conflict, cat.update_item, self.db, self.ctx, other,
                                   {"name_en": "Panadol 500mg 24 tab"}),
                         MESSAGES["catalog.item_duplicate_on_edit"]["ar"])

    def test_clearing_the_name_on_an_edit_is_refused_in_words(self):
        it = cat.create_item(self.db, self.ctx, {"name_en": "Panadol 500mg 24 tab", "public_price": 4000})
        self.assertEqual(self.said(ValidationFailed, cat.update_item, self.db, self.ctx, it,
                                   {"name_en": "", "name_ar": ""}),
                         MESSAGES["catalog.item_name_required"]["ar"])


class TheSourceItself(unittest.TestCase):
    def test_the_items_and_suppliers_modules_carry_no_inline_arabic_refusal(self):
        import inspect, re
        arabic_raise = re.compile(r'(ValidationFailed|Conflict|NotFound|Forbidden)\("\s*[^"\n]*[\u0600-\u06FF]')
        for fn in (cat.create_supplier, cat.get_supplier, cat.create_item, cat.update_item, cat._clean_item):
            self.assertIsNone(arabic_raise.search(inspect.getsource(fn)), fn.__name__)


if __name__ == "__main__":
    unittest.main()
