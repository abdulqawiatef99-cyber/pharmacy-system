"""The camera on the sale screen, the purchase invoice and the stock count is one reader and one flow.

The keyboard scanner's code already has a way into each screen (scan.js's onScan, the purchase-scan event, the
count's search box). The camera must arrive at that same place - not at a second flow with its own rules - and a
code that is on no item must be refused with a reason, never quietly matched to the nearest item.
"""
import re
import unittest
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent / "app" / "web"


class TestTheThreeScreensShareOneReader(unittest.TestCase):
    def setUp(self):
        self.js = (WEB / "app.js").read_text(encoding="utf-8")

    def test_no_screen_builds_a_detector_of_its_own(self):
        self.assertNotIn("new BarcodeDetector(", self.js)
        self.assertEqual(self.js.count("globalThis.PharmBarcode.watch("), 1)   # one card for the three screens

    def test_the_sale_screen_feeds_the_same_scan_the_scanner_feeds(self):
        self.assertIn('$("#posCam")', self.js)
        self.assertIn("onCode: (code, format) => takeCameraCode(code, format, (v) => POS.scan(v))", self.js)

    def test_the_purchase_screen_raises_the_same_event_the_scanner_raises(self):
        self.assertIn('$("#qaCam")', self.js)
        self.assertIn('new CustomEvent("purchase-scan", { detail: v })', self.js)

    def test_the_stock_count_puts_the_code_in_the_same_search_box(self):
        block = self.js[:self.js.index("let zeroNoteTimer")]
        block = block[block.rindex("const camera = {"):]
        self.assertIn("q.value = v; lookup()", block)
        self.assertIn('$("#cntCam")?.addEventListener("click", () => openCameraScan(camera))', block)

    def test_a_camera_code_is_checked_before_anything_is_searched_for_it(self):
        self.assertIn("function takeCameraCode(", self.js)
        self.assertIn("globalThis.PharmBarcode.plausible(v, format)", self.js)
        # all three screens go through it, so a half-read number never reaches a search
        self.assertIn("=> takeCameraCode(code, format, (v) => { if (!current()) return; q.value = v;", self.js)      # the stock count
        self.assertIn("=> takeCameraCode(code, format, (v) => POS.scan(v))", self.js)        # the sale screen
        self.assertIn("=> takeCameraCode(code, format, (v) => picker.dispatchEvent", self.js)  # the purchase invoice

    def test_a_scanned_code_is_looked_up_exactly(self):
        # the sale screen asks for scan=1 for a code that came off a barcode (or a full barcode typed in)
        self.assertIn("const scanOnly = given != null || /^\\d{8,}$/.test(v);", self.js)
        # and the count screen does the same for a barcode or a GS1 code
        self.assertIn('const scanOnly = /^\\d{8,}$/.test(v) || /\\(\\d{2}\\)/.test(v);', self.js)
        self.assertIn("&scan=1", self.js)

    def test_a_code_that_is_on_no_item_says_so_on_both_screens(self):
        self.assertGreaterEqual(self.js.count("الكود ليس على صنف"), 2)      # the sale screen and the count
        self.assertIn("هذا الكود المربع غير مسجل على أي صنف", self.js)      # a GS1 code nobody registered

    def test_the_camera_button_shares_the_search_row_and_measures_44(self):
        """390x650 is the phone this is for. A button in the search column cost a whole extra row and pushed the
        first invoice line off the screen (test_invoice_viewport); a floating one covered the total and an invoice
        row. It shares the field's row now, and it is 44x44 by measurement (test_barcode_camera_layout)."""
        css = (WEB / "app.css").read_text(encoding="utf-8")
        js = (WEB / "app.js").read_text(encoding="utf-8")
        self.assertIn(".pos-search-row { display: flex; gap: 6px; align-items: center; }", css)
        self.assertIn("#posCam, #qaCam { min-height: 44px; min-width: 44px; }", css)
        self.assertNotIn("position: fixed", css[css.index(".scan-btn"):css.index(".scan-btn") + 500])
        self.assertIn('<span class="pos-search-row">', js)          # beside the field, never under it
