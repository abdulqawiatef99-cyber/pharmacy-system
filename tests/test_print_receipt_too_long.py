"""Review of PR 703, owner 8 Dec: the sale receipt answered every printer failure with «الإيصال لم يطبع», so a
receipt refused for being too long sent the cashier to check power and paper for a paper that would never fit.
The refusal now has its own sentence on the sale receipt path; every other printer failure keeps its message.

Synthetic data only."""
import unittest
from decimal import Decimal
from unittest import mock

from app.catalog import service as cat
from app.core.messages import MESSAGES
from app.inventory import service as inv
from app.printing import escpos, settings as rs
from app.printing import service as printing
from app.sales.cash import CashDrawer
from app.sales.service import Sales
from tests.helpers import DBTestCase

GENERIC = MESSAGES["print.receipt_failed"]["ar"]


class ReceiptCase(DBTestCase):
    """One completed cash sale and a receipt printer that is configured (and, on this machine, unreachable)."""

    def setUp(self):
        super().setUp()
        item = cat.create_item(self.db, self.ctx, {"name_en": "Panadol 500mg 24 tab", "public_price": 4000})
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=3, movement_type="opening",
                              unit_cost=Decimal("20"))
        CashDrawer(self.db).open(self.ctx, 0)
        s = Sales(self.db)
        self.sid = s.create(self.ctx)
        line = s.add_line(self.ctx, self.sid, item, units=1)
        found = s.safety_check(self.ctx, self.sid)
        s.complete(self.ctx, self.sid, paid_cash=line["total"],
                   safety_decisions={i: "x" for i in range(len(found))})
        rs.save(self.db, self.ctx, {"receipt_target": "tcp:127.0.0.1:9100"})
        if not escpos.shaping_available():
            # Windows CI has no raqm: render_receipt would refuse before the printer path under test is reached,
            # so a plain 400-dot picture stands in for the receipt there (Linux keeps the real drawing).
            from PIL import Image
            p = mock.patch.object(escpos, "render_receipt", side_effect=lambda *a, **k: Image.new("1", (escpos.DOTS_80MM, 400), 1))
            p.start()
            self.addCleanup(p.stop)

    def audits(self, action, outcome):
        return self.db.one("SELECT count(*) FROM audit_log WHERE action=? AND json_extract(after_json,'$.outcome')=?",
                           (action, outcome))[0]


class TestTooLongHasItsOwnSentence(ReceiptCase):
    def test_the_cashier_reads_the_length_not_the_generic_message(self):
        # the ceiling lowered so a normal sale receipt is past it: the refusal comes from check_length,
        # reached through receipt_job, exactly as a receipt of ~130 lines would be
        with mock.patch.object(escpos, "MAX_JOB_ROWS", 200):
            with self.assertRaises(printing.PrintFailed) as cm:
                printing.print_receipt(self.db, self.ctx, self.sid, target="tcp:127.0.0.1:9100")
        self.assertIn("أطول من الحد المسموح", cm.exception.message)
        self.assertIn("صفحة الفاتورة", cm.exception.message)
        self.assertNotEqual(cm.exception.message, GENERIC)
        self.assertNotIn("راجع الطابعة", cm.exception.message)          # not a power/paper problem
        self.assertEqual(self.audits("print.receipt", "not_printed"), 1)

    def test_the_checkout_screen_gets_the_length_message(self):
        sale = {"id": self.sid, "paid_cash": 4000, "kind": "store"}
        with mock.patch.object(escpos, "MAX_JOB_ROWS", 200):
            out = printing.checkout_devices(self.db, self.ctx, sale, receipt=True)
        self.assertEqual(out["receipt"], "failed")
        self.assertIn("أطول من الحد المسموح", out["message"])
        self.assertEqual(self.db.one("SELECT status FROM sales WHERE id=?", (self.sid,))["status"], "completed")

    def test_the_refusal_is_still_a_printer_error(self):
        # every other `except PrinterError` in the program must keep catching it
        self.assertTrue(issubclass(escpos.PrinterTooLong, escpos.PrinterError))
        self.assertEqual(escpos.PrinterTooLong("x", rows=5, limit=1).limit, 1)


class TestOtherErrorsKeepTheirMessage(ReceiptCase):
    def test_a_printer_that_is_off_still_says_check_the_printer(self):
        with mock.patch.object(escpos, "send", side_effect=escpos.PrinterError("off")):
            with self.assertRaises(printing.PrintFailed) as cm:
                printing.print_receipt(self.db, self.ctx, self.sid, target="tcp:127.0.0.1:9100")
        self.assertEqual(cm.exception.message, GENERIC)
        self.assertIn("راجع الطابعة", cm.exception.message)
        self.assertEqual(self.audits("print.receipt", "not_printed"), 1)

    def test_a_missing_printer_keeps_its_own_code_and_message(self):
        rs.save(self.db, self.ctx, {"receipt_target": "browser"})
        with self.assertRaises(printing.PrintFailed) as cm:
            printing.print_receipt(self.db, self.ctx, self.sid, target="none")
        self.assertEqual(cm.exception.code, "no_printer")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
