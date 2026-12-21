"""Whether this copy can join Arabic letters on the receipt, said by the program itself (جزء ج, 21/12).

The Windows installer carries the shaping library and smoke-tests for it; the in-app update path does not carry it.
So a pharmacy updated in place can print receipts with unjoined letters, and nothing in the repository can say
which of the two happened on his machine. The program now answers: its own health report and the printing screen
both carry whether the library is there and which version it is. It is a fact to read, not a failure to announce —
the receipt still prints either way.
"""
import secrets
from dataclasses import replace
from pathlib import Path
from unittest import mock

from starlette.testclient import TestClient

from app import config
from app.api.app import create_app
from app.core import security
from app.core import messages
from app.printing import escpos, service as print_service
from app.purchasing.service import Purchasing
from tests.helpers import DBTestCase

H = {"X-Requested-With": "pharm"}


class TestReceiptShapingHealth(DBTestCase):
    def setUp(self):
        super().setUp()
        self.s = replace(config.load(), upload_dir=self.tmp / "up", anthropic_api_key=None,
                         data_dir=self.tmp, backup_dir=self.tmp / "backups")
        (self.tmp / "up").mkdir(exist_ok=True)
        (self.tmp / "backups").mkdir(exist_ok=True)
        self.app = create_app(self.db, self.s, Purchasing(self.db, self.s))
        self.c = TestClient(self.app)
        # a password generated for this throwaway database and thrown away with it: nothing real is in this file
        self.pw = "test-only-" + secrets.token_hex(10)
        with self.db.transaction():
            self.db.execute("UPDATE users SET password_hash=? WHERE username='owner'",
                            (security.hash_password(self.pw),))
        self.c.post("/api/auth/login", json={"username": "owner", "password": self.pw}, headers=H)

    def health(self):
        r = self.c.get("/api/health", headers=H)
        self.assertEqual(r.status_code, 200, r.text[:300])
        return r.json()

    def test_the_health_report_says_what_this_machine_has(self):
        shaping = self.health()["receipt_shaping"]
        self.assertEqual(shaping["available"], escpos.shaping_available())
        self.assertEqual(shaping["version"], escpos.shaping_version())
        # the shape is always the same two fields, so a script or a person can read it either way
        self.assertIn("available", shaping)
        self.assertIn("version", shaping)
        self.assertIsInstance(shaping["available"], bool)
        self.assertTrue(shaping["version"] is None or isinstance(shaping["version"], str))

    def test_a_machine_without_the_library_reads_missing_and_not_an_error(self):
        with mock.patch.object(escpos.features, "check", return_value=False), \
                mock.patch.object(escpos.features, "version", return_value=None):
            h = self.health()
            printers = self.c.get("/api/print/printers", headers=H).json()
        self.assertEqual(h["receipt_shaping"], {"available": False, "version": None})
        self.assertFalse(printers["shaping"])
        self.assertIsNone(printers["shaping_version"])
        self.assertTrue(h["ok"])                     # the program is healthy: this is a fact, not a failure

    def test_a_receipt_that_cannot_be_drawn_says_the_library_is_the_reason(self):
        """The cashier used to be sent to the printer's power and paper for a library missing from the program.
        Now the cause has its own class and its own sentence, in his language and in English."""
        with mock.patch.object(escpos.features, "check", return_value=False):
            with self.assertRaises(escpos.ShapingMissing) as raised:
                escpos.render_receipt([("row", "الصنف", "10.00")])
        text = print_service.failure_text(raised.exception)
        self.assertEqual(text, messages.msg("print.receipt_shaping_missing"))
        self.assertNotEqual(text, messages.msg("print.receipt_failed"))
        self.assertIn("مكتبة تشكيل الحروف", text)
        self.assertNotIn("الورق", text)                    # not the printer's cable and paper
        self.assertIn("cannot join Arabic letters", messages.msg_en("print.receipt_shaping_missing"))
        # every other printer failure keeps the printer's own sentence
        self.assertEqual(print_service.failure_text(escpos.PrinterError("boom")),
                         messages.msg("print.receipt_failed"))

    def test_the_quiet_line_is_hidden_when_the_warning_already_says_it(self):
        """Two «غير متاح» in a row on the same screen: the bold warning carries the instruction, so the muted line
        only appears when there is no warning to read (جزء ج, 21/12)."""
        js = (Path(__file__).resolve().parent.parent / "app" / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn('${pr.shaping ? `<p class="muted">${SHAPING_LABEL}', js)

    def test_a_document_print_says_the_same_thing_in_arabic(self):
        """The return slip, the shift report and the supplier return raise with the helper too: before this they
        put the exception's own English text on an Arabic screen."""
        import inspect
        from app.printing import documents
        src = inspect.getsource(documents)
        self.assertIn("failure_text(e, str(e))", src)      # a plain printer failure keeps the printer's own words
        self.assertNotIn("PrintFailed(str(e))", src)
        # and the sentence no longer sends him to a screen that cannot fix it
        text = messages.msg("print.receipt_shaping_missing")
        self.assertNotIn("ثبّت", text)
        self.assertIn("صفحة الفاتورة", text)
        self.assertNotIn("install", messages.msg_en("print.receipt_shaping_missing"))

    def test_the_receipt_preview_says_the_library_and_not_the_printer(self):
        """The preview sits on the same screen that says the library is missing; it used to answer with the
        printer's cable and paper for the same cause."""
        import inspect
        src = inspect.getsource(print_service)
        self.assertIn('failure_text(exc, msg("print.failed"))', src)
        with mock.patch.object(escpos.features, "check", return_value=False):
            with self.assertRaises(escpos.ShapingMissing):
                escpos.render_receipt([("row", "الصنف", "10.00")])
        # the preview's own words for everything else stay exactly as they were
        self.assertEqual(print_service.failure_text(escpos.PrinterError("x"), messages.msg("print.failed")),
                         messages.msg("print.failed"))

    def test_the_printing_screen_is_told_the_same_fact(self):
        printers = self.c.get("/api/print/printers", headers=H).json()
        self.assertEqual(printers["shaping"], escpos.shaping_available())
        self.assertEqual(printers["shaping_version"], escpos.shaping_version())

    def test_an_older_pillow_without_a_version_reader_still_answers(self):
        with mock.patch.object(escpos.features, "version", side_effect=ValueError("unknown feature")):
            self.assertIsNone(escpos.shaping_version())
            self.assertIn("receipt_shaping", self.health())
