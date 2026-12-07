"""English mode on the returns screen (review 06/12): the app's own trString, run on the sentence the screen
actually renders — numbers in place, not the template with 0s. The static test (tests/test_i18n_coverage.py)
normalises ${...} to 0, so a key written with 0s passes there while the rendered sentence stays Arabic; this one
catches that. Synthetic data only.
"""
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NODE = shutil.which("node")
ARABIC = re.compile(r"[\u0600-\u06FF]")

CASES = {
    "من فاتورة المورد: 10 علبة": "From the supplier's invoice: 10 packs",
    "من فاتورة المورد: 10 علبة · العلبة 32.00 ج": "From the supplier's invoice: 10 packs · Pack 32.00 EGP",
    "من فاتورة المورد: 10 علبة + 3 وحدة · العلبة 32.00 ج": "From the supplier's invoice: 10 packs + 3 units · Pack 32.00 EGP",
    "الكمية 7 وحدة مش علبة كاملة (العلبة 20 وحدة) — سيبها بالوحدة أو اكتب مضاعف 20":
        "The quantity 7 units is not a whole pack (the pack is 20 units) — leave it in units or type a multiple of 20",
    "عدد العلب أكبر من اللي اشتريته من المورد ده؛ الفاضل 5 علبة (100 وحدة)":
        "More packs than you bought from this supplier; 5 packs (100 units) left",
    # review 3 (06/12): the server's refusals and the unit choice of a box return
    "مرتجع المورد بالعلبة مش متفعّل ليك — سيبها بالوحدة زي شاشة المرتجع العادية، أو اطلب من المالك يفعّلهالك":
        "Box returns to the supplier are not enabled for you: leave it in units, as on the normal return screen, or ask the owner to enable it for you",
    "عدد العلب غير صحيح": "The number of packs is not valid",
    "الكمية بالعلبة والوحدة مش متطابقين": "The quantity in packs and in units do not match",
    "مفيش فاتورة شراء من المورد ده للرصيد المختار؛ اختر المورد اللي سلّم الكمية":
        "There is no purchase invoice from this supplier for the chosen stock: choose the supplier who delivered it",
    "علبة 20": "Pack of 20",
    # the screen's own refusals, in the plain wording the banned-word test asks for
    "الكمية 7 وحدة ليست علبة كاملة (العلبة 20 وحدة) — اتركها بالوحدة أو اكتب مضاعف 20":
        "The quantity 7 units is not a whole pack (the pack is 20 units) — leave it in units or type a multiple of 20",
    "عدد العلب أكبر من الذي اشتريته من هذا المورد؛ الفاضل 5 علبة (100 وحدة)":
        "More packs than you bought from this supplier; 5 packs (100 units) left",
}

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
const prog = `const I18N = { on: true, map: null, re: null };\n${code}\nfunction init(window){\n${setup.replace(/^\s*}\s*$/m, "")}\n}\ninit(window);\nglobalThis.trString = trString;`;
const c2 = { window: { I18N_EN: dict } }; vm.createContext(c2);
vm.runInContext(prog, c2);
const tr = c2.trString;
const cases = JSON.parse(fs.readFileSync(process.argv[3], "utf8"));
console.log(JSON.stringify(cases.map((s) => [s, tr(s)])));
"""


@unittest.skipUnless(NODE, "Node not available")
class TestRenderedSentences(unittest.TestCase):
    def test_the_returns_sentences_come_out_english_with_their_numbers(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "t.js").write_text(PROG, encoding="utf-8")
            (d / "c.json").write_text(json.dumps(list(CASES), ensure_ascii=False), encoding="utf-8")
            r = subprocess.run([NODE, str(d / "t.js"), str(ROOT), str(d / "c.json")],
                               capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr[-1500:])
            out = json.loads(r.stdout)
        for arabic, got in out:
            self.assertEqual(got, CASES[arabic], arabic)
            self.assertIsNone(ARABIC.search(got or ""), got)


if __name__ == "__main__":
    unittest.main()
