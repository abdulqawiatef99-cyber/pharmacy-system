"""Review full-2026-12-04, M-037 (P2): a product whose name starts like a footer word («Total Care cream»)
was dropped from the imported invoice with no message, and its total then became the declared total, so the
real footer was ignored. Synthetic data only; fails on develop 3670561."""
import unittest
from decimal import Decimal

from app.purchasing.importers.table import grid_to_invoice

HEAD = ["الصنف", "الكمية", "السعر", "الاجمالي"]


class TestFooterWordName(unittest.TestCase):
    def test_a_product_named_like_a_footer_word_stays_a_line(self):
        ex = grid_to_invoice([HEAD,
                              ["Total Care cream", 2, 50, 100],
                              ["Panadol", 3, 20, 60],
                              ["الاجمالي", "", "", 160]])
        self.assertEqual([l.raw_name for l in ex.lines], ["Total Care cream", "Panadol"])
        self.assertEqual(ex.declared_total, Decimal("160"))       # the real footer, not the product's line

    def test_the_footer_is_still_read_as_the_footer(self):
        ex = grid_to_invoice([HEAD,
                              ["Panadol", 3, 20, 60],
                              ["الاجمالي", "", "", 60]])
        self.assertEqual(len(ex.lines), 1)
        self.assertEqual(ex.declared_total, Decimal("60"))

    def test_a_product_with_a_quantity_and_a_total_but_no_price_is_still_a_line(self):
        # the importer accepts a sheet with no price column (test_invoice_corpus.py:164): the line total is
        # the only money on the row, and the row is still an item (M-037)
        ex = grid_to_invoice([["الصنف", "الكمية", "الاجمالي"],
                              ["Total Care cream", 2, 108],
                              ["Panadol", 3, 60],
                              ["الاجمالي", "", 168]])
        self.assertEqual([l.raw_name for l in ex.lines], ["Total Care cream", "Panadol"])
        self.assertEqual(ex.declared_total, Decimal("168"))

    def test_a_footer_named_a_total_word_with_numbers_in_every_column_stays_a_footer(self):
        # a merged cell repeats the total under the quantity and the price: it is still the footer (M-037)
        ex = grid_to_invoice([HEAD,
                              ["Panadol", 3, 20, 60],
                              ["الاجمالي", 60, 60, 60]])
        self.assertEqual([l.raw_name for l in ex.lines], ["Panadol"])
        self.assertEqual(ex.declared_total, Decimal("60"))

    def test_a_footer_with_its_total_under_the_quantity_column_is_still_a_footer(self):
        ex = grid_to_invoice([HEAD,
                              ["Panadol", 3, 20, 60],
                              ["الاجمالي", 60, "", ""]])
        self.assertEqual(len(ex.lines), 1)
        self.assertEqual(ex.declared_total, Decimal("60"))
