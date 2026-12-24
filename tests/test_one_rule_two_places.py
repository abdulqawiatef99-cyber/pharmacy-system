"""Rules of money and stock that are written twice, because the screen has to answer before the server does. Each side had its own examples in its
own test and nothing compared the two: here both are asked the same thousands of questions and must give the same answers (24/12/2026).

The figures are invented; the screen's side is the text of app/web/app.js itself, run in node."""
import json
import random
import re
import shutil
import subprocess
import unittest
from fractions import Fraction
from pathlib import Path

from app.catalog import repack
from app.core import daily
from app.core.errors import ValidationFailed
from app.inventory import counting, service as inv
from app.procurement import purchase_plan, returns
from app.purchasing import validation
from app.sales import cash
from app.sales.rounding import STEPS, check_manual, nearest
from app.sales.service import discount_of, qty_words
from tests.helpers import needs_node

JS = (Path(__file__).resolve().parent.parent / "app" / "web" / "app.js").read_text(encoding="utf-8")
SEED = random.Random(20261224)


def part(name: str) -> str:
    """One function or one constant of the screen, as it stands in its file."""
    m = re.search(rf"\nfunction {name}\(.*?\n\}}\n", JS, re.S) or re.search(rf"\nconst {name} = (?:[^\n]*;[^\n]*\n|.*?\n\}};\n)", JS, re.S)
    assert m, f"{name} is no longer in app.js"
    return m.group(0)


@needs_node
class TestTheScreenAndTheServer(unittest.TestCase):
    def screen(self, names: tuple, ask: str, questions) -> list:
        """What the screen's own code answers to each question; `ask` is one expression over q."""
        src = "".join(map(part, names)) + f"const Q = JSON.parse(require('fs').readFileSync(0, 'utf8'));\nconsole.log(JSON.stringify(Q.map((q) => {ask})));"
        r = subprocess.run([shutil.which("node"), "-e", src], input=json.dumps(questions), capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def same(self, names, ask, questions, server):
        screen = self.screen(names, ask, questions)
        apart = [(q, a, b) for q, a, b in zip(questions, screen, map(server, questions), strict=True) if a != b]
        self.assertEqual(apart[:5], [], f"{len(apart)} of {len(questions)}: (asked, the screen, the server)")

    def test_a_discount(self):
        """A line of 0.01 to 100,000.00 at 0.01% to 100%, and every half piaster of the small ones."""
        q = [(g, bp) for g in range(0, 120) for bp in (0, 1, 50, 125, 250, 333, 1250, 2500, 5000, 7500, 9999, 10000)]
        q += [(SEED.randint(1, 10_000_000), SEED.randint(1, 10000)) for _ in range(20_000)]
        self.same(("discountOf",), "discountOf(q[0], q[1])", q, lambda q: discount_of(*q))

    def test_the_cash_part_to_the_nearest_step(self):
        """Every invoice of 0.01 to 25.00 at each of the four steps; a small cash part is never rounded away."""
        q = [(v, st) for v in range(0, 2501) for st in STEPS]
        self.same(("roundNear",), "roundNear(q[0], q[1])", q, lambda q: r if (r := nearest(*q)) and q[0] + r > 0 else 0)

    def test_the_cashiers_own_rounding(self):
        """What the screen offers is exactly what the server takes, whatever the owner's limit."""
        def takes(value, due, limit):
            try:
                return check_manual(value, due, limit) == value
            except ValidationFailed:
                return False
        q = [(due, limit) for due in [*range(0, 420), 3700, 3730, 3780, 99_999] for limit in (0, 25, 50, 100, 500)]
        self.same(("manualRoundChoices",), "manualRoundChoices(q[0], q[1]).sort((a, b) => a - b)", q,
                  lambda q: [v for v in range(-q[1], q[1] + 1) if takes(v, *q)])

    def test_a_quantity_in_boxes_and_strips(self):
        kinds = [{"pack_size": p, "base_unit_name": b, "pack_unit_name": k} for p in (1, 2, 3, 10, 30) for b in ("unit", "شريط", None) for k in ("pack", "كيس", None)]
        self.same(("unitName", "packName", "fmtStock"), "fmtStock(q[0], q[1])", [(n, it) for it in kinds for n in range(0, 65)], lambda q: qty_words(*q))

    def test_the_tax_of_a_purchase_line(self):
        ask = re.search(r'\$\("#qaTax"\)\.value = moneyInput\((Math\.round\(.*?/ 10000\))\)', JS)
        self.assertTrue(ask, "the button of the item's tax is no longer where it was")
        q = [(n, qty, 1400) for n in range(1, 130) for qty in (1, 2, 3, 7)] + [(SEED.randint(1, 500_000), SEED.randint(1, 300), SEED.choice((500, 1000, 1400))) for _ in range(5000)]
        self.same((), f"(({{ net, qty, vatBp }}) => {ask.group(1)})({{ net: q[0], qty: q[1], vatBp: () => q[2] }})", q, lambda q: validation.line_tax_expected(*q))

    def test_the_bounds(self):
        """The count that asks twice before a large difference, the drawer's difference that no coin makes, the notes that are counted."""
        self.assertEqual(self.screen(("COUNT_LARGE_LINE", "COUNT_LARGE_UNITS", "SMALL_DIFF", "DENOMS"), "[COUNT_LARGE_LINE, COUNT_LARGE_UNITS, SMALL_DIFF, DENOMS]", [0])[0],
                         [counting.CHECK_LARGE_LINE_PIASTERS, counting.CHECK_LARGE_UNITS, cash.SMALL_DIFFERENCE, cash.DENOMINATIONS])


class TestTheServerAlone(unittest.TestCase):
    def test_half_a_piaster_goes_up_in_every_file(self):
        """The one rounding rule of the program is written again in each of these files."""
        q = [(n, d) for n in range(0, 60) for d in range(1, 25)] + [(SEED.randint(0, 10**9), SEED.randint(1, 10**5)) for _ in range(5000)]
        for n, d in q:
            up = int(Fraction(n, d) + Fraction(1, 2))
            self.assertEqual({"a purchase line": validation.half_up_div(n, d), "a return": returns._share(n, 1, d), "the pack": repack._half_up_scale(n, 1, d),
                              "the plan": purchase_plan._half_up(Fraction(n, d))},
                             dict.fromkeys(("a purchase line", "a return", "the pack", "the plan"), up), (n, d))

    def test_whose_lots_they_are(self):
        self.assertEqual({daily.PHARMACY_OWNED, counting.PHARMACY_OWNED}, {inv.PHARMACY_OWNED})
