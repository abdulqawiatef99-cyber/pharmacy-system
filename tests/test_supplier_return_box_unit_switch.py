"""Review 06/12/2026: switching a typed partial quantity from وحدة back to علبة inflated it. 1 box (20 units,
32.00) → وحدة → type 7 units (11.20) → علبة became 1 box = 20 units, and the save posted qty_packs 1: 13 extra
units left the shelf and 20.80 extra was credited, with no warning. The switch now refuses a quantity that is
not a whole box and keeps the units; this test runs the program's own srUnitQty (from app.js) in node, so the
rule is checked as code, not as prose. Synthetic data only.
"""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app" / "web" / "app.js"


def _fn() -> str:
    src = APP.read_text(encoding="utf-8")
    m = re.search(r"function srUnitQty\([^)]*\) \{.*?\n\}", src, re.S)
    if not m:
        raise AssertionError("srUnitQty is not in app.js")
    return m.group(0)


@unittest.skipIf(shutil.which("node") is None, "Node not available")
class TestUnitSwitch(unittest.TestCase):
    def run_cases(self, cases):
        script = _fn() + "\nconsole.log(JSON.stringify(" + json.dumps(cases) + \
                 ".map(([q, f, t, p]) => srUnitQty(q, f, t, p))));\n"
        out = subprocess.run([shutil.which("node"), "-e", script], capture_output=True, text=True,
                             timeout=30, check=True)
        return json.loads(out.stdout)

    def test_partial_units_are_refused_not_rounded_up_to_a_box(self):
        # the reviewer's case first: 7 units is not a box of 20, so the switch returns null and the units stay
        self.assertEqual(self.run_cases([[1, "box", "unit", 20], [7, "unit", "box", 20]]), [20, None])
        self.assertEqual(self.run_cases([[20, "unit", "box", 20], [40, "unit", "box", 20],
                                         [3, "box", "unit", 20], [2, "box", "box", 20]]), [1, 2, 60, 2])

    def test_a_refused_switch_leaves_the_line_untouched(self):
        # the handler only assigns when the answer is a number: null keeps qty and unit as they were
        src = APP.read_text(encoding="utf-8")
        self.assertIn('const l = lines[x.dataset.su], ps = l.item.pack_size || 1, next = srUnitQty(l.qty, l.unit, x.value, ps);', src)
        self.assertIn("if (next == null)", src)
        self.assertNotIn("Math.floor(l.qty / ps)", src)

    def test_the_save_posts_units_for_a_unit_line(self):
        # the box branch and the over-check are behind the permission too (06/12): a role without
        # purchases.return_by_box posts qty_base only, and the screen never shows the box cap
        src = APP.read_text(encoding="utf-8")
        self.assertIn('...(byBox && l.unit === "box" ? { qty_packs: l.qty } : { qty_base: l.qty }),', src)
        self.assertIn('const over = byBox && lines.find((l) => l.unit === "box" && l.cap', src)
