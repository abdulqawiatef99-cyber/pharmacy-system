"""«الليستة والمقارنة» on a real Chromium: the owner turns it on, uploads two lists, confirms one name, sees the best
discount marked and sends the picks to the plan's order list; the phone and the English screen. Invented data only."""
import tempfile
from pathlib import Path

from app.catalog import service as cat
from app.procurement import purchase_plan as pp
from app.procurement import supplier_lists as sl
from tests.helpers import OWNER_PW, needs_browser, today
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase
from tests.test_supplier_lists import HEAD, xlsx

FLOW = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, fileA, fileB, supA, supB, shot] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async () => { const { user, organization } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); });
  const errors = []; p.on('pageerror', (e) => errors.push(String(e)));
  p.on('dialog', (d) => d.accept());
  await p.setViewportSize({ width: 1366, height: 900 });
  await p.goto(base + '/#/supplier-lists');
  await p.waitForSelector('#slOn');
  const out = { offText: await p.locator('#slSwitch').innerText() };
  await p.click('#slOn');
  await p.waitForSelector('#slForm');
  const upload = async (file, sup) => {
    await p.selectOption('#slSup', sup, { force: true });
    await p.setInputFiles('#slForm [name=file]', file);
    await p.click('#slForm button[type=submit]');
    await p.waitForSelector('#slSave');
  };
  await upload(fileA, supA);
  out.columns = await p.$$eval('#slRead [data-col]', (x) => x.map((y) => y.value));
  out.readText = await p.locator('#slRead').innerText();
  if (shot) await p.screenshot({ path: shot + '-read.png', fullPage: true });
  await p.selectOption('#slRead [data-col="3"]', '');                        // no discount: it cannot be saved
  await p.waitForFunction(() => document.querySelector('#slSave').disabled);
  await p.selectOption('#slRead [data-col="3"]', 'discount_pct');
  await p.waitForFunction(() => !document.querySelector('#slSave').disabled);
  await p.click('#slSave');
  await p.waitForFunction(() => document.querySelectorAll('#slLists tbody tr').length === 1);
  await upload(fileB, supB);
  await p.click('#slSave');
  await p.waitForFunction(() => document.querySelectorAll('#slLists tbody tr').length === 2);
  await p.selectOption('#slScope', 'all');
  await p.waitForSelector('#slCmp [data-item]');
  out.before = await p.locator('#slCmp [data-item]').count();
  await p.click(`#slLists tr:has-text("مورد ب") [data-rev]`);
  await p.waitForSelector('#slReview [data-tie]');
  if (shot) await p.screenshot({ path: shot + '-review.png', fullPage: true });
  await p.click('#slReview [data-tie]');
  await p.waitForFunction(() => !document.querySelector('#slReview [data-line]'));
  await p.click('#slDone');
  await p.waitForFunction((n) => document.querySelectorAll('#slCmp [data-item]').length === n + 1, out.before);
  out.rows = await p.$$eval('#slCmp [data-item]', (trs) => trs.map((tr) => ({ text: tr.innerText.replace(/\s+/g, ' '),
    best: tr.querySelector('.slBest')?.innerText.replace(/\s+/g, ' ') || null, pick: tr.querySelector('.slPick').value })));
  if (shot) await p.screenshot({ path: shot + '-compare.png', fullPage: true });
  await p.fill('#slCmp [data-item] .slQty', '7');
  await p.click('#slCmp [data-item] [data-add]');
  await p.waitForFunction(() => document.querySelector('#slCmp [data-add]').textContent.includes('✓'));
  out.bulkOnAll = await p.locator('#slAddAll').count();                     // never thousands of items at one box each
  await p.selectOption('#slScope', 'needed');
  await p.waitForSelector('#slAddAll');
  await p.click('#slAddAll');
  await p.waitForFunction(() => document.querySelector('#slCmp [data-add]')?.textContent.includes('✓'));
  await p.setViewportSize({ width: 390, height: 844 });
  await p.selectOption('#slScope', 'order');
  await p.waitForFunction(() => document.querySelectorAll('#slCmp thead th').length === 5);
  out.phone = await p.evaluate(() => ({ over: document.documentElement.scrollWidth - innerWidth,
    offers: document.querySelector('#slCmp [data-item] td:nth-child(2)').innerText.replace(/\s+/g, ' ') }));
  if (shot) await p.screenshot({ path: shot + '-phone.png', fullPage: true });
  await p.setViewportSize({ width: 1366, height: 900 });
  await p.goto(base + '/#/procurement');
  await p.waitForSelector('.prGroup .prSupXlsx');
  out.groups = await p.$$eval('.prGroup h3', (x) => x.map((y) => y.innerText));
  const [dl] = await Promise.all([p.waitForEvent('download'), p.click('.prGroup .prSupXlsx')]);
  out.file = dl.suggestedFilename();
  out.errors = errors;
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""

LATE = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, file, supA, supB] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.goto(base + '/#/supplier-lists');
  await p.waitForSelector('#slForm');
  let release; const held = new Promise((r) => { release = r; });
  await p.route('**/api/procurement/lists/read', async (route) => { await held; await route.continue(); });
  await p.selectOption('#slSup', supA, { force: true });
  await p.setInputFiles('#slForm [name=file]', file);
  await p.click('#slForm button[type=submit]');
  await p.selectOption('#slSup', supB, { force: true });                    // changed while the file is being read
  const answered = p.waitForResponse('**/api/procurement/lists/read');
  release(); await answered; await p.waitForTimeout(400);
  console.log(JSON.stringify({ save: await p.locator('#slSave').count() }));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""

