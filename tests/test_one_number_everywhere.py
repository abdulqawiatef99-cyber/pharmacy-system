"""One shape for every amount: 1,234.56 on the screen, in the audit, in the refusals and on the thermal receipt.

Measured on 45b2034d: money() in app/web/app.js:10 gave "1234.56", egp() in app/sales/service.py:67 gave "1,234.56"
(151 uses across app/), and the thermal receipt's _receipt_amount gave "1234.56" — the same amount in three shapes.
The 58 mm width was measured before touching the receipt: "1,234.56" is 78 of the 368 printable dots, so the
separator breaks nothing. Display only: no amount is computed differently, and a type="number" box keeps plain
digits (the browser drops a value with a comma in it)."""
import io
import json
import os
import re
import shutil
import subprocess
import unittest

from app.printing.escpos import DOTS_58MM, _receipt_amount
from app.sales.service import egp

APP_JS = os.path.join(os.path.dirname(__file__), "..", "app", "web", "app.js")
NODE = shutil.which("node")


def money_of(*piasters):
    """The real money() out of app.js, run: the source lines are taken from the file, not re-typed here."""
    src = io.open(APP_JS, encoding="utf-8").read()
    lines = [ln for ln in src.splitlines()
             if ln.startswith("const thousands = ") or ln.startswith("const money = ")]
    assert len(lines) == 2, lines
    js = "\n".join(lines) + f"\nconsole.log(JSON.stringify({json.dumps(list(piasters))}.map(money)));"
    r = subprocess.run([NODE, "-e", js], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


@unittest.skipUnless(NODE, "Node not available")
class TestTheScreenAndTheServerPrintTheSameNumber(unittest.TestCase):
    def test_a_thousand_gets_its_separator(self):
        self.assertEqual(money_of(123456), ["1,234.56"])

    def test_the_edge_shapes(self):
        self.assertEqual(money_of(5, 0, -123456, 100000000),
                         ["0.05", "0.00", "-1,234.56", "1,000,000.00"])

    def test_nothing_is_still_nothing(self):
        self.assertEqual(money_of(None), [""])

    def test_the_screen_agrees_with_egp_on_every_shape(self):
        for piasters in (5, 100, 12345, 123456, -123456, 100000000, 999999999):
            self.assertEqual(money_of(piasters)[0], egp(piasters), piasters)


class TestTheThermalReceipt(unittest.TestCase):
    def test_the_receipt_carries_the_same_separator(self):
        self.assertEqual([_receipt_amount(x) for x in (123456, -123456, 5, 100000000)],
                         ["1,234.56", "-1,234.56", "0.05", "1,000,000.00"])

    def test_the_separator_fits_the_58_mm_paper(self):
        from PIL import ImageFont

        from app.printing.labels import find_font
        span = DOTS_58MM - 2 * 8                      # the receipt's own padding at 58 mm
        font = ImageFont.truetype(find_font(), 20)    # render_receipt's size below 80 mm
        box = font.getbbox("1,234.56", anchor="lt")
        width = box[2] - box[0]
        self.assertLess(width, span // 2)             # the amount sits in the right half of a label/amount row
        plain = font.getbbox("1234.56", anchor="lt")
        self.assertLessEqual(width - (plain[2] - plain[0]), 8)     # what the comma costs, in dots


class TestTheAmountBoxesKeepPlainDigits(unittest.TestCase):
    """A type=\"number\" box cannot hold "1,234.56": the browser drops the whole value, so the box starts empty."""

    def setUp(self):
        self.src = io.open(APP_JS, encoding="utf-8").read()

    def test_no_number_box_is_filled_with_a_grouped_amount(self):
        """Every type="number" box whose value comes from a formatter: money( is the one that adds the separator.

        The first version of this check looked for `value="${money(` and missed eight boxes written as
        `value="${x != null ? money(x) : ""}"` - including «النقدية في الخزينة الآن» at shift open, which would have
        opened the shift on zero (review P1, 10/12). This one reads what follows the box's own type attribute."""
        bad = []
        for n, line in enumerate(self.src.splitlines(), 1):
            if 'type="number"' not in line:
                continue
            tail = re.sub(r'placeholder="[^"]*"', "", line[line.index('type="number"'):])
            for m in re.finditer(r"\bmoney\(", tail):
                if ".replace(/,/g" in tail[m.start():m.start() + 80]:
                    continue                      # strips its own separators before it reaches the box
                bad.append((n, tail[max(0, m.start() - 40):m.start() + 40]))
        self.assertEqual(bad, [])

    def test_no_script_fills_a_box_with_a_grouped_amount(self):
        """The boxes a script fills after the screen is drawn (`.value = ...`) are number boxes too: the purchase
        public price (#qaPrice), what the customer paid (#payGiven), the float left at shift close and the float
        targets. Filled with money() they went blank from 1,000 up (manager review 10/12)."""
        bad = [(n, ln.strip()[:120]) for n, ln in enumerate(self.src.splitlines(), 1)
               if re.search(r"\.value\s*=[^;]*(?<![A-Za-z_])money\(", ln)]
        self.assertEqual(bad, [])

    def test_the_plain_formatter_exists_for_them(self):
        self.assertIn("const moneyInput = (p) =>", self.src)
        self.assertGreaterEqual(len(re.findall(r'type="number"[^>]*moneyInput\(', self.src)), 8)

    def test_a_pasted_separator_is_dropped_before_parsing(self):
        line = [ln for ln in self.src.splitlines() if ln.startswith("const digits = ")][0]
        self.assertIn("replace(/[,\\u066C\\u060C]/g, \"\")", line)
