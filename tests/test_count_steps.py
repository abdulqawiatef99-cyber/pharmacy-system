"""The count reads as four numbered steps (owner's notes 23 and 28: «غير مفهوم إطلاقًا»): the step he is on, one line
that says what to press next, only the boxes the chosen kind of count needs, and the differences before the lines
that match. Words and order only: what is counted, checked and approved stays the server's. Synthetic data only."""
import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path

from app.catalog import service as cat
from app.inventory import service as inv
from app.inventory.counting import Counting
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

JS = (Path(__file__).resolve().parent.parent / "app" / "web" / "app.js").read_text(encoding="utf-8")


@unittest.skipUnless(shutil.which("node"), "Node not available")
class TheStepHeIsOn(unittest.TestCase):
    def run_js(self, expr):
        def cut(a, b):
            return JS[JS.index(a):JS.index(b)]
        src = (cut("const COUNT_STEPS = [[", "const countStepsHtml") + cut("function countNextText(", "// a line that was counted and matches")
               + cut("function countSkipped(l)", "// The problem label") + cut("const countLineSame", "const COUNT_SCOPE_HINT")
               + f"console.log(JSON.stringify({expr}))")
        r = subprocess.run([shutil.which("node"), "-e", src], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr[-1500:])
        return json.loads(r.stdout)

    def test_the_step_follows_the_count(self):
        cases = [({"status": "open", "total": 5, "counted": 0, "report": None}, 2),
                 ({"status": "open", "total": 5, "counted": 4, "report": None}, 2),
                 ({"status": "open", "total": 5, "counted": 5, "report": None}, 3),
                 ({"status": "open", "total": 0, "counted": 0, "report": None}, 2),      # nothing in scope is not «all counted»
                 ({"status": "open", "total": 5, "counted": 5, "report": {"blocking": 2}}, 3),
                 ({"status": "open", "total": 5, "counted": 3, "report": {"blocking": 0}}, 4),
                 ({"status": "open", "total": 5, "counted": 5, "report": "stale"}, 3),
                 ({"status": "approved", "total": 5, "counted": 5, "report": {"blocking": 1}}, 5),
                 ({"status": "cancelled", "total": 5, "counted": 5, "report": None}, 0)]
        got = self.run_js(f"{json.dumps([c for c, _ in cases])}.map(countStepOf)")
        self.assertEqual(got, [n for _, n in cases])

    def test_the_next_line_never_sends_a_counter_to_a_button_he_has_not(self):
        done = {"status": "open", "total": 5, "counted": 5, "report": None}
        part = {"status": "open", "total": 5, "counted": 2, "report": None}
        own, staff, part_staff, closed = self.run_js(
            f"[countNextText({json.dumps(done)}, true), countNextText({json.dumps(done)}, false),"
            f" countNextText({json.dumps(part)}, false), countNextText({{status: 'approved'}}, true)]")
        self.assertIn("«تحديث الفروق»", own)
        self.assertNotIn("«تحديث الفروق»", staff)
        self.assertIn("المالك أو المدير", staff)
        self.assertIn("باقي 3 صنف", part_staff)
        self.assertNotIn("«تحديث الفروق»", part_staff)
        self.assertEqual(closed, "")

    def test_only_a_line_with_nothing_to_decide_is_put_away(self):
        got = self.run_js("[{difference: 0}, {difference: -1}, {difference: 0, problem: 'mixed_levels'},"
                          " {difference: 0, skipped: 'hospital_batch'}].map(countLineSame)")
        self.assertEqual(got, [True, False, False, False])


SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, sid, codeA, codeB, shots] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {};
  const wide = async () => p.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  const now = async () => (await p.locator('.cnt-steps li.now').count()) ? (await p.locator('.cnt-steps li.now b').innerText()) : null;
  const shot = async (n) => { if (shots) await p.screenshot({ path: shots + '/' + n + '.png', fullPage: true }); };
  await p.setViewportSize({ width: 1366, height: 768 });
  await p.goto(base + '/#/home');
  await p.waitForSelector('#topbar:not([hidden])');
  await p.evaluate(async () => { const m = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${m.organization.id}:${m.user.id}`, JSON.stringify({ all: 1 })); });
  await p.goto(base + '/#/counts');
  await p.waitForSelector('#cntForm');
  const vis = (s) => p.locator(s).isVisible();
  out.steps = await p.locator('.cnt-steps li').count();
  out.full = [await vis('#cntForm [name=cat]'), await vis('#cntForm [name=locations]'), await p.locator('#cntForm [name=title]').inputValue()];
  await shot('list-1366');
  await p.locator('#cntForm [name=scope]').selectOption('category');
  out.category = [await vis('#cntForm [name=cat]'), await vis('#cntForm [name=locations]')];
  await p.locator('#cntForm button[type=submit]').click();
  await p.waitForSelector('#toast:not([hidden])');
  out.no_section = [await p.locator('#toast').innerText(), await p.evaluate(() => location.hash)];
  await p.locator('#cntForm [name=scope]').selectOption('location');
  out.location = [await vis('#cntForm [name=cat]'), await vis('#cntForm [name=locations]')];
  await p.locator('#cntForm [name=locations]').fill('B2');
  out.named = await p.locator('#cntForm [name=title]').inputValue();
  await p.locator('#cntForm [name=title]').fill('My own name');
  await p.locator('#cntForm [name=locations]').fill('B3');
  out.keeps_name = await p.locator('#cntForm [name=title]').inputValue();
  await p.setViewportSize({ width: 390, height: 844 });
  out.list_over = await wide();
  await shot('list-390');

  // inside a count: the step and the next line follow what he does
  await p.setViewportSize({ width: 1366, height: 768 });
  await p.goto(base + '/#/counts/' + sid);
  await p.waitForSelector('.cnt-steps li.now');
  out.start = [await now(), await p.locator('.cnt-now').innerText()];
  const count = async (code, q, again = false) => {                       // again: counted before, so he says that the new number replaces the old one
    await p.locator('#cntQ').fill(code); await p.keyboard.press('Enter');
    await p.waitForSelector('#cntQty');
    if (q === '3') await shot('entry-1366');
    await p.locator('#cntQty').fill(q);
    await Promise.all([p.waitForResponse((r) => r.url().includes('/items?offset=0&limit=1') && !r.url().includes('200')),
      p.locator('#cntSave').click().then(() => again && p.locator('dialog[open] button[value=replace]').click())]);
  };
  await count(codeA, '10');
  await p.waitForFunction(() => /1/.test(document.querySelector('.cnt-now').textContent));
  out.half = [await now(), await p.locator('.cnt-now').innerText()];
  await count(codeB, '3');
  await p.waitForFunction(() => document.querySelector('.cnt-steps li.now b').textContent === 'راجع الفروق');
  out.counted = [await now(), await p.locator('.cnt-now').innerText()];
  await p.locator('#cntVar').click();
  await p.waitForSelector('#cntVarBox table');
  await p.waitForFunction(() => /فحص ما قبل الاعتماد/.test(document.querySelector('.cnt-now').textContent));
  const rows = () => p.$$eval('.cnt-diff tbody tr', (t) => t.filter((r) => r.getClientRects().length).map((r) => r.innerText));
  out.blocked = [await now(), await p.locator('#cntApprove').isDisabled()];
  out.rows = (await rows()).length;
  await p.locator('#cntSame').check();
  out.rows_all = await rows();
  await p.locator('#cntSame').uncheck();
  await p.emulateMedia({ media: 'print' });
  out.rows_print = (await rows()).length;
  await p.emulateMedia({ media: 'screen' });
  await p.locator('#cntWhy').selectOption('lost');
  await p.waitForFunction(() => document.querySelector('.cnt-steps li.now b').textContent === 'اعتمد');
  out.ready = [await now(), await p.locator('#cntApprove').isDisabled()];
  await shot('report-1366');
  await p.setViewportSize({ width: 390, height: 844 });
  out.count_over = await wide();
  await shot('report-390');
  // a recount after the report: the screen says the report is old
  await count(codeB, '4', true);
  await p.waitForFunction(() => document.querySelector('.cnt-steps li.now b').textContent === 'راجع الفروق');
  out.stale = await p.locator('.cnt-now').innerText();
  // «اشرح الشاشة دي» walks the count's own controls
  await p.locator('[data-tour-replay]').click();
  await p.waitForSelector('#tourBub');
  out.tour = [];
  for (let i = 0; i < 9 && await p.locator('#tourBub').count(); i++) { out.tour.push(await p.locator('#tourT').innerText()); await p.locator('[data-tour-go="1"]').click(); }
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TheCountScreens(APICase):
    def test_list_and_count_walk_the_four_steps(self):
        items = []
        for i, code in enumerate(("6221043010397", "6221043010403")):
            it = cat.create_item(self.db, self.ctx, {"name_en": f"Sample Item {i}", "public_price": 1000, "location": "B2"})
            cat.add_barcode(self.db, self.ctx, it, code)
            with self.db.transaction():
                batch = inv.get_or_create_batch(self.db, self.ctx, it, f"L{i}", "2030-01-01", "month")
                inv.post_movement(self.db, self.ctx, item_id=it, qty_delta=10, batch_id=batch, movement_type="opening",
                                  ref_type="test", ref_id="t")
            items.append(it)
        sid = Counting(self.db).create(self.ctx, title="Shelf", scope="items", item_ids=items)
        out = run_node(self, SCRIPT, "owner", OWNER_PW, sid, "6221043010397", "6221043010403", os.environ.get("PHARM_SHOTS", ""))
        self.assertEqual(out["steps"], 4)
        self.assertEqual(out["full"][:2], [False, False])                  # no section and no shelf box for a full count
        self.assertTrue(out["full"][2].startswith("جرد كل الصيدلية "))
        self.assertEqual(out["category"], [True, False])
        self.assertEqual(out["no_section"], ["اختر القسم الذي ستعدّه", "#/counts"])
        self.assertEqual(out["location"], [False, True])
        self.assertTrue(out["named"].startswith("جرد رف B2 "))
        self.assertEqual(out["keeps_name"], "My own name")
        self.assertLessEqual(out["list_over"], 0)
        self.assertLessEqual(out["count_over"], 0)
        self.assertEqual(out["start"][0], "عدّ وسجّل")
        self.assertIn("امسح أول صنف", out["start"][1])
        self.assertEqual(out["half"][0], "عدّ وسجّل")
        self.assertIn("باقي 1 صنف", out["half"][1])
        self.assertEqual(out["counted"][0], "راجع الفروق")
        self.assertEqual(out["blocked"], ["راجع الفروق", True])            # a shortage with no reason yet
        self.assertEqual(out["rows"], 1)
        self.assertEqual(len(out["rows_all"]), 2)
        self.assertTrue(any("مطابق" in r for r in out["rows_all"]))
        self.assertEqual(out["rows_print"], 2)                             # the paper keeps every line
        self.assertEqual(out["ready"], ["اعتمد", False])
        self.assertIn("«تحديث الفروق»", out["stale"])
        self.assertEqual(out["tour"][:2], ["انت فين دلوقتي", "الصنف"])
        self.assertIn("الفروق والاعتماد", out["tour"])
        self.assertEqual(self.db.one("SELECT status FROM count_sessions WHERE id=?", (sid,))["status"], "open")


if __name__ == "__main__":
    unittest.main()
