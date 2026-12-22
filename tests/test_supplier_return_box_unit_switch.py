"""Review 06/12/2026 found that switching a typed partial quantity from وحدة back to علبة inflated it (7 units became a
box of 20), and the owner-only «علبة / وحدة» switch was fixed to refuse it. Owner 15/12/2026: there is no switch any
more — a multi-unit item goes back to the supplier in whole boxes only, for everyone — so the quantity can never be
read in the wrong unit. This runs the screen's own lot text and box value (from app.js) in node, and checks the save
sends boxes. Synthetic data only.
"""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app" / "web" / "app.js"


def _src() -> str:
    return APP.read_text(encoding="utf-8")


def _fns() -> str:
    src = _src()
    out = [re.search(r"^const dmy = .*?^\};", src, re.S | re.M).group(0), re.search(r"^const unitName = .*$", src, re.M).group(0),
           re.search(r"^const SR_NO_LOT = .*$", src, re.M).group(0)]
    for name in ("srLotText", "srBoxValue"):
        m = re.search(r"^function " + name + r"\(.*?^\}", src, re.S | re.M)
        if not m:
            raise AssertionError(f"{name} is not in app.js")
        out.append(m.group(0))
    return "\n".join(out)


@unittest.skipIf(shutil.which("node") is None, "Node not available")
class TestBoxOnly(unittest.TestCase):
    def run_js(self, body):
        script = "const els = { '#srSup': { value: 'S' } }; const $ = (s) => els[s];\n" + _fns() + "\n" + body
        out = subprocess.run([shutil.which("node"), "-e", script], capture_output=True, text=True, timeout=30, check=True)
        return json.loads(out.stdout)

    def test_a_lot_is_named_with_its_number_expiry_and_boxes(self):
        it = {"pack_size": 3, "base_unit_name": "شريط"}
        out = self.run_js("console.log(JSON.stringify([" + ",".join(
            f"srLotText({json.dumps(b, ensure_ascii=False)}, {json.dumps(it, ensure_ascii=False)})" for b in (
                {"batch_no": "A1", "expiry_date": "2027-05-31", "qty": 30},
                {"batch_no": None, "expiry_date": None, "qty": 31},
                {"batch_no": None, "expiry_date": "2027-01-31", "qty": 2})) + "]));")
        self.assertEqual(out, ["تشغيلة A1 — صلاحية 05/2027 — متاح 10 علبة",
                               "من غير رقم تشغيلة ولا صلاحية (اتسجل كده في فاتورة الشراء) — متاح 10 علبة + 1 شريط",
                               "من غير رقم تشغيلة — صلاحية 01/2027 — متاح 0 علبة + 2 شريط"])

    def test_the_value_field_is_the_suppliers_box_price(self):
        # the cap's box price after the discount (the owner's 154.32 a box), else the unit proposal x the box,
        # and a typed figure as typed
        out = self.run_js("""
const item = { pack_size: 3 };
console.log(JSON.stringify([
  srBoxValue({ item, unit_value: 5144, cap: { bought_units: 30, box_value: 15432 }, capSup: 'S' }),
  srBoxValue({ item, unit_value: 5000, cap: { bought_units: 30, box_value: 15432 }, capSup: 'OTHER' }),
  srBoxValue({ item, unit_value: 5100, cap: null }),
  srBoxValue({ item, unit_value: 5144, typed: true, box_value: 14000 }),
]));""")
        self.assertEqual(out, [15432, 15000, 15300, 14000])

    def test_no_unit_switch_and_the_save_sends_boxes(self):
        src = _src()
        start = src.index("async function viewSupplierReturns(")
        body = src[start:src.index("\nasync function ", start + 10)]
        self.assertNotIn("data-su=", body)
        self.assertNotIn("srUnitQty", src)
        self.assertNotIn("purchases.return_by_box", body)
        self.assertIn('...((l.item.pack_size || 1) > 1 ? { qty_packs: l.qty } : { qty_base: l.qty }),', body)
        self.assertIn("<th>الكمية (علبة)</th>", body)
        self.assertIn("قيمة العلبة (ج)", body)
        # the invoice return counts boxes too, and sends boxes x the box in base units
        inv = src[src.index("async function viewSupplierReturnInvoice("):start]
        self.assertIn("paid_units: (+typedWhole(tr.querySelector(\"[data-pu]\").value) || 0) * +tr.dataset.ps", inv)
        self.assertIn("<th>يرجع مدفوع (علبة)</th>", inv)
