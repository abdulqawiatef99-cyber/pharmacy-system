"""The one barcode reader, where the program meets it: the page loads it, the server lets its WebAssembly run and
serves the copy inside the program, and no screen builds a second detector of its own."""
import unittest
from pathlib import Path

from tests.test_api import APICase

WEB = Path(__file__).resolve().parent.parent / "app" / "web"


class TestTheOneReaderIsWhereEveryScreenReads(unittest.TestCase):
    """The reader is in one file. A screen that builds its own detector is the second flow the design forbids."""

    def test_no_screen_builds_its_own_detector(self):
        app_js = (WEB / "app.js").read_text(encoding="utf-8")
        self.assertNotIn("new BarcodeDetector(", app_js)
        self.assertIn("globalThis.PharmBarcode.watch(", app_js)          # the stock count's camera

    def test_the_page_loads_the_engine_before_the_screens(self):
        page = (WEB / "index.html").read_text(encoding="utf-8")
        self.assertLess(page.index("/static/barcode-engine.js"), page.index("/static/app.js"))
        self.assertIn("/static/scan.js", page)                          # the keyboard scanner is still there

    def test_the_app_shell_keeps_every_file_the_reader_loads(self):
        """reader/index.js imports ../share.js: a shell that keeps one without the other keeps a broken reader."""
        sw = (WEB / "sw.js").read_text(encoding="utf-8")
        vendor = WEB / "vendor" / "zxing-wasm"
        files = [f for f in vendor.rglob("*") if f.suffix in (".js", ".wasm")]
        self.assertEqual(len(files), 3)
        for f in files:
            self.assertIn(f'"/static/vendor/zxing-wasm/{f.relative_to(vendor).as_posix()}"', sw)


class TestTheServerServesTheReaderAndLetsItRun(APICase):
    def test_the_page_allows_wasm_and_loads_a_versioned_engine(self):
        page = self.c.get("/")
        self.assertIn('"/static/barcode-engine.js?v=', page.text)
        csp = page.headers["content-security-policy"]
        self.assertIn("'wasm-unsafe-eval'", csp)
        # narrower than 'unsafe-eval': no string is ever run as JavaScript
        self.assertNotIn("'unsafe-eval'", csp.replace("'wasm-unsafe-eval'", ""))

    def test_the_bundled_reader_is_served_from_the_program(self):
        wasm = self.c.get("/static/vendor/zxing-wasm/reader/zxing_reader.wasm")
        self.assertEqual(wasm.status_code, 200)
        self.assertEqual(wasm.headers["content-type"], "application/wasm")
        self.assertGreater(len(wasm.content), 500_000)
        self.assertEqual(wasm.headers["cache-control"], "no-cache")
        mod = self.c.get("/static/vendor/zxing-wasm/reader/index.js")
        self.assertEqual(mod.status_code, 200)
