"""Batch two: the label settings and the calibration screen speak in sentences too.

Every one of these is read by the owner on the settings screen, so each message names the field
or the section it is about and says what to do next.
"""
import unittest
from decimal import Decimal

from app.catalog import service as cat
from app.core.errors import ValidationFailed
from app.core.messages import MESSAGES
from app.inventory import service as inv
from app.printing import service as printing
from app.printing import settings as print_settings
from app.sales.cash import CashDrawer
from app.sales.service import Sales
from tests.helpers import DBTestCase


class Printing(DBTestCase):
    def setUp(self):
        super().setUp()
        self.item = cat.create_item(self.db, self.ctx, {"name_en": "Panadol 500mg 24 tab", "public_price": 4000})
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=self.item, qty_delta=3, movement_type="opening",
                              unit_cost=Decimal("20"))
        print_settings.save(self.db, self.ctx, {"label_lang": "tspl", "label_target": "win:Xprinter XP-365B"})
        CashDrawer(self.db).open(self.ctx, 0)

    def said(self, fn, *a, **kw):
        with self.assertRaises(ValidationFailed) as e:
            fn(*a, **kw)
        return str(e.exception)

    def test_a_draft_has_nothing_to_print(self):
        sid = Sales(self.db).create(self.ctx)
        self.assertEqual(self.said(printing.print_receipt, self.db, self.ctx, sid),
                         MESSAGES["print.receipt_not_completed"]["ar"])

    def test_the_label_count_says_the_range(self):
        said = self.said(printing.print_labels, self.db, self.ctx, [(self.item, 501)], target="win:FAKE-80")
        self.assertEqual(said, MESSAGES["print.label_count_too_many"]["ar"].format(max=500))
        self.assertIn("500", said)

    def test_the_label_count_refusals_name_the_field_only_where_the_field_is(self):
        # the bulk button sends one label per item and has no count field: its refusal never says «العدد»
        self.assertNotIn("العدد", MESSAGES["print.label_count_too_many"]["ar"])
        self.assertIn("العدد", MESSAGES["print.label_count_invalid"]["ar"])
        empty = self.said(printing.print_labels, self.db, self.ctx, [], target="win:FAKE-80")
        self.assertEqual(empty, MESSAGES["print.labels_no_items"]["ar"])
        bad = self.said(printing.print_labels, self.db, self.ctx, [(self.item, "2")], target="win:FAKE-80")
        self.assertEqual(bad, MESSAGES["print.label_count_invalid"]["ar"])

    def test_the_printer_type_is_asked_for_on_the_screen(self):
        print_settings.save(self.db, self.ctx, {"label_lang": "browser"})
        self.assertEqual(self.said(printing.print_label_test, self.db, self.ctx, {}),
                         MESSAGES["print.label_type_required"]["ar"])

    def test_the_resolution_says_203_or_300(self):
        said = self.said(printing.print_label_test, self.db, self.ctx, {"label_dpi": 250})
        self.assertEqual(said, MESSAGES["print.label_dpi_invalid"]["ar"])
        self.assertIn("203", said)

    def test_the_gap_says_the_range(self):
        self.assertEqual(self.said(printing.print_label_test, self.db, self.ctx, {"label_gap": 11}),
                         MESSAGES["print.label_gap_invalid"]["ar"])

    def test_a_missing_label_printer_is_asked_for(self):
        self.assertEqual(self.said(printing.print_label_test, self.db, self.ctx, {"label_target": ""}),
                         MESSAGES["print.label_printer_required"]["ar"])

    def test_the_windows_driver_needs_a_windows_printer(self):
        self.assertEqual(self.said(printing.print_label_test, self.db, self.ctx,
                                   {"label_lang": "driver", "label_target": "tcp:127.0.0.1:9100"}),
                         MESSAGES["print.label_driver_needs_windows"]["ar"])

    def test_the_alternative_send_methods_are_tspl_only(self):
        self.assertEqual(self.said(printing.print_label_test, self.db, self.ctx,
                                   {"label_lang": "zpl", "label_target": "tcp:127.0.0.1:9100",
                                    "label_variant": "tear"}),
                         MESSAGES["print.label_variant_tspl_only"]["ar"])

    def test_calibration_with_the_windows_driver_says_where_to_calibrate(self):
        self.assertEqual(self.said(printing.calibrate_labels, self.db, self.ctx,
                                   {"label_lang": "driver", "label_target": "win:Xprinter XP-365B"}),
                         MESSAGES["print.calibrate_in_windows"]["ar"])

    def test_calibration_needs_a_tspl_printer(self):
        self.assertEqual(self.said(printing.calibrate_labels, self.db, self.ctx,
                                   {"label_lang": "zpl", "label_target": "tcp:127.0.0.1:9100"}),
                         MESSAGES["print.calibrate_tspl_only"]["ar"])

    def test_calibration_asks_for_a_known_method(self):
        self.assertEqual(self.said(printing.calibrate_labels, self.db, self.ctx,
                                   {"label_lang": "tspl", "label_target": "win:Xprinter XP-365B", "mode": "weird"}),
                         MESSAGES["print.calibrate_mode_invalid"]["ar"])

    def test_calibration_asks_for_a_gap_of_one_millimetre(self):
        self.assertEqual(self.said(printing.calibrate_labels, self.db, self.ctx,
                                   {"label_lang": "tspl", "label_target": "win:Xprinter XP-365B",
                                    "mode": "sized", "label_gap": 0}),
                         MESSAGES["print.calibrate_needs_gap"]["ar"])


class TheSourceItself(unittest.TestCase):
    def test_the_label_settings_carry_no_inline_arabic_refusal(self):
        import inspect
        for fn in (printing.print_labels, printing._label_cfg, printing.print_label_test, printing.calibrate_labels):
            self.assertNotIn('ValidationFailed("', inspect.getsource(fn), fn.__name__)


if __name__ == "__main__":
    unittest.main()
