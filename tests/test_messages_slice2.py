"""Slice two, batch one: the four printing paths that used to show the printer's own error text.

Each one now logs the reason and raises a sentence from the dictionary; none of them puts a
spooler message on the cashier's screen. The behaviour is what matters here, not the source.
"""
from contextlib import ExitStack
import unittest
from decimal import Decimal
from unittest import mock

from app.catalog import service as cat
from app.core.errors import ValidationFailed
from app.core.messages import MESSAGES
from app.inventory import service as inv
from app.printing import escpos
from app.printing import service as printing
from app.printing import settings as print_settings
from app.sales.cash import CashDrawer
from app.sales.service import Sales
from tests.helpers import DBTestCase

BOOM = "WINSPOOL 0x0000007B boom-2460"


def _no_raqm_render():
    """Windows CI has no raqm, so render_receipt refuses before the printer is reached; these tests are about
    what happens AFTER the printer fails, so a plain image stands in for the receipt there (Linux keeps the real one)."""
    from contextlib import nullcontext
    from PIL import Image
    if escpos.shaping_available():
        return nullcontext()
    return mock.patch.object(escpos, "render_receipt", side_effect=lambda *a, **k: Image.new("1", (576, 24), 1))


class Printing(DBTestCase):
    def setUp(self):
        super().setUp()
        self.item = cat.create_item(self.db, self.ctx, {"name_en": "Panadol 500mg 24 tab", "public_price": 4000})
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=self.item, qty_delta=3, movement_type="opening",
                              unit_cost=Decimal("20"))
        print_settings.save(self.db, self.ctx, {"label_lang": "tspl", "label_target": "win:FAKE-80"})
        CashDrawer(self.db).open(self.ctx, 0)
        s = Sales(self.db)
        self.sid = s.create(self.ctx)
        d = s.add_line(self.ctx, self.sid, self.item, units=1)
        f = s.safety_check(self.ctx, self.sid)
        s.complete(self.ctx, self.sid, paid_cash=d["total"], safety_decisions={i: "x" for i in range(len(f))})

    def boom(self):
        stack = ExitStack()
        stack.enter_context(_no_raqm_render())
        stack.enter_context(mock.patch.object(escpos, "send", side_effect=escpos.PrinterError(BOOM)))
        return stack

    def test_the_sale_receipt_says_it_did_not_print_and_logs_why(self):
        with self.boom():
            with self.assertLogs("pharm.print", level="WARNING") as cm:
                with self.assertRaises(printing.PrintFailed) as e:
                    printing.print_receipt(self.db, self.ctx, self.sid, target="win:FAKE-80")
        said = str(e.exception)
        self.assertEqual(said, MESSAGES["print.receipt_failed"]["ar"])
        self.assertNotIn("WINSPOOL", said)
        self.assertIn(BOOM, " ".join(cm.output))

    def test_the_checkout_message_is_the_same_sentence(self):
        sale = Sales(self.db).get(self.ctx, self.sid)
        with mock.patch.object(printing, "_receipt_destination", return_value="win:FAKE-80"):
            with self.boom():
                out = printing.checkout_devices(self.db, self.ctx, sale, receipt=True)
        self.assertEqual(out["message"], MESSAGES["print.receipt_failed"]["ar"])
        self.assertNotIn("WINSPOOL", out["message"] or "")

    def test_the_checkout_message_for_any_other_device_failure_is_a_sentence_too(self):
        sale = Sales(self.db).get(self.ctx, self.sid)
        with mock.patch.object(printing, "_receipt_destination", return_value="win:FAKE-80"), \
                mock.patch.object(printing, "_kick", side_effect=RuntimeError("spooler-2460")):
            out = printing.checkout_devices(self.db, self.ctx, sale, receipt=False)
        self.assertEqual(out["message"], MESSAGES["print.checkout_devices_failed"]["ar"])

    def test_the_drawer_says_it_did_not_open_and_logs_why(self):
        with self.boom():
            with self.assertLogs("pharm.print", level="WARNING") as cm:
                with self.assertRaises(printing.PrintFailed) as e:
                    printing.open_drawer(self.db, self.ctx, "فكة", target="win:FAKE-80")
        said = str(e.exception)
        self.assertEqual(said, MESSAGES["print.drawer_failed"]["ar"])
        self.assertNotIn("WINSPOOL", said)
        self.assertIn(BOOM, " ".join(cm.output))

    def test_the_drawer_from_browser_printing_says_what_to_change(self):
        with self.assertRaises(printing.PrintFailed) as e:
            printing.open_drawer(self.db, self.ctx, "فكة", target="none")
        self.assertEqual(str(e.exception), MESSAGES["print.drawer_browser"]["ar"])

    def test_the_drawer_asks_for_a_reason_in_words(self):
        with self.assertRaises(ValidationFailed) as e:
            printing.open_drawer(self.db, self.ctx, "")
        self.assertEqual(str(e.exception), MESSAGES["print.drawer_reason_required"]["ar"])

    def test_the_labels_say_they_did_not_print_and_log_why(self):
        from PIL import Image
        one = Image.new("1", (10, 10), 1)
        with mock.patch("app.printing.labels.render_label", return_value=(one, set())), self.boom():
            with self.assertLogs("pharm.print", level="WARNING") as cm:
                with self.assertRaises(printing.PrintFailed) as e:
                    printing.print_labels(self.db, self.ctx, [(self.item, 1)], target="win:FAKE-80")
        said = str(e.exception)
        self.assertEqual(said, MESSAGES["print.labels_failed"]["ar"])
        self.assertNotIn("WINSPOOL", said)
        self.assertIn(BOOM, " ".join(cm.output))

    def test_the_labels_ask_for_items_in_words(self):
        with self.assertRaises(ValidationFailed) as e:
            printing.print_labels(self.db, self.ctx, [("no-such-item", 1)], target="win:FAKE-80")
        self.assertEqual(str(e.exception), MESSAGES["print.items_required"]["ar"])


class TheSourceItself(unittest.TestCase):
    def test_no_printing_path_puts_the_printer_text_on_the_screen(self):
        import inspect
        for fn in (printing.print_receipt, printing.checkout_devices, printing.open_drawer, printing.print_labels):
            src = inspect.getsource(fn)
            self.assertNotIn("str(e) + ", src, fn.__name__)
            self.assertNotIn('out["message"] = str(e)', src, fn.__name__)

    def test_every_one_of_the_four_paths_logs(self):
        import inspect
        for fn in (printing.print_receipt, printing.checkout_devices, printing.open_drawer, printing.print_labels):
            self.assertIn("log.", inspect.getsource(fn), fn.__name__)


if __name__ == "__main__":
    unittest.main()
