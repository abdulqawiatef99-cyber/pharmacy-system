"""A suspended item is found, so «الصنف غير موجود» tells the cashier the opposite of what he is looking at.

Owner, 22/12/2026: a code that lands on a suspended item must say it is suspended, name it, and say where it is
turned back on and which permission that takes. An unknown code must still say it is on no item - the new message
must not leak into the ordinary not-found path.

Where the message can appear is decided by where a suspended item is still found at all: every plain-search path
filters status='active', so a name search never offers one. The barcode path has no status filter (so the till can
say why the item it just read cannot be sold), and one scanned code lands on two items when the shop registered the
same product under both its GTIN-13 and GTIN-14 forms - that list is the multi-result case, and a row picked from it
is refused by name too (the guard sits in addItem, not only in the one-result branch).
"""
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from app.catalog import service as cat
from app.inventory import service as inv
from app.sales.service import Sales
from tests.helpers import OWNER_PW, needs_browser, needs_node
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

ROOT = Path(__file__).resolve().parent.parent
NODE = shutil.which("node")

SUSPENDED, ACTIVE = "Suspended 5mg 10 tab", "Suspended 5mg 20 tab"
CODE13, CODE14, UNKNOWN = "6223001234568", "06223001234568", "6223009999991"

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, purchase] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async () => {
    const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 }));
  });
  await p.setViewportSize({ width: 390, height: 650 });
  await p.goto(base + '/#/pos');
  await p.waitForSelector('#posQ');
  // the toast keeps its last sentence, so it is read with its own flag, after being cleared: a stale line from the
  // case before must never pass a test
  const read = () => p.evaluate(() => {
    const t = document.querySelector('#toast');
    return {
      toast: t && !t.hidden ? t.textContent : '',
      results: (document.querySelector('#posRes') || {}).textContent || '',
      lines: [...document.querySelectorAll('table.cart tbody tr')].filter((r) => !r.querySelector('td[colspan]')).length,
    };
  });
  const clear = () => p.evaluate(() => {
    const t = document.querySelector('#toast');
    if (t) { t.textContent = ''; t.hidden = true; }
  });
  const say = async (text) => {
    await clear();
    await p.fill('#posQ', '');
    await p.type('#posQ', text);
    await p.press('#posQ', 'Enter');
    await p.waitForTimeout(900);
    return read();
  };
  // a code that lands on two items: the list is shown, and the cashier picks the suspended one out of it
  const pick = async (text, name) => {
    await clear();
    await p.fill('#posQ', '');
    await p.type('#posQ', text);
    await p.press('#posQ', 'Enter');
    await p.waitForTimeout(900);
    const row = await p.evaluate((name) => {
      const rows = [...document.querySelectorAll('#posRes .res')];
      const r = rows.find((x) => x.textContent.toUpperCase().includes(name.toUpperCase()));
      const b = r && r.querySelector('[data-add]');
      if (b) b.click();
      return { rows: rows.length, found: !!r, button: !!b, mix: !!(r && r.querySelector('[data-mix]')),
               row: r ? r.innerText.replace(/\s+/g, ' ') : '',
               enter: rows.filter((x) => x.innerText.includes('↵')).map((x) => x.innerText.replace(/\s+/g, ' ')) };
    }, name);
    await p.waitForTimeout(900);
    return { ...row, ...(await read()) };
  };
  const out = {
    barcode: await say('6223001234568'),
    name: await say('Suspended 5mg 10 tab'),
    unknown: await say('6223009999991'),
    pick: await pick('06223001234568', 'Suspended 5mg 10 tab'),
  };
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestSuspendedItemOnTheSaleScreen(APICase):
    def setUp(self):
        super().setUp()
        Sales(self.db).create(self.ctx)
        # the same product registered under its GTIN-13 and its GTIN-14: one scanned 14-digit code answers with both
        self.item = cat.create_item(self.db, self.ctx, {"name_en": SUSPENDED, "pack_size": 1, "public_price": 1000},
                                    barcodes=[CODE13])
        self.twin = cat.create_item(self.db, self.ctx, {"name_en": ACTIVE, "pack_size": 1, "public_price": 1000},
                                    barcodes=[CODE14])
        for item in (self.item, self.twin):
            with self.db.transaction():
                inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=5, movement_type="opening",
                                  unit_cost=Decimal("16"))
        with self.db.transaction():
            self.db.execute("UPDATE items SET status='inactive' WHERE id=?", (self.item,))
        self.out = run_node(self, SCRIPT, "owner", OWNER_PW, "none", "sale")

    def test_the_barcode_says_the_item_is_suspended_and_names_it(self):
        o = self.out["barcode"]
        self.assertIn("موقوف", o["toast"], o)
        self.assertIn(SUSPENDED, o["toast"], o)
        self.assertIn("بطاقة الصنف", o["toast"], o)                 # where it is turned back on
        self.assertIn("إضافة وتعديل الأصناف", o["toast"], o)          # the program's own label for items.write
        self.assertNotIn("غير موجود", o["toast"], o)                 # never the not-found message
        self.assertEqual(o["lines"], 0, o)                           # and nothing went on the invoice

    def test_a_list_marks_the_suspended_one_and_gives_it_no_add_button(self):
        """The list path is not the one-item path: the row says it is stopped before anyone presses, has nothing to
        press, and the mark of the Enter key stands on the row that Enter adds."""
        o = self.out["pick"]
        self.assertGreaterEqual(o["rows"], 2, o)                     # a list, not one answer
        self.assertTrue(o["found"], o)
        self.assertFalse(o["button"] or o["mix"], o)
        self.assertIn("موقوف", o["row"], o)
        self.assertEqual(o["lines"], 0, o)
        self.assertEqual(len(o["enter"]), 1, o)
        self.assertIn(ACTIVE.upper(), o["enter"][0].upper(), o)

    def test_an_unknown_code_still_says_it_is_on_no_item(self):
        o = self.out["unknown"]
        self.assertIn("ليس على صنف", o["results"], o)                # the not-found line, not the suspension message
        self.assertEqual(o["toast"], "", o)
        self.assertEqual(o["lines"], 0, o)

    def test_a_name_search_does_not_offer_a_suspended_item_at_all(self):
        """The boundary, stated so nobody reads the message as covering this path: every plain-search path filters
        status='active', so a typed name never offers a suspended item (it falls back to the nearest active names)
        and there is nothing to pick. The suspension message belongs to the barcode path, where the item is still
        found because the till has to say why the pack in the cashier's hand cannot be sold."""
        o = self.out["name"]
        self.assertNotIn(SUSPENDED.upper(), o["results"].upper(), o)   # not offered, not refused
        self.assertEqual(o["toast"], "", o)
        self.assertEqual(o["lines"], 0, o)


