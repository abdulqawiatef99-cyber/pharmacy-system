"""A file that is no invoice opens no draft: a page, a drawing, a note, bytes named .csv, a workbook of something else.
Each one used to answer 201 and leave an empty draft purchase invoice and a stored file (security report, A4).
What still opens a draft: a file whose lines were not read but whose head or table was, and a photo or a PDF, which the
draft shows beside its lines for a person to type from. Invented data only."""
import io
import random
import unittest
from unittest import mock

from app.core import accounts
from app.core.messages import MESSAGES
from app.purchasing.importers import ai_vision, files
from app.purchasing.model import ExtractedInvoice
from app.purchasing.service import Purchasing
from tests.test_api import APICase, H

try:
    import reportlab  # noqa: F401  (test-only: builds the sample PDF)
    HAS_REPORTLAB = True
except ImportError:
    HAS_REPORTLAB = False


def xlsx(*rows):
    from openpyxl import Workbook
    wb = Workbook()
    for r in rows:
        wb.active.append(r)
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


def pdf(*lines):
    from reportlab.pdfgen import canvas
    b = io.BytesIO()
    c = canvas.Canvas(b)
    for n, line in enumerate(lines):
        c.drawString(60, 780 - 20 * n, line)
    c.save()
    return b.getvalue()


BINARY = random.Random(1).randbytes(300_000)
NO_INVOICE = {
    "x.html": b"<html><body><script>alert(1)</script></body></html>",
    "x.svg": b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"><rect/></svg>',
    "notes.txt": "اشتري لبن وعيش\nكلم الكهربائي".encode(),
    "nine.csv": bytes([0, 255, 3, 254, 5, 128, 200, 7, 9]),
    "binary.csv": BINARY,                                              # this one answered 500
    # a real page: a scrap of its style sheet was read as the supplier's name, and a day as the invoice's
    "page.html": b"\xef\xbb\xbf\n<!doctype html><style>.a{-vendor-x:1}</style><body data-vendor-id='7'>date: 12/12/2026</body>",
    "table.xls": "<table><tr><td>الصنف</td><td>الكمية</td></tr></table>".encode(),
    "empty.xlsx": xlsx(),
    "shopping.xlsx": xlsx(["لبن", 2], ["عيش", 5]),
    "titles.xlsx": xlsx(["الصنف", "الكمية", "الإجمالي"]),              # the titles of a table, and nothing under them
    "titles.csv": "الصنف;الكمية;الإجمالي\r\n;;\r\n ; ;\r\n".encode(),
}


def page(body, script=""):
    """A supplier's web page as sites write it."""
    return f"<!DOCTYPE html>\n<html>\n<head>\n<title>شركة تجربة</title>\n{script}\n</head>\n<body>\n{body}\n</body>\n</html>\n".encode()


# what such a page holds was read as the lines of an invoice: «cart.push(item», «<tr><td>Edge Tab 24&nbsp», «"name": "Edge Tab 24"»
PAGES = {
    "a cart.html": page("<h1>أهلا</h1>", "<script>\nfunction add(item, qty, price) {\n  cart.push(item, qty, price);\n}\n</script>"),
    "rows of a script.html": page("", '<script>\nvar rows = [\n["Item", "Qty", "Price", "Total"],\n["Edge Tab 24", 2, "32.00", "64.00"]\n];\n</script>'),
    "goods as json.html": page("", '<script>\n[\n{"name": "Edge Tab 24", "price": "32", "stock": 2},\n{"name": "Back Tab", "price": "9", "stock": 1}\n]\n</script>'),
    "cells and spaces.xls": page("<table>\n<tr><td>الصنف&nbsp;</td><td>الكمية&nbsp;</td><td>السعر&nbsp;</td></tr>\n"
                                 "<tr><td>Edge Tab 24&nbsp;</td><td>2&nbsp;</td><td>32&nbsp;</td></tr>\n</table>"),
    "news.html": page("<p>وصل الصنف, الكمية, السعر الجديد, والخصم</p>\n<p>من بكرة, إن شاء الله, في كل الفروع, كلها</p>"),
    "a word before it.html": "صفحة\n".encode() + page("", "<style>.a{-vendor-x:1}</style>"),
    "cut short.html": page("", "<script>\nfunction add(item, qty, price) {\n  cart.push(item, qty, price);\n")[:-20],
    "no declaration.xml": "<Invoice>\n<Line>item, qty, price</Line>\n<Line>Edge Tab 24, 2, 32</Line>\n</Invoice>\n".encode(),
}
HEAD_ONLY = {
    "titles and a number.xlsx": xlsx(["رقم الفاتورة: 77"], ["الصنف", "الكمية", "الإجمالي"]),
    "a row that was not read.csv": "الصنف;الكمية;الإجمالي\nEdge Tab 24;;\n".encode(),
    "number.csv": "رقم الفاتورة: 123\n".encode(),
    "supplier.xlsx": xlsx(["المورد: شركة تجربة للأدوية"], ["كشف"]),
    "day.csv": "تاريخ الفاتورة: 12/12/2026\n".encode(),
}


