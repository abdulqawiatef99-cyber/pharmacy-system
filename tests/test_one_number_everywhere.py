"""One shape for every amount a person reads (1,234.56), and one reading of every amount a person types (12,50).

Measured on 45b2034d: money() in app/web/app.js gave "1234.56", egp() in app/sales/service.py:67 gave "1,234.56"
(151 uses across app/), and the thermal receipt's _receipt_amount gave "1234.56" - the same amount in three shapes.
The 58 mm width was measured before touching the receipt: "1,234.56" is 78 of the 368 printable dots, so the
separator breaks nothing. No amount is computed differently.

v2 (on #757) made the display one shape and left two P1s Codex found on #757:
 1. the grouped amount reached a type="number" box, and Chrome empties the box instead of showing it. Three of them
    are filled from JS after the page is drawn - the public price when an item is picked on a purchase invoice, the
    suggested float when the shift closes, the saved change denominations - and the purchase invoice line boxes take
    it through fieldInput(). Every number box now takes moneyInput(): the same digits, no separators.
 2. digits() dropped every comma before parsing, so «12,50» EGP was sent to the server as 1250 and «2,5» % as 25.
    readNumber() reads a typed amount: the separator that comes last is the decimal one, a lone separator with
    exactly three digits after it is a thousands separator, and Arabic digits with «٫» «٬» «،» read too.
v4 (review of v3): digits() is what the whole-count boxes read, so it drops a comma only where it is a thousands
separator - «1,5» in a box or strip box is refused, never read as 15. The grouped amount was also measured in the
long shift report's own row (58 mm, the amount cell is the last 58% of the paper), not only on the receipt.
"""
import io
import json
import os
import re
import shutil
import subprocess
import unittest
from pathlib import Path

from app.printing.escpos import DOTS_58MM, _receipt_amount
from app.sales.service import egp
from tests.helpers import needs_browser

APP_JS = Path(__file__).resolve().parent.parent / "app" / "web" / "app.js"
SRC = io.open(APP_JS, encoding="utf-8").read()
NODE = shutil.which("node")


def source_of(name):
    """The real declaration out of app.js, line for line: not a copy typed into this file."""
    lines = SRC.splitlines()
    start = next(i for i, ln in enumerate(lines)
                 if ln.startswith(f"const {name} = ") or ln.startswith(f"function {name}("))
    fn = lines[start].startswith("function ")
    out = []
    for ln in lines[start:]:
        out.append(ln)
        if (fn and ln == "}") or (not fn and ln.rstrip().endswith(";")):
            break
    return "\n".join(out)


