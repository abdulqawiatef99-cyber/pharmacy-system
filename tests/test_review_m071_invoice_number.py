"""Review full-2026-12-04, M-071 (P2): the same supplier invoice could be entered twice by typing its number
with a trailing space or in Arabic-Indic digits, because the duplicate check compared the raw text. The two
rows then both reach approval and the supplier is paid twice. Synthetic data only; fails on develop 3670561."""
from app.catalog import service as cat
from app.core.errors import Conflict
from app.purchasing.service import Purchasing
from tests.helpers import DBTestCase


class TestSupplierInvoiceNumberIsOneNumber(DBTestCase):
    def setUp(self):
        super().setUp()
        self.p = Purchasing(self.db)
        self.sup = cat.create_supplier(self.db, self.ctx, name="ابن سينا")
        self.sup2 = cat.create_supplier(self.db, self.ctx, name="فارما أوفرسيز")

    def invoice(self, number, supplier=None):
        inv = self.p.create_manual(self.ctx, supplier_id=supplier or self.sup)
        v = self.p.get(self.ctx, inv)["invoice"]["version"]
        return self.p.update_header(self.ctx, inv, {"invoice_no": number}, v)

    def test_norm(self):
        from app.purchasing.service import norm_invoice_no
        self.assertEqual(norm_invoice_no(" ١٢٣ ٤٥ "), "12345")
        self.assertEqual(norm_invoice_no("ab-12 "), "AB-12")
        self.assertEqual(norm_invoice_no(None), "")

    def test_a_trailing_space_is_the_same_invoice(self):
        first = self.invoice("12345")
        self.assertEqual(first["invoice"]["invoice_no"], "12345")
        self.assertEqual(self.p.duplicate_of(self.ctx, self.sup, "12345 "), first["invoice"]["id"])
        with self.assertRaises(Conflict) as caught:
            self.invoice("12345 ")
        self.assertEqual(caught.exception.code, "duplicate_invoice")

    def test_arabic_digits_are_the_same_invoice(self):
        first = self.invoice("12345")
        self.assertEqual(self.p.duplicate_of(self.ctx, self.sup, "١٢٣٤٥"), first["invoice"]["id"])
        with self.assertRaises(Conflict) as caught:
            self.invoice("١٢٣٤٥")
        self.assertEqual(caught.exception.code, "duplicate_invoice")

    def test_a_different_number_is_accepted(self):
        self.invoice("12345")
        self.assertEqual(self.invoice("12346")["invoice"]["invoice_no"], "12346")

    def test_the_same_number_at_another_supplier_is_accepted(self):
        self.invoice("12345")
        self.assertEqual(self.invoice("12345", supplier=self.sup2)["invoice"]["invoice_no"], "12345")