class TestOddFiles(APICase):
    def left(self):
        """Everything an import can leave behind."""
        n = {t: self.db.one(f"SELECT count(*) FROM {t}")[0] for t in
             ("purchase_invoices", "purchase_invoice_lines", "source_files", "audit_log", "branch_counters", "usage_counters")}
        up = self.tmp / "up"
        return n, sorted(p.name for p in up.rglob("*") if p.is_file()) if up.exists() else []

    def send(self, name, data, **headers):
        return self.c.post("/api/purchases/import", files={"file": (name, data)}, headers={**H, **headers})

    def test_a_file_that_is_no_invoice_is_refused_in_words_and_leaves_nothing(self):
        self.http_login()
        before = self.left()
        for name, data in {**NO_INVOICE, **PAGES}.items():
            with self.subTest(name):
                r = self.send(name, data)
                self.assertEqual((r.status_code, r.json()["error"]["code"]), (422, "not_an_invoice"))
                self.assertEqual(r.json()["error"]["message"], MESSAGES["purchase.file_not_invoice"]["ar"])
                self.assertEqual(self.left(), before)
        self.assertIn("ليس فاتورة", MESSAGES["purchase.file_not_invoice"]["ar"])
        english = self.send("x.html", NO_INVOICE["x.html"], **{"X-UI-Lang": "en"}).json()["error"]["message"]
        self.assertEqual(english, MESSAGES["purchase.file_not_invoice"]["en"])
        # and the next invoice takes the first number of the book: no refused file used one up
        self.assertEqual(self.send("number.csv", HEAD_ONLY["number.csv"]).json()["invoice"]["serial_no"], 1)

    def test_an_invoice_whose_head_was_read_still_opens_a_draft(self):
        self.http_login()
        for n, (name, data) in enumerate(HEAD_ONLY.items(), start=1):
            with self.subTest(name):
                r = self.send(name, data)
                self.assertEqual(r.status_code, 201, r.text)
                self.assertEqual((r.json()["lines"], self.left()[0]["purchase_invoices"]), ([], n))
                self.assertTrue(r.json()["invoice"]["source_file_id"])

    def test_an_invoice_that_begins_like_a_page_is_an_invoice(self):
        """A heading on top of a sheet may stand between the marks of a tag, or be a bold word: its lines are read."""
        self.http_login()
        for top in ("<< فاتورة مبيعات >>", "<فاتورة>", "< 2026 >", "<Alpha Trade>", "<b>Alpha</b>", "<Head & Body Care>", "<Style>", "<Script>"):
            with self.subTest(top):
                r = self.send("sheet.csv", f"{top};;\nالصنف;الكمية;الإجمالي\nEdge Tab 24;2;64\n".encode())
                self.assertEqual(r.status_code, 201, r.text)
                self.assertEqual([(x["raw_name"], x["qty"], x["line_total"]) for x in r.json()["lines"]], [("Edge Tab 24", 2, 6400)])

    def test_a_table_saved_on_an_old_mac_is_an_invoice(self):
        """Its lines end with a carriage return alone: this answered 500 too, and it is no reason to refuse it."""
        self.http_login()
        r = self.send("mac.csv", "رقم الفاتورة: M-1\r\rItem;Qty;Public Price;Net Price;Total\rEdge Tab 24;2;40;32;64\r".encode())
        self.assertEqual(r.status_code, 201, r.text)
        self.assertEqual([(x["qty"], x["line_total"]) for x in r.json()["lines"]], [(2, 6400)])
        self.assertEqual(r.json()["invoice"]["invoice_no"], "M-1")

    def test_a_photo_or_a_scan_of_which_nothing_was_read_waits_for_a_person(self):
        """The reading was paid for, and the draft shows the picture beside its lines."""
        accounts.set_entitlement(self.db, self.ctx.org_id, "ai_extraction")
        p = Purchasing(self.db, self.s, ai_extract=lambda d, m: ai_vision.from_json({"lines": []}, "f"))
        with mock.patch.object(files, "_read_pdf", return_value=([], [], False)):          # a scan: no text in it
            for name, data in (("photo.jpg", b"\xff\xd8\xff\xe0" + b"0" * 200), ("scan.pdf", b"%PDF-1.4 scan")):
                with self.subTest(name):
                    d = p.get(self.ctx, p.import_file(self.ctx, data, name))
                    self.assertEqual((d["invoice"]["status"], d["lines"]), ("draft", []))
                    self.assertTrue(d["invoice"]["source_file_id"])

    @unittest.skipUnless(HAS_REPORTLAB, "reportlab not installed (only needed to build the sample PDF)")
    def test_a_pdf_whose_text_was_not_understood_waits_for_a_person_too(self):
        """An unknown supplier's layout reads like this: it is no proof that the paper is no invoice."""
        self.http_login()
        r = self.send("supplier.pdf", pdf("Alpha Trade, Cairo", "Glutamex vial . . . . . 3 x 50", "Thank you for your trust"))
        self.assertEqual(r.status_code, 201, r.text)
        self.assertEqual((r.json()["lines"], r.json()["invoice"]["extraction_method"]), ([], "pdf_text"))

    def test_bytes_named_csv_are_refused_by_every_screen_that_reads_a_table(self):
        """The reader is one for the invoice, the supplier's list and the items: the same bytes answered 500 on each."""
        self.http_login()
        sup = self.db.one("SELECT id FROM suppliers")["id"]
        self.assertEqual(self.c.post("/api/procurement/lists/switch", json={"enabled": True}, headers=H).status_code, 200)
        for path, data in (("/api/procurement/lists/read", {"supplier_id": sup}), ("/api/imports", {})):
            with self.subTest(path):
                r = self.c.post(path, files={"file": ("binary.csv", BINARY)}, data=data, headers=H)
                self.assertEqual(r.status_code, 422, r.text)


class TestNothingRead(unittest.TestCase):
    def test_one_thing_read_is_enough(self):
        self.assertTrue(ExtractedInvoice(method="structured", warnings=["header_not_found"]).nothing_read())
        for field, value in (("supplier_name", "x"), ("invoice_no", "1"), ("invoice_date", "2026-12-12"), ("declared_total", 0)):
            self.assertFalse(ExtractedInvoice(method="structured", warnings=["header_not_found"], **{field: value}).nothing_read(), field)
        self.assertFalse(ExtractedInvoice(method="structured", warnings=["no_lines"]).nothing_read())     # a table not understood
        titles = {"method": "structured", "warnings": ["no_lines"], "titles_only": True}
        self.assertTrue(ExtractedInvoice(**titles).nothing_read())
        self.assertFalse(ExtractedInvoice(**titles, invoice_no="1").nothing_read())