ENGLISH = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async () => fetch('/api/me/prefs', { method: 'PUT',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ lang: 'en' }) }));
  await p.goto(base + '/#/supplier-lists');
  await p.reload();
  await p.waitForSelector('#slCmp');
  await p.selectOption('#slScope', 'all');
  await p.waitForSelector('#slCmp [data-item]');
  await p.click('#slLists [data-rev]');
  await p.waitForSelector('#slReview [data-line]');
  await p.waitForTimeout(600);
  const text = await p.locator('#app').innerText();
  console.log(JSON.stringify({ arabic: text.split('\n').filter((l) => /[\u0600-\u06FF]/.test(l)), text }));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestSupplierListsScreen(APICase):
    SHOT = ""                                            # a path here keeps pictures of the screens while working on them

    def setUp(self):
        super().setUp()
        self.a = cat.create_supplier(self.db, self.ctx, name="مورد أ")
        self.b = cat.create_supplier(self.db, self.ctx, name="مورد ب")
        self.zed = cat.create_item(self.db, self.ctx, {"name_en": "Zedocal 500 mg 20 tab", "public_price": 10000})
        self.nor = cat.create_item(self.db, self.ctx, {"name_en": "Norvexin 10 mg 30 tab", "public_price": 6000})
        with self.db.transaction():                      # on the shortage list, so the plan asks for it
            self.db.execute("UPDATE items SET shortage_at='2026-12-01T10:00:00.000Z' WHERE id=?", (self.zed,))

    def test_from_the_switch_to_the_order(self):
        self.flow(FLOW)

    def test_the_names_are_tied_late(self):
        """A long list, or a busy machine: the second list is saved, and its review opened, while the first is still being tied.
        The second was then never tied by itself, and its review said «no lines here» for as long as it stood open."""
        first = "const errors = [];"
        self.assertEqual(FLOW.count(first), 1)
        self.flow(FLOW.replace(first, "await p.route('**/match', async (r) => { await new Promise((x) => setTimeout(x, 700));"
                                      " await r.continue(); });\n  " + first))

    def flow(self, script):
        with tempfile.TemporaryDirectory() as d:
            one, two = Path(d) / "a.xlsx", Path(d) / "b.xlsx"
            one.write_bytes(xlsx([[1, "Norvexin 10 mg 30 tab", 60, 28]]))
            two.write_bytes(xlsx([[1, "Zedocl 500 mg 20 tab", 100, 31], [2, "Norvexin 10 mg 30 tab", 60, 33]]))
            out = run_node(self, script, "owner", OWNER_PW, str(one), str(two), self.a, self.b, self.SHOT)
        self.assertEqual(out["errors"], [])
        self.assertIn("الشاشة مغلقة", out["offText"])
        self.assertEqual(out["columns"], ["raw_code", "raw_name", "public_price", "discount_pct"])
        self.assertIn("28.00%", out["readText"])
        self.assertEqual(out["before"], 1, "a guessed name is not compared before a person confirms it")
        self.assertEqual([r["pick"] for r in out["rows"]], [self.b, self.b])
        self.assertIn("33.00%", out["rows"][0]["best"])
        self.assertIn("28.00%", out["rows"][0]["text"])
        self.assertEqual(out["bulkOnAll"], 0)
        self.assertLessEqual(out["phone"]["over"], 0)
        self.assertRegex(out["phone"]["offers"], r"مورد ب: ✓ 33\.00%.*مورد أ: 28\.00%")
        self.assertEqual(len(out["groups"]), 1)
        self.assertEqual(out["file"], "الطلبية مورد ب.xlsx")
        lines = pp.get_draft(self.db, self.ctx)["lines"]
        self.assertEqual({k: (v["packs"], v["supplier_id"]) for k, v in lines.items()},
                         {self.nor: (7, self.b), self.zed: (1, self.b)})

    def test_a_reading_for_another_supplier_is_dropped(self):
        sl.set_enabled(self.db, self.ctx, True)
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "a.xlsx"
            f.write_bytes(xlsx([[1, "Zedocal 500 mg 20 tab", 100, 25]]))
            out = run_node(self, LATE, "owner", OWNER_PW, str(f), self.a, self.b)
        self.assertEqual(out["save"], 0)

    def test_the_english_screen_has_no_arabic_but_the_names(self):
        sl.set_enabled(self.db, self.ctx, True)
        head = HEAD + ["بونص"]
        r = sl.save(self.db, self.ctx, supplier_id=self.a, file_name="l.xlsx", list_date=today(), data=xlsx(
            [[1, "Zedocal 500 mg 20 tab", 110, 25, "10+1"], [2, "Norvexn 10 mg 30 tab", 60, 25, 3]], head))
        sl.match_next(self.db, self.ctx, r["id"])
        out = run_node(self, ENGLISH, "owner", OWNER_PW)
        names = [r["name"] for r in self.db.all("SELECT name FROM suppliers")]
        left = [x for x in out["arabic"] if not any(n in x for n in names)]
        self.assertEqual(left, [])
        self.assertIn("Public price in the list 110.00 EGP", out["text"])
