"""Owner 20/12/2026: «في فواتير البيع، الكمية لازم يكون ينفع تتعدل كتابة مش بس علامة + و -».

A sale line whose item is one piece (pack_size 1) or a service had no typed field at all: the quantity could only
be stepped with + and −. Every such line now carries its own number field beside them — the boxes-and-strips pair
that already existed for packed items is unchanged — and the number typed there is saved once, when the cashier
leaves the field or presses Enter.

The rule itself is a pure function so it is checked without a browser; the screen wiring is pinned in the source;
a real-browser pass runs in CI (needs_browser). Synthetic data only."""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

from app.catalog import service as cat
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_owner_plan_priority_1_2 import PlanCase

JS = (Path(__file__).resolve().parent.parent / "app" / "web" / "app.js").read_text(encoding="utf-8")
CSS = (Path(__file__).resolve().parent.parent / "app" / "web" / "app.css").read_text(encoding="utf-8")


def _const(name):
    m = re.search(rf"\nconst {name} = (?:[^\n]*;\n|.*?\n\}};\n)", JS, re.S)
    return m.group(0) if m else ""


def _fn(name):
    m = re.search(rf"\nfunction {name}\(.*?\n\}}\n", JS, re.S)
    return m.group(0) if m else ""


@unittest.skipUnless(shutil.which("node"), "Node not available")
class TestTheTypedQuantityRule(unittest.TestCase):
    def run_js(self, body):
        src = _const("ASCII_OF") + _const("digits") + _fn("typedLineQty") + body
        r = subprocess.run([shutil.which("node"), "-e", src], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_a_whole_number_of_units_is_a_quantity(self):
        out = self.run_js("""console.log(JSON.stringify([
  typedLineQty("3"), typedLineQty(" 12 "), typedLineQty("١٢"), typedLineQty("٠"), typedLineQty(7),
  typedLineQty(""), typedLineQty("  "), typedLineQty("1.5"), typedLineQty("-1"), typedLineQty("x"),
  typedLineQty("1e2"), typedLineQty("1234567"), typedLineQty("0"),
]));""")
        self.assertEqual(out, [3, 12, 12, 0, 7, None, None, None, None, None, None, None, 0])

    def test_zero_removes_the_line_like_the_minus_button_does(self):
        # the screen's own rule: 0 is not saved as a zero-quantity line, it removes it (as − does at 1), and the
        # removal is tracked in POS.saving like every other line change (review 20/12, P3)
        self.assertIn("if (q === 0) return dropLine(l);", JS)
        self.assertIn("if (n > 0) return patchLine(l.id, { qty_base: n });\n    return dropLine(l);", JS)
        self.assertIn("POS.saving = api(`/api/sales/${SALE.id}/lines/${l.id}`, { method: \"DELETE\" })", JS)


class TestTheLineHasAField(unittest.TestCase):
    def test_single_unit_and_service_lines_render_the_typed_field(self):
        self.assertIn('data-qty="${esc(l.id)}"', JS)
        self.assertIn('class="qn qtyin"', JS)
        # the packed line keeps the boxes-and-strips pair it already had (typed there since UX-27), and its <b>
        # total stays the label those fields add up to
        self.assertIn("${l.item.pack_size > 1 && !l.item.is_service\n            ? `<b>${qtyText(l.qty_base, l.item)}</b>`",
                      JS)

    def test_typing_is_saved_once_when_the_field_is_left_or_enter_is_pressed(self):
        self.assertIn('inp.addEventListener("change", save);', JS)
        self.assertIn('if (e.key === "Enter") { e.preventDefault(); e.stopPropagation(); inp.blur(); $("#posQ")?.focus(); }', JS)
        self.assertIn("await patchLine(l.id, { qty_base: q });", JS)      # the server still refuses beyond stock
        self.assertIn("الكمية غير صحيحة: اكتب عدد صحيح", JS)              # and a non-number never saves silently

    def test_a_typed_quantity_survives_the_redraw(self):
        self.assertIn('cart?.querySelectorAll("[data-qty]")', JS)         # keepTypedQty picks it up
        self.assertIn('if (k.key === "qty") {', JS)                       # and puts it back with its focus

    def test_the_field_is_styled_to_fit_the_quantity_cell(self):
        self.assertIn(".qty .qtyin {", CSS)
        self.assertIn(".qty .qtyu {", CSS)


class TestASteppedQuantityAfterTyping(unittest.TestCase):
    """Review 20/12 (P2): a number typed and + pressed straight away is one change.

    The field never leaves, so its own blur save is already on its way; the button must count from the number the
    cashier wrote (6 -> 7), never from the quantity the line held before (1 -> 2), and never leave two writes
    racing. The step is run here in Node with the screen's own functions and a faked server."""

    def step(self, *, saved, typed, dir):
        if not shutil.which("node"):
            raise unittest.SkipTest("Node not available")
        import re as _re
        grab = lambda pat: (_re.search(pat, JS, _re.S) or _re.search("", "")).group(0) if _re.search(pat, JS, _re.S) else None
        typed_fn = _re.search(r"\n  const typedQty = \(l\) => \{[\s\S]*?\n  \};", JS).group(0)
        step_fn = _re.search(r"\n  const stepLine = async \(id, dir\) => \{[\s\S]*?\n  \};", JS).group(0)
        drop_fn = _re.search(r"\n  const dropLine = \(l\) => \{[\s\S]*?\n  \};", JS).group(0)
        src = ("const POS = { saving: null };\n"
               "const patches = [], drops = [], toasts = [];\n"
               "let SALE = { id: 'S1', version: 1, lines: [{ id: 'L1', qty_base: " + str(saved) + ", item: { pack_size: 1 } }] };\n"
               "const fields = { qty: '" + str(typed) + "' };\n"
               "const $ = (sel) => sel.includes('data-qty') ? { value: fields.qty } : null;\n"
               "const CSS = { escape: (x) => x };\n"
               "const step = () => 1;\n"
               "const typedLineQty = (t) => (/^\\d{1,6}$/.test(String(t).trim()) ? Number(t) : null);\n"
               "const mixedQty = () => null;\n"
               "const line = (id) => SALE.lines.find((x) => x.id === id);\n"
               "const renderCart = () => {}; const renderSide = () => {}; const toast = (m, bad) => toasts.push([m, !!bad]);\n"
               "const patchLine = (id, body) => { patches.push(body); POS.saving = Promise.resolve(true); return POS.saving; };\n"
               "const api = (path, opts) => { drops.push(opts.method); return Promise.resolve(SALE); };\n"
               + typed_fn + "\n" + drop_fn + "\n" + step_fn + "\n"
               "// the field's own blur save is already on its way: it sets the line to the typed number\n"
               "POS.saving = Promise.resolve().then(() => { SALE = { ...SALE, version: 2, lines: [{ ...SALE.lines[0], qty_base: "
               + str(typed) + " }] }; return true; });\n"
               "await stepLine('L1', " + str(dir) + ");\n"
               "console.log(JSON.stringify({ patches, drops, qty: (SALE.lines[0] || {}).qty_base }));\n")
        r = subprocess.run([shutil.which("node"), "-e", "(async () => {" + src + "})()"], capture_output=True,
                           text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout.strip().splitlines()[-1])

    def test_six_typed_then_plus_is_seven_not_two(self):
        out = self.step(saved=1, typed=6, dir=1)
        self.assertEqual(out["patches"], [{"qty_base": 7}])      # one step, counted from the typed 6
        self.assertEqual(out["drops"], [])                       # and nothing deleted

    def test_six_typed_then_minus_is_five(self):
        out = self.step(saved=1, typed=6, dir=-1)
        self.assertEqual(out["patches"], [{"qty_base": 5}])

    def test_zero_typed_then_minus_takes_the_line_off(self):
        out = self.step(saved=1, typed=0, dir=-1)
        self.assertEqual(out["patches"], [])                     # nothing to step: the line goes
        self.assertEqual(out["drops"], ["DELETE"])

    def test_the_screen_reads_the_typed_field_before_it_steps(self):
        self.assertIn('const inp = $(`[data-qty="${CSS.escape(l.id)}"]`, $("#posCart"));', JS)
        self.assertIn("if (POS.saving) await POS.saving.catch(() => {});", JS)
        self.assertIn("const q = typed !== l.qty_base ? typed : now.qty_base;", JS)


SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  p.on('dialog', (d) => d.accept());
  await p.goto(base + '/#/pos');
  await p.waitForSelector('#posQ');
  await p.fill('#posQ', 'Trial Syrup');
  await p.waitForSelector('#posRes [data-add]');
  await p.click('#posRes [data-add="0"]');                      // one piece, the only way in used to be + and −
  await p.waitForSelector('#posCart [data-qty]');
  const out = { before: await p.inputValue('#posCart [data-qty]'), steps: await p.locator('#posCart [data-plus]').count() };
  // type the quantity and press Enter: one line, the quantity the cashier wrote, the total follows
  await p.fill('#posCart [data-qty]', '4');
  await p.press('#posCart [data-qty]', 'Enter');
  await p.waitForFunction(() => document.querySelector('#posCart [data-qty]').value === '4');
  await p.waitForFunction(() => /200/.test(document.querySelector('#posCart tbody tr td.num b').textContent));
  out.typed = await p.inputValue('#posCart [data-qty]');
  out.total = await p.textContent('#posCart tbody tr td.num b');
  // a text that is not a number changes nothing and says so
  await p.fill('#posCart [data-qty]', 'x');
  await p.press('#posCart [data-qty]', 'Enter');
  await p.waitForSelector('#toast.error:not([hidden])');
  out.refusal = await p.textContent('#toast');
  out.after = await p.inputValue('#posCart [data-qty]');
  // review 20/12 (P2): a number typed and + pressed straight away counts from the typed number (6 -> 7), never
  // from the quantity the line held before (1 -> 2)
  await p.fill('#posCart [data-qty]', '6');
  await p.click('#posCart [data-plus]');
  await p.waitForFunction(() => document.querySelector('#posCart [data-qty]').value === '7', null, { timeout: 8000 });
  out.stepped = await p.inputValue('#posCart [data-qty]');
  out.steppedTotal = await p.textContent('#posCart tbody tr td.num b');
  // «0» takes the line off, exactly as − does at 1
  await p.fill('#posCart [data-qty]', '0');
  await p.press('#posCart [data-qty]', 'Enter');
  await p.waitForFunction(() => document.querySelectorAll('#posCart [data-qty]').length === 0);
  out.lines = await p.locator('#posCart [data-qty]').count();
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestScreen(PlanCase):
    def setUp(self):
        super().setUp()
        from app.sales.cash import CashDrawer
        CashDrawer(self.db).open(self.ctx, 10000)
        self.syrup = cat.create_item(self.db, self.ctx, {"name_en": "Trial Syrup 120ml", "pack_size": 1,
                                                         "public_price": 5000})
        self.stock(self.syrup, 20, "30")

    def test_the_quantity_is_typed_on_a_one_piece_line(self):
        out = run_node(self, SCRIPT, "owner", OWNER_PW)
        self.assertEqual(out["before"], "1")
        self.assertEqual(out["steps"], 1)                     # + and − are still there
        self.assertEqual(out["typed"], "4")
        self.assertIn("200", out["total"])
        self.assertIn("الكمية غير صحيحة", out["refusal"])
        self.assertEqual(out["after"], "4")                   # the line stayed as it was
        self.assertEqual(out["stepped"], "7")                 # typed 6 then + is 7, not 2
        self.assertIn("350", out["steppedTotal"])             # 7 × 50.00
        self.assertEqual(out["lines"], 0)                     # 0 removed it


if __name__ == "__main__":
    unittest.main()