MIXED = r"""
const js = require("fs").readFileSync(process.argv[1], "utf8").replace(/\r\n/g, "\n");       // a copy on Windows ends its lines with two marks
const cut = (from, to) => { const a = js.indexOf(from); return js.slice(a, js.indexOf(to, a)); };
const code = cut("async function addMixed(item) {", "\n}\n") + "\n}\n"
  + cut("const isSuspended = ", "function addItem(");
const run = new Function("item", `const said = [], asked = [], added = [];
  const toast = (t) => said.push(t), qtyDialog = async (i) => { asked.push(i.name_en); return { packs: 1, units: 1 }; };
  const addItem = (i) => added.push(i.name_en);
  ${code}
  return addMixed(item).then(() => ({ said, asked, added }));`);
(async () => {
  const item = { name_en: "Suspended 5mg 10 tab", pack_size: 2, available_qty: 4 };
  console.log(JSON.stringify([await run({ ...item, status: "inactive" }), await run({ ...item, status: "active" })]));
})();
"""


@unittest.skipUnless(NODE, "Node not available")
class TestBoxesAndStripsTogether(unittest.TestCase):
    def test_a_suspended_item_is_refused_before_the_quantity_window(self):
        """Every other way in goes through addItem, which refuses by name; this one asked how many first."""
        r = subprocess.run([NODE, "-e", MIXED, str(ROOT / "app" / "web" / "app.js")], capture_output=True, text=True,
                           encoding="utf-8", timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr[-1500:])
        stopped, sold = json.loads(r.stdout)
        self.assertEqual((stopped["asked"], stopped["added"]), ([], []))
        self.assertIn(f"«{SUSPENDED}» موقوف", stopped["said"][0])
        self.assertEqual((sold["asked"], sold["added"], sold["said"]), ([SUSPENDED], [SUSPENDED], []))


PROG = r"""
const fs = require("fs"), path = require("path"), vm = require("vm");
const repo = process.argv[2];
const js = fs.readFileSync(path.join(repo, "app/web/app.js"), "utf8");
const ctx = { window: {} }; vm.createContext(ctx);
vm.runInContext(fs.readFileSync(path.join(repo, "app/web/i18n-en.js"), "utf8"), ctx);
const dict = ctx.window.I18N_EN;
const cut = (a, b) => js.slice(js.indexOf(a), js.indexOf(b));
const code = cut("const AR = /", "const SKIP = new Set");
const setup = js.slice(js.indexOf("    const dict = window.I18N_EN || {};"), js.indexOf("  I18N.on = true; h.lang"));
const prog = `const I18N = { on: true, map: null, re: null };\n${code}\nfunction init(window){\n${setup.trimEnd().slice(0, -1)}\n}\ninit(window);\nglobalThis.trString = trString;`;
const c2 = { window: { I18N_EN: dict } }; vm.createContext(c2);
vm.runInContext(prog, c2);
const tr = c2.trString;
const cases = JSON.parse(fs.readFileSync(process.argv[3], "utf8"));
console.log(JSON.stringify(cases.map((s) => [s, tr(s)])));
"""

ARABIC = re.compile(r"[\u0600-\u06FF]")
SENTENCE = ("الصنف «Suspended 5mg 10 tab» موقوف ولا يمكن بيعه. أعد تفعيله من بطاقة الصنف "
            "(تحتاج صلاحية إضافة وتعديل الأصناف).")
ENGLISH = ("The item «Suspended 5mg 10 tab» is suspended and cannot be sold. Turn it back on from the item card "
           "(needs the Add and edit items permission).")


@needs_node
class TestTheSentenceInEnglish(unittest.TestCase):
    """Review 06/12: the item's name is inside the sentence, so it is a full-text pattern with a capture group.
    A key written with 0s never matches at run time and an English cashier gets the Arabic line - this runs the
    app's own trString on the sentence the screen really renders, with a real name in it."""

    def test_the_refusal_comes_out_english_with_the_item_name(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "t.js").write_text(PROG, encoding="utf-8")
            (d / "c.json").write_text(json.dumps([SENTENCE], ensure_ascii=False), encoding="utf-8")
            r = subprocess.run([NODE, str(d / "t.js"), str(ROOT), str(d / "c.json")],
                               capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr[-1500:])
            out = json.loads(r.stdout)
        self.assertEqual(out[0][1], ENGLISH)
        self.assertIsNone(ARABIC.search(out[0][1]), out[0][1])
