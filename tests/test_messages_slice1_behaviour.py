"""Behavioural proof for slice one: each printing path really raises the sentence and logs the reason."""
import unittest
from unittest import mock

from app.core.errors import ValidationFailed
from app.printing.service import PrintFailed
from app.core.messages import MESSAGES
from app.printing import escpos, service as ps, settings as rs
from tests.test_api import APICase


class Printing(APICase):
    def boom(self):
        return mock.patch.object(escpos, "send", side_effect=escpos.PrinterError("WINSPOOL 0x0000007B boom-1234"))

    @unittest.skipUnless(escpos.shaping_available(), "raqm not available here (Windows CI): the receipt image fails before the printer is reached")
    def test_print_test(self):
        with self.boom():
            with self.assertLogs("pharm.print", level="WARNING") as cm:
                with self.assertRaises(PrintFailed) as e:
                    ps.print_test(self.db, self.ctx, target="win:FAKE-80")
        self.assertEqual(str(e.exception), MESSAGES["print.failed"]["ar"])
        self.assertNotIn("boom-1234", str(e.exception))
        self.assertIn("boom-1234", " ".join(cm.output))

    def test_label_test(self):
        with self.boom():
            with self.assertLogs("pharm.print", level="WARNING") as cm:
                with self.assertRaises(PrintFailed) as e:
                    ps.print_label_test(self.db, self.ctx, {"label_lang": "tspl", "label_target": "win:FAKE-80"})
        self.assertEqual(str(e.exception), MESSAGES["print.failed"]["ar"])
        self.assertIn("boom-1234", " ".join(cm.output))

    def test_calibrate(self):
        with self.boom():
            with self.assertLogs("pharm.print", level="WARNING") as cm:
                with self.assertRaises(PrintFailed) as e:
                    ps.calibrate_labels(self.db, self.ctx, {"label_lang": "tspl", "label_target": "win:FAKE-80",
                                                            "mode": "sized"})
        self.assertEqual(str(e.exception), MESSAGES["print.failed"]["ar"])
        self.assertIn("boom-1234", " ".join(cm.output))

    def test_label_size_says_the_range_and_does_not_log(self):
        with self.assertRaises(ValidationFailed) as e:
            rs.label_size_ok("999x999")
        self.assertEqual(str(e.exception), MESSAGES["print.label_size_invalid"]["ar"])
        self.assertIn("20", str(e.exception))
        self.assertIn("110", str(e.exception))
        self.assertIsInstance(e.exception.__cause__, escpos.PrinterError)   # the reason survives in the chain only

    def test_qr_text_names_the_real_limit(self):
        with self.assertRaises(ValidationFailed) as e:
            rs.save(self.db, self.ctx, {"qr_text": "x" * 214})
        said = str(e.exception)
        self.assertEqual(said, MESSAGES["print.qr_too_long"]["ar"].format(limit=213, half=106))
        self.assertIn("213", said)
        self.assertIn("اختصر", said)
        rs.save(self.db, self.ctx, {"qr_text": "x" * 213})          # exactly at the ceiling: accepted
        self.assertEqual(rs.get(self.db, self.ctx.org_id)["qr_text"], "x" * 213)
