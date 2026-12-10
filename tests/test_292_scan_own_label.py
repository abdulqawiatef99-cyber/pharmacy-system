"""#292: a label the program printed for an item with no barcode and no code scans back to that item.

label_value() puts the last 12 characters of the item's id in the bars of such a label. Scanning it found nothing,
so the cashier could not sell from a label the program itself printed. Synthetic data only."""
from app.catalog import search as s, service as cat
from app.catalog.search import layout_variants
from app.printing import labels
from tests.helpers import DBTestCase


class ScanOwnLabel(DBTestCase):
    def setUp(self):
        super().setUp()
        self.i = cat.create_item(self.db, self.ctx, {"name_en": "Nocode 5mg 10 tab", "pack_size": 1, "public_price": 1000})
        it = dict(self.db.one("SELECT * FROM items WHERE id=?", (self.i,)))
        self.value = labels.label_value(it, [])
        self.assertEqual(self.value, self.i[-12:])                      # the label the program prints today

    def found(self, q, ctx=None):
        return [r["id"] for r in s.search(self.db, ctx or self.ctx, q)["items"]]

    def test_the_printed_value_finds_its_item(self):
        self.assertEqual(self.found(self.value), [self.i])

    def test_scanned_with_caps_lock_or_the_arabic_keyboard(self):
        self.assertEqual(self.found(self.value.upper()), [self.i])
        arabic = layout_variants(self.value)[0] if any(c in "abcdef" for c in self.value) else self.value
        self.assertEqual(self.found(arabic), [self.i])
        # the Arabic keyboard's own digits, as some scanners send them
        indic = self.value.translate(str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩"))
        self.assertEqual(self.found(indic), [self.i])

    def test_a_key_that_is_no_items_finds_nothing(self):
        other = "0" * 12 if not self.i.endswith("0" * 12) else "1" * 12
        self.assertEqual(self.found(other), [])
        self.assertNotIn(self.i, self.found(self.value[:-1]))           # 11 characters: not a label key

    def test_another_pharmacys_item_is_not_found(self):
        from dataclasses import replace
        with self.db.transaction():
            self.db.execute("INSERT INTO organizations (id, org_type, name) VALUES ('another-org', 'pharmacy', 'x')")
        other = replace(self.ctx, org_id="another-org")
        self.assertEqual(self.found(self.value, other), [])               # the key is looked up in his own pharmacy
        self.assertEqual(self.found(self.value), [self.i])

    def test_a_real_barcode_of_twelve_digits_still_wins(self):
        upc = "036000291452"                                             # a real UPC-A (12 digits)
        other = cat.create_item(self.db, self.ctx, {"name_en": "Barcoded 1mg 10 tab", "pack_size": 1,
                                                    "public_price": 1000}, barcodes=[upc])
        self.assertEqual(self.found(upc), [other])

    def test_a_hidden_item_stays_hidden_from_staff(self):
        from app.core import accounts
        with self.db.transaction():
            self.db.execute("UPDATE items SET hidden=1 WHERE id=?", (self.i,))
        accounts.add_user(self.db, self.ctx, username="asst", full_name="a", password="Assist-Pass-2026",
                          role_code="assistant")
        self.assertEqual(self.found(self.value, self.login("asst", "Assist-Pass-2026")), [])
        self.assertEqual(self.found(self.value), [self.i])

    def test_an_item_with_a_barcode_or_code_keeps_its_own_label(self):
        coded = cat.create_item(self.db, self.ctx, {"name_en": "Coded 2mg 10 tab", "pack_size": 1, "public_price": 1000,
                                                    "code": "4321"})
        it = dict(self.db.one("SELECT * FROM items WHERE id=?", (coded,)))
        self.assertEqual(labels.label_value(it, []), "4321")
        self.assertEqual(self.found("4321"), [coded])

    def test_two_items_on_one_key_pick_neither(self):
        # ids end in 62 random bits, so this needs a hand-made id; the scan must not pick one in silence
        from unittest import mock
        import app.catalog.service as catsvc
        twin = "00000000-0000-7000-8000-" + self.value
        real = catsvc.new_id
        ids = iter([twin])
        with mock.patch.object(catsvc, "new_id", side_effect=lambda: next(ids, None) or real()):
            made = cat.create_item(self.db, self.ctx, {"name_en": "Twin 1mg 10 tab", "pack_size": 1, "public_price": 1000})
        self.assertEqual(made, twin)
        self.assertEqual(self.found(self.value), [])
