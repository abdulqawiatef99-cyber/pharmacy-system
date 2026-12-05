"""Two P2 findings on the order-copy check (#634), proven in a real browser against the real server.
1. Two edits on one screen, the second before the first save's answer: both saves went out with the same copy
   number and the second was refused as a stale copy although it came from the same device. The second save now
   waits for the first and takes the new rev from its answer.
2. An order that is empty for the first time (rev 0, never saved) left the screen's base empty, so the first save
   from every device went up with no copy number and could overwrite another device's work. Rev 0 is the base.
Synthetic data."""
import json

from app.catalog import service as cat
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import run_node
from tests.test_api import APICase, H

ITEM = "Insulin pen"
ITEM2 = "Cough syrup"

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, mode] = process.argv.slice(1);
  const b = await chromium.launch();
  const session = async () => {
    const ctx = await b.newContext();
    const p = await ctx.newPage();
    const errs = [], puts = [];
    p.on('pageerror', (e) => errs.push('pageerror: ' + String(e)));
    p.on('request', (r) => { if (r.method() === 'PUT' && r.url().includes('/api/procurement/draft'))
      puts.push(JSON.parse(r.postData() || '{}')); });
    await p.goto(base + '/');
    await p.waitForSelector('#loginForm');
    await p.evaluate(async ([u, w]) => fetch('/api/auth/login', { method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' },
        body: JSON.stringify({ username: u, password: w }) }), [user, pw]);
    p.errs = errs; p.puts = puts;
    return p;
  };
  const toastText = (p) => p.evaluate(() => {
    const t = document.querySelector('#toast');
    return t && !t.hidden ? t.textContent.trim() : '';
  });
  const openPlan = async (p, sel) => {
    await p.goto(base + '/#/procurement');
    await p.waitForSelector(sel, { timeout: 10000 });
    await p.waitForTimeout(400);
  };
  const addFirst = async (p, label) => {                     // an item a customer asked for shows with no sales history
    await p.waitForSelector('#prBody .prAdd', { timeout: 10000 });
    await p.waitForTimeout(400);
    await p.click(`#prBody tr:has-text("${label}") .prAdd`);
  };
  const out = {};
  if (mode === 'first') {
    const p1 = await session(); await openPlan(p1, '#prBody');
    const p2 = await session(); await openPlan(p2, '#prBody');   // both read the empty order: rev 0, never saved
    await addFirst(p2, process.argv[5]);
    await p2.waitForTimeout(1800);
    await addFirst(p1, process.argv[6]);                          // the first save of the other device
    await p1.waitForTimeout(2200);
    out.p1Puts = p1.puts; out.p2Puts = p2.puts;
    out.p1Toast = await toastText(p1);
    out.errs = [...p1.errs, ...p2.errs];
  } else if (mode === 'take') {
    // the screen's copy is stale (refused), the person edits again and presses «اعرض نسخة السيرفر» while that save
    // is on its way, with one more edit queued behind it
    const p1 = await session(); await openPlan(p1, '#prOrder .prName');
    await p1.evaluate(async () => fetch('/api/procurement/draft', { method: 'PUT',
        headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' },
        body: JSON.stringify({ based_on: 1, lines: Object.fromEntries(Object.entries(JSON.parse(
          await (await fetch('/api/procurement/draft', { headers: { 'X-Requested-With': 'pharm' } })).text()).lines)
          .map(([k, v]) => [k, { ...v, supplier_name: 'من الجهاز التاني' }])) }) }));     // the other PC saves: rev 2
    const rename = async (n) => { await p1.fill('#prOrder .prName', n); await p1.locator('#prOrder .prName').blur(); };   // typed, then left: one change
    await rename('تعديل أ'); await p1.waitForTimeout(1200);       // refused: the screen's copy is out of date
    await p1.waitForSelector('#prTakeServer', { timeout: 5000 });
    let slow = true;
    await p1.route('**/api/procurement/draft', async (route) => {
      if (route.request().method() !== 'PUT' || !slow) return route.continue();
      slow = false;
      const resp = await route.fetch();
      await new Promise((r) => setTimeout(r, 1800));
      await route.fulfill({ response: resp });
    });
    await rename('تعديل ب'); await p1.waitForTimeout(800);        // on its way, answer held back
    await rename('تعديل ج'); await p1.waitForTimeout(700);        // queued behind it
    await p1.click("#prTakeServer");                              // the person chooses the server's list
    await p1.waitForTimeout(4000);
    out.p1Puts = p1.puts;
    out.shown = await p1.inputValue('#prOrder .prName');
    out.errs = p1.errs;
  } else if (mode === 'inflight') {
    // a save is already on its way (refused, answer held back) when the person presses «اعرض نسخة السيرفر»
    const p1 = await session(); await openPlan(p1, '#prOrder .prName');
    await p1.evaluate(async () => fetch('/api/procurement/draft', { method: 'PUT',
        headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' },
        body: JSON.stringify({ based_on: 1, lines: Object.fromEntries(Object.entries(JSON.parse(
          await (await fetch('/api/procurement/draft', { headers: { 'X-Requested-With': 'pharm' } })).text()).lines)
          .map(([k, v]) => [k, { ...v, supplier_name: 'من الجهاز التاني' }])) }) }));
    const rename = async (n) => { await p1.fill('#prOrder .prName', n); await p1.locator('#prOrder .prName').blur(); };
    await rename('تعديل أ'); await p1.waitForTimeout(1200);
    await p1.waitForSelector('#prTakeServer', { timeout: 5000 });
    let slow = true;
    await p1.route('**/api/procurement/draft', async (route) => {
      if (route.request().method() !== 'PUT' || !slow) return route.continue();
      slow = false;
      const resp = await route.fetch();
      await new Promise((r) => setTimeout(r, 1800));
      await route.fulfill({ response: resp });
    });
    await rename('تعديل ب'); await p1.waitForTimeout(1000);        // sent, answer held back
    await p1.click('#prTakeServer');                              // the person takes the server's list
    await p1.waitForTimeout(600);
    out.putsAtClick = p1.puts.length;
    await p1.waitForTimeout(3500);                                // the refusal arrives after the click
    out.putsAtEnd = p1.puts.length;
    out.bannerBack = await p1.evaluate(() => !!document.querySelector('#prTakeServer'));
    out.toast = await toastText(p1);
    out.shown = await p1.inputValue('#prOrder .prName');
    out.errs = p1.errs;
  } else if (mode === 'firstopen') {
    // two PCs, each holding a list of its own, open an order the server has never held: the second to push loses
    const p2 = await session();
    await p2.route('**/api/procurement/draft', (route) => route.request().method() === 'PUT' ? route.abort() : route.continue());
    await openPlan(p2, '#prBody'); await addFirst(p2, process.argv[5]);           // saved on this PC only
    await p2.waitForTimeout(1500);
    const p1 = await session(); await openPlan(p1, '#prBody'); await addFirst(p1, process.argv[6]);
    await p1.waitForTimeout(1800);                                                 // the server holds p1's list: rev 1
    await p2.unroute('**/api/procurement/draft');
    await p2.route('**/api/procurement/draft', (route) => route.request().method() === 'GET'
      ? route.fulfill({ contentType: 'application/json', body: JSON.stringify({ lines: {}, rev: 0, updated_at: null, approved: null }) })
      : route.continue());                                                         // what p2 read when it was still empty
    p2.puts.length = 0;
    await p2.reload(); await p2.waitForSelector('#prBody', { timeout: 10000 });
    await p2.waitForTimeout(2500);
    out.p2Puts = p2.puts; out.p2Toast = await toastText(p2);
    out.errs = [...p1.errs, ...p2.errs];
  } else {
    const p1 = await session(); await openPlan(p1, '#prOrder .prName');
    let first = true;
    await p1.route('**/api/procurement/draft', async (route) => {
      if (route.request().method() !== 'PUT' || !first) return route.continue();
      first = false;
      const resp = await route.fetch();                           // the server has the first save now ...
      await new Promise((r) => setTimeout(r, 1800));              // ... but its answer is still on the way
      await route.fulfill({ response: resp });
    });
    await p1.fill('#prOrder .prName', 'الاسم الأول');
    await p1.dispatchEvent('#prOrder .prName', 'change');
    await p1.waitForTimeout(800);                                 // first save is out, no answer yet
    await p1.fill('#prOrder .prName', 'الاسم التاني');
    await p1.dispatchEvent('#prOrder .prName', 'change');         // second edit before the answer
    await p1.waitForTimeout(4500);
    out.p1Puts = p1.puts;
    out.p1Toast = await toastText(p1);
    out.stale = await p1.evaluate(() => !!document.querySelector('#prTakeServer'));
    out.errs = p1.errs;
  }
  console.log(JSON.stringify(out));
  await b.close();
})().catch(e => { console.error(e); process.exit(1); });
"""


class Case(APICase):
    def setUp(self):
        super().setUp()
        self.http_login()
        self.sup = self.db.one("SELECT id FROM suppliers WHERE org_id=?", (self.ctx.org_id,))["id"]
        self.item = cat.create_item(self.db, self.ctx, {"name_en": ITEM, "public_price": 20000})
        self.item2 = cat.create_item(self.db, self.ctx, {"name_en": ITEM2, "public_price": 15000})

    def draft(self):
        r = self.c.get("/api/procurement/draft", headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()


@needs_browser
class TestSecondSaveWaitsForTheFirst(Case):
    def setUp(self):
        super().setUp()
        r = self.c.put("/api/procurement/draft", headers=H,
                       json={"lines": {self.item: {"packs": 2, "supplier_id": self.sup}}})
        self.assertEqual(r.status_code, 200, r.text)

    def test_a_second_edit_before_the_first_answer_is_not_refused(self):
        got = run_node(self, SCRIPT, "owner", OWNER_PW, "two-edits")
        dump = json.dumps(got, ensure_ascii=False)
        self.assertEqual(got["errs"], [], dump)
        puts = got["p1Puts"]
        self.assertGreaterEqual(len(puts), 2, dump)
        self.assertEqual([p.get("based_on") for p in puts], list(range(1, len(puts) + 1)),
                         "a save went out with the copy the one before it started from: " + dump)
        self.assertNotIn("نسخة أحدث", got["p1Toast"],
                         "the same device's second save was refused as a stale copy: " + dump)
        now = self.draft()
        self.assertEqual(now["rev"], 1 + len(puts), dump)
        self.assertEqual(now["lines"][self.item]["supplier_name"], "الاسم التاني", dump)


@needs_browser
class TestFirstSaveOfAnEmptyOrderCarriesRevZero(Case):
    def setUp(self):
        super().setUp()
        with self.db.transaction():
            for iid in (self.item, self.item2):                  # asked for by a customer: shown with no history
                self.db.execute("UPDATE items SET shortage_at=? WHERE id=?", ("2026-12-01T10:00:00", iid))

    def test_the_first_save_from_a_device_names_rev_zero_and_cannot_overwrite_another_device(self):
        got = run_node(self, SCRIPT, "owner", OWNER_PW, "first", ITEM, ITEM2)
        dump = json.dumps(got, ensure_ascii=False)
        self.assertEqual(got["errs"], [], dump)
        self.assertTrue(got["p2Puts"], dump)
        self.assertEqual(got["p2Puts"][0].get("based_on"), 0,
                         "the first save from an empty order went up with no copy number: " + dump)
        now = self.draft()
        self.assertIn(self.item, now["lines"], "the other device's order was overwritten: " + dump)
        self.assertNotIn(self.item2, now["lines"], "the older copy overwrote the other device's order: " + dump)
        self.assertIn("نسخة أحدث", got["p1Toast"], "the refusal was not shown: " + dump)


@needs_browser
class TestTakingTheServersListDropsQueuedSaves(Case):
    def setUp(self):
        super().setUp()
        r = self.c.put("/api/procurement/draft", headers=H,
                       json={"lines": {self.item: {"packs": 2, "supplier_id": self.sup}}})
        self.assertEqual(r.status_code, 200, r.text)

    def test_a_save_queued_behind_a_refused_one_does_not_overwrite_the_list_the_person_chose(self):
        got = run_node(self, SCRIPT, "owner", OWNER_PW, "take")
        dump = json.dumps(got, ensure_ascii=False)
        self.assertEqual(got["errs"], [], dump)
        now = self.draft()
        self.assertEqual(now["lines"][self.item]["supplier_name"], "من الجهاز التاني",
                         "a queued save overwrote the server list the person chose to take: " + dump)
        self.assertEqual(got["shown"], "من الجهاز التاني", dump)


@needs_browser
class TestFirstOpenPushNamesRevZero(Case):
    def setUp(self):
        super().setUp()
        with self.db.transaction():
            for iid in (self.item, self.item2):
                self.db.execute("UPDATE items SET shortage_at=? WHERE id=?", ("2026-12-01T10:00:00", iid))

    def test_two_pcs_with_local_lists_on_first_open_do_not_overwrite_each_other(self):
        got = run_node(self, SCRIPT, "owner", OWNER_PW, "firstopen", ITEM, ITEM2)
        dump = json.dumps(got, ensure_ascii=False)
        self.assertEqual(got["errs"], [], dump)
        self.assertTrue(got["p2Puts"], "the second PC did not push its list: " + dump)
        self.assertEqual(got["p2Puts"][0].get("based_on"), 0, "the first-open push named no copy: " + dump)
        now = self.draft()
        self.assertIn(self.item2, now["lines"], "the first PC's list is gone: " + dump)
        self.assertNotIn(self.item, now["lines"], "the second PC's push overwrote the first PC's list: " + dump)
        self.assertIn("نسخة أحدث", got["p2Toast"], "the loser got no refusal: " + dump)


@needs_browser
class TestARefusalThatLandsAfterTakingTheServersList(Case):
    def setUp(self):
        super().setUp()
        r = self.c.put("/api/procurement/draft", headers=H,
                       json={"lines": {self.item: {"packs": 2, "supplier_id": self.sup}}})
        self.assertEqual(r.status_code, 200, r.text)

    def test_the_late_refusal_does_not_bring_the_banner_back_or_save_the_server_copy_again(self):
        got = run_node(self, SCRIPT, "owner", OWNER_PW, "inflight")
        dump = json.dumps(got, ensure_ascii=False)
        self.assertEqual(got["errs"], [], dump)
        self.assertFalse(got["bannerBack"], "the refusal of a save sent before the click raised the banner again: " + dump)
        self.assertEqual(got["putsAtEnd"], got["putsAtClick"], "the screen saved again after the person took the server's list: " + dump)
        self.assertNotIn("نسخة أحدث", got["toast"], dump)
        self.assertEqual(got["shown"], "من الجهاز التاني", dump)
        self.assertEqual(self.draft()["rev"], 2, "the server copy was saved again as a new rev: " + dump)
