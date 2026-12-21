"""The stock-count camera must read a medicine box: its DataMatrix is in the reader's format list.

The camera used to ask the browser's detector for five formats - ean_13, ean_8, upc_a, code_128, qr_code - and
none of them is what a medicine box carries. Boxes in Egypt carry a small DataMatrix, so the camera opened,
showed the picture, and read nothing from the pharmacy's own stock: the feature looked like it worked and never
did. The list now lives in the one reader every screen shares (app/web/barcode-engine.js), so this test reads it
there: the DataMatrix is asked for, and the five formats that were read before stay.
"""
import re
import unittest
from pathlib import Path

ENGINE = Path(__file__).resolve().parent.parent / "app" / "web" / "barcode-engine.js"


def formats():
    js = ENGINE.read_text(encoding="utf-8")
    m = re.search(r"const FORMATS = \[([^\]]*)\]", js)
    if m is None:
        raise AssertionError("the reader's format list moved: this test no longer sees it")
    return [f.strip().strip("\"'") for f in m.group(1).split(",") if f.strip()]


class TestTheCameraReadsMedicineBoxes(unittest.TestCase):
    def test_the_detector_asks_for_data_matrix(self):
        """A medicine box in Egypt carries a DataMatrix. A detector that does not list it returns nothing for the
        box, so the camera looks like it works and reads none of the pharmacy's own stock."""
        self.assertIn("data_matrix", formats(), f"a medicine box's DataMatrix cannot be read: {formats()}")

    def test_the_formats_that_were_read_before_stay(self):
        for kept in ("ean_13", "ean_8", "upc_a", "code_128", "qr_code"):
            self.assertIn(kept, formats(), f"{kept} was dropped from the camera: {formats()}")
