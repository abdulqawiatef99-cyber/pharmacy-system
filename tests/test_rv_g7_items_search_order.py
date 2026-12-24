"""Review g7: the items screen (`viewItems` in app.js) drew whatever /api/items answer came last. Typing «pan» and
then «panadol 500», a slow answer for «pan» arriving after the one for «panadol 500» replaced the table with the
old word's rows. The screen now keeps only the answer to its latest search, like the item card window does.
Runs the real function in Node with a stub page and answers released in the order the test chooses."""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

JS = (Path(__file__).resolve().parent.parent / "app" / "web" / "app.js").read_text(encoding="utf-8")
FN = re.search(r"\nasync function viewItems\(\) \{.*?\n\}\n", JS, re.S).group(0)

HARNESS = r"""
let timers = [];
global.setTimeout = (f) => { timers.push(f); return timers.length; };
global.clearTimeout = (id) => { if (id) timers[id - 1] = null; };
const fire = () => { const t = timers; timers = []; t.forEach((f) => f && f()); };
const els = {};
const el = (s) => els[s] || (els[s] = { value: "", innerHTML: "", hidden: false, textContent: "", on: {},
  addEventListener(ev, f) { this.on[ev] = f; }, querySelectorAll: () => [] });
global.document = { querySelectorAll: () => [] };
global.$ = (s) => el(s);
global.app = {};
global.location = {};
global.ME = { permissions: [], role: "cashier" };
global.PACK_REVIEW_TITLE = "";
const pending = [];
global.api = (path) => new Promise((resolve) => pending.push({ q: new URL("http://x" + path).searchParams.get("q"), resolve }));
global.loadCats = async () => [];
// the row's own formatting helpers live outside viewItems; the harness stubs them like esc/money/itemHtml.
// codeCell (0059, the used-code colour) is one of them: stubbed here, so this test keeps measuring the search
// order it was written for, not the code column.
for (const f of ["colTools", "wireCols", "applyCols", "toast", "printLabels", "markChip", "unitName", "fmtStock", "codeCell"]) global[f] = () => "";
global.canW = () => false;
global.FROM_ITEM = false; global.ITEMS_LEFT = null; global.listSearch = () => {};       // what he searched for before an item's card, and Enter in the search
global.esc = (s) => String(s ?? "");
global.money = (x) => String(x);
global.hintHtml = () => "";
global.itemHtml = (it) => it.name;
const answer = (q, names) => { const p = pending.find((x) => x.q === q); p.resolve({ items: names.map((name, i) => ({ id: q + i, name, pack_size: 1 })) }); };
const flush = () => new Promise((r) => setImmediate(r));
""" + FN + r"""
(async () => {
  await viewItems(); await flush();
  answer("", ["Everything"]); await flush();
  const q = el("#q");
  q.value = "pan"; q.on.input(); fire();
  q.value = "panadol 500"; q.on.input(); fire();
  answer("panadol 500", ["Panadol 500mg"]); await flush();
  const fresh = el("#itemsBody").innerHTML;
  answer("pan", ["Panadol 500mg", "Pantoloc 40mg", "Panthenol cream"]); await flush();   // the late, older answer
  console.log(JSON.stringify([pending.map((p) => p.q), fresh.includes("Panadol 500mg"), el("#itemsBody").innerHTML.includes("Pantoloc")]));
})().catch((e) => { console.error(e); process.exit(2); });
"""


@unittest.skipUnless(shutil.which("node"), "Node not available")
class TestItemsSearchOrder(unittest.TestCase):
    def test_an_older_answer_arriving_late_does_not_replace_the_table(self):
        r = subprocess.run([shutil.which("node"), "-e", HARNESS], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        searched, fresh_drawn, old_drawn = json.loads(r.stdout)
        self.assertEqual(searched, ["", "pan", "panadol 500"])
        self.assertTrue(fresh_drawn)
        self.assertFalse(old_drawn, "the table showed the rows of «pan» after «panadol 500» was typed")


if __name__ == "__main__":
    unittest.main()