def js(body, *names):
    """Runs `body` in Node with the named declarations taken from app.js above it; returns its JSON."""
    src = "\n".join(source_of(n) for n in names) + "\n" + body
    r = subprocess.run([NODE, "-e", src], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


READERS = ("ASCII_OF", "AR_DIGIT", "digits", "readNumber", "toPiasters", "toBp", "exactPiasters")
DISCOUNTS = READERS + ("discText", "discBody", "discAsk", "toast")


@unittest.skipUnless(NODE, "Node not available")
class TestTheScreenAndTheServerPrintTheSameNumber(unittest.TestCase):
    def money_of(self, *piasters):
        lines = [source_of("thousands"), source_of("money")]
        body = f"console.log(JSON.stringify({json.dumps(list(piasters))}.map(money)));"
        r = subprocess.run([NODE, "-e", "\n".join(lines) + "\n" + body], capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, r.stderr
        return json.loads(r.stdout)

    def test_a_thousand_gets_its_separator(self):
        self.assertEqual(self.money_of(123456), ["1,234.56"])

    def test_the_edge_shapes(self):
        self.assertEqual(self.money_of(5, 0, -123456, 100000000),
                         ["0.05", "0.00", "-1,234.56", "1,000,000.00"])

    def test_nothing_is_still_nothing(self):
        self.assertEqual(self.money_of(None), [""])

    def test_the_screen_agrees_with_egp_on_every_shape(self):
        for piasters in (5, 100, 12345, 123456, -123456, 100000000, 999999999):
            self.assertEqual(self.money_of(piasters)[0], egp(piasters), piasters)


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


@unittest.skipUnless(NODE, "Node not available")
class TestWhatAPersonTypes(unittest.TestCase):
    """Codex P1 on #757: every comma was dropped before parsing, so «12,50» EGP went as 1250 and «2,5» % as 25."""

    def test_a_discount_in_pounds_keeps_its_piastres(self):
        out = js("console.log(JSON.stringify(['12,50', '12.50', '1,234.56'].map((t) => discBody('egp', t))));",
                 *DISCOUNTS)
        self.assertEqual(out, [{"discount_amount": 1250}, {"discount_amount": 1250}, {"discount_amount": 123456}])

    def test_a_discount_in_percent_keeps_its_fraction(self):
        out = js("console.log(JSON.stringify(['2,5', '2.5', '12,5'].map((t) => discBody('pct', t))));", *DISCOUNTS)
        self.assertEqual(out, [{"discount_bp": 250}, {"discount_bp": 250}, {"discount_bp": 1250}])

    def test_the_quick_discount_reads_the_same(self):
        out = js("console.log(JSON.stringify([discAsk('12,50', 'egp'), discAsk('2,5', 'pct'),"
                 " discAsk('12.50', 'egp'), discAsk('2.5', 'pct')]));", *DISCOUNTS)
        self.assertEqual(out, [{"discount_amount": 1250}, {"discount_bp": 250},
                               {"discount_amount": 1250}, {"discount_bp": 250}])

    def test_the_two_screen_readers_read_the_same(self):
        out = js("console.log(JSON.stringify({piasters: ['12,50', '12.50', '1,234.56', '1,234', '1,234,567',"
                 " '١٢٬٥٠', '1234.56', '1,500', '0,500'].map(toPiasters), bp: ['2,5', '2.5', '12,5'].map(toBp)}));", *READERS)
        # 1,500 is one thousand five hundred (three digits after a lone comma); 0,500 has no thousands group
        self.assertEqual(out["piasters"], [1250, 1250, 123456, 123400, 123456700, 1250, 123456, 150000, 50])
        self.assertEqual(out["bp"], [250, 250, 1250])

    def test_the_arabic_text_the_owner_types(self):
        out = js("console.log(JSON.stringify(['١٢٬٣٤٥٫٦٧', '٠٫٥', '-٧٫٢٥', '٥١٢٫٣'].map(toPiasters)));", *READERS)
        self.assertEqual(out, [1234567, 50, -725, 51230])


    def test_a_fraction_of_a_piaster_is_still_refused(self):
        out = js("console.log(JSON.stringify(['475.005', '1,234.567', 'x'].map(exactPiasters)));", *READERS)
        self.assertEqual(out, [None, None, None])


class TestTheAmountBoxesKeepPlainDigits(unittest.TestCase):
    """A type="number" box cannot hold "1,234.56": Chrome drops the whole value, so the box starts empty."""

    def setUp(self):
        self.src = SRC

    def test_no_number_box_takes_a_grouped_amount(self):
        bad = []
        for n, line in enumerate(self.src.splitlines(), 1):
            if 'type="number"' not in line:
                continue
            tail = re.sub(r'placeholder="[^"]*"', "", line[line.index('type="number"'):])
            for m in re.finditer(r"\bmoney\(", tail):
                bad.append((n, tail[max(0, m.start() - 40):m.start() + 40]))
        self.assertEqual(bad, [])

    def test_nothing_fills_a_box_with_the_display_shape_after_the_page_is_drawn(self):
        """The three Codex named are JS fills, not template lines: the public price of a picked item on a purchase
        invoice, the suggested float when the shift closes, and the saved change denominations."""
        self.assertEqual([(n, ln.strip()[:90]) for n, ln in enumerate(self.src.splitlines(), 1)
                          if ".value = money(" in ln], [])

    def test_the_purchase_invoice_boxes_use_the_plain_formatter(self):
        """fieldInput() draws a type="number" box (its default), so an amount handed to it must be plain too."""
        self.assertEqual([(n, ln.strip()[:90]) for n, ln in enumerate(self.src.splitlines(), 1)
                          if re.search(r'fieldInput\(l, "[a-z_]+", money\(', ln)], [])

    def test_the_plain_formatter_exists_for_them(self):
        self.assertIn("const moneyInput = (p) =>", self.src)
        self.assertGreaterEqual(len(re.findall(r"moneyInput\(", self.src)), 20)

    def test_every_reader_goes_through_the_one_reading(self):
        for name in ("toPiasters", "toBp", "exactPiasters", "discText"):
            self.assertIn("readNumber(", source_of(name), name)


@unittest.skipUnless(NODE, "Node not available")
class TestTheWholeCountBoxesRefuseADecimalComma(unittest.TestCase):
    """Review of v3 (P2): digits() is what the quantity boxes read, and it ate every comma, so «1,5» in a box or
    strip box went to the server as 15 and «12,50» in a shelf count as 1250. A comma is dropped only where it is
    really a thousands separator; anywhere else it stays, and the whole-count checks refuse it."""

    COUNTS = ("ASCII_OF", "AR_DIGIT", "digits", "mixedQty", "countedQty", "typedWhole")

    def test_a_thousands_separator_is_still_read(self):
        out = js("console.log(JSON.stringify([mixedQty('1,000', '', 1), countedQty('1,000', '', 1),"
                 " typedWhole('1,000'), digits('1,234,567')]));", *self.COUNTS)
        self.assertEqual(out, [1000, 1000, 1000, "1234567"])

    def test_a_decimal_comma_in_a_whole_count_is_refused(self):
        out = js("console.log(JSON.stringify([mixedQty('1,5', '', 1), mixedQty('2,5', '', 1),"
                 " countedQty('12,50', '', 1), typedWhole('1,5'), digits('1,5')]));", *self.COUNTS)
        self.assertEqual(out, [None, None, None, "1,5", "1,5"])


class TestTheLongShiftReportOn58mm(unittest.TestCase):
    """The shift report carries the same grouped amounts, and its rows have less room than a receipt total: the
    amount cell is the last 58% of the paper (render_receipt's row edges). Measured at the report's own font."""

    @staticmethod
    def _room():
        from app.printing.escpos import DOTS_58MM
        pad, span = 8, DOTS_58MM - 16
        return DOTS_58MM - pad - (pad + span * 42 // 100 + 4)

    def test_the_grouped_amount_fits_the_amount_cell(self):
        from PIL import Image, ImageDraw, ImageFont

        from app.printing.labels import find_font
        room = self._room()
        draw = ImageDraw.Draw(Image.new("L", (10, 10), 255))
        font = ImageFont.truetype(find_font(), 20)          # render_receipt at 58 mm, template "detailed"
        for text in ("12,345.00", "1,050.00", "1,150.00", "1,234,567.89"):
            width = draw.textlength(text, font=font)
            self.assertLessEqual(width, room, (text, width, room))

    def test_the_row_keeps_one_line(self):
        from app.printing import escpos
        if not escpos.shaping_available():
            self.skipTest("no raqm here: the Arabic report cannot be drawn")
        grouped = escpos.render_receipt([("row", "12,345.00", "آجل")], width=escpos.DOTS_58MM)
        short = escpos.render_receipt([("row", "1.00", "آجل")], width=escpos.DOTS_58MM)
        self.assertEqual(grouped.height, short.height)      # a wrapped amount would make the row taller


BROWSER = r"""
const { chromium } = require('playwright');
(async () => {
  const b = await chromium.launch();
  const p = await b.newPage();
  await p.setContent('<input id="n" type="number" step="0.01"><input id="t" inputmode="decimal">');
  await p.addScriptTag({ content: __SOURCE__ });
  const out = await p.evaluate(() => {
    const n = document.getElementById('n'), t = document.getElementById('t');
    const set = (el, v) => { el.value = v; return el.value; };
    const plain = set(n, moneyInput(123456)), big = set(n, moneyInput(100000000));
    return {
      grouped: set(n, money(123456)), plain, saved: toPiasters(plain),
      big, big_saved: toPiasters(big),
      typed: set(t, '12,50'), typed_saved: toPiasters(t.value), typed_pct: toBp(set(t, '2,5')),
    };
  });
  await b.close();
  console.log(JSON.stringify(out));
})();
"""


@needs_browser
@unittest.skipUnless(NODE, "Node not available")
class TestTheBoxInARealBrowser(unittest.TestCase):
    """The fill itself, in Chrome: the display shape empties the box, the plain one keeps the amount and the box
    reads back as the same piastres."""

    def test_a_programmatic_fill_holds_and_saves_the_same_amount(self):
        src = "\n".join(source_of(n) for n in READERS + ("thousands", "money", "moneyInput"))
        r = subprocess.run([NODE, "-e", BROWSER.replace("__SOURCE__", json.dumps(src))],
                           capture_output=True, text=True, timeout=120, cwd=str(Path(__file__).parent))
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        out = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(out["grouped"], "")                     # why the display shape cannot go in a box
        self.assertEqual(out["plain"], "1234.56")                # 1234.56 pounds, not an empty box
        self.assertEqual(out["saved"], 123456)                   # and it is read back as the same piastres
        self.assertEqual(out["big"], "1000000.00")
        self.assertEqual(out["big_saved"], 100000000)
        self.assertEqual(out["typed"], "12,50")                  # a discount box keeps what was typed
        self.assertEqual(out["typed_saved"], 1250)               # twelve and a half pounds
        self.assertEqual(out["typed_pct"], 250)                  # two and a half percent
