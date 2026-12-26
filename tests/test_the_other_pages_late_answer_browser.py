"""The rule of `test_a_late_answer_and_the_screen_he_went_to_browser` for the pages that are not money's: he presses «احفظ» and goes to the sale before the answer
has come, and the page he left draws itself over the sale no more. Every page that draws itself again after a save is asked by name, four of them through their
own forms, and each still opens at its own address. Synthetic data only."""
from app.catalog import service as cat
from app.inventory.counting import Counting
from app.purchasing.service import Purchasing
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import run_node
from tests.test_api import APICase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, pw, item, sup, inv, count, user] = process.argv.slice(1), H = { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, out = { over: {}, opens: {}, forms: {} };
  const b = await chromium.launch(), p = await (await b.newContext({ serviceWorkers: 'block' })).newPage();
  p.on('pageerror', (e) => (out.errors ||= []).push(e.message)); p.on('dialog', (d) => d.accept());
  const pages = {                                  // its address, and what it is called with
    viewCategories: ['#/categories'], viewItemEdit: ['#/items/' + item + '/edit', item], viewGroups: ['#/groups'], viewInvoice: ['#/purchases/' + inv, inv], viewSupplierLists: ['#/supplier-lists'],
    viewShortages: ['#/shortages'], viewShortageBook: ['#/shortage-book'], viewSupplierReturns: ['#/supplier-returns'], viewRecalls: ['#/recalls'], viewCountSession: ['#/counts/' + count, count],
    viewMe: ['#/me'], viewRegisters: ['#/registers'], viewSystem: ['#/system'], viewChangeCount: ['#/change-count'], viewHome: ['#/home'], viewSuppliers: ['#/suppliers'],
    viewFeedback: ['#/feedback'], viewNotifications: ['#/notifications'], viewUser: ['#/users/' + user, user], viewImportRun: ['', 'x'], viewEstockInvoice: ['', 'sale', 'x'],
  };
  await p.route('**/static/app.js*', async (r) => { const a = await r.fetch(); return r.fulfill({ response: a, body: await a.text() + `\nwindow.__pages = { ${Object.keys(pages).join(', ')} };` }); });
  await p.goto(base + '/'); await p.waitForSelector('#loginForm');
  await p.evaluate(([pw, H]) => fetch('/api/auth/login', { method: 'POST', headers: H, body: JSON.stringify({ username: 'owner', password: pw }) }), [pw, H]);
  await p.evaluate(async () => { const { organization, user } = await (await fetch('/api/me')).json(); localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); });
  const sale = () => p.evaluate(() => [location.hash, document.querySelector('#posQ')?.value ?? null]);
  const atSale = async () => { await p.goto(base + '/#/pos'); await p.reload(); await p.waitForSelector('#posQ'); await p.waitForFunction(() => window.__pages); };
  await atSale();
  for (const [name, [, ...args]] of Object.entries(pages)) {
    await p.fill('#posQ', 'zz');
    await p.evaluate(([name, args]) => { window.__pages[name](...args); }, [name, args]); await p.waitForTimeout(250);
    const now = await sale(); if (now.join() !== '#/pos,zz') { out.over[name] = now; await p.goto(base + '/#/home'); await atSale(); }
  }
  for (const [name, [at]] of [...Object.entries(pages), ['a new return to a supplier', ['#/supplier-returns/new']]]) {      // one page, two addresses
    if (!at) continue;
    await p.goto(base + '/#/pos'); await p.waitForSelector('#posQ'); await p.goto(base + '/' + at);
    out.opens[name] = await p.waitForFunction((at) => location.hash === at && !document.querySelector('#posQ') && document.querySelector('#app h1, #app h2'), at, { timeout: 8000 }).then(() => true).catch(() => false);
    await p.waitForTimeout(150);
  }
  // four of them by hand: the form is sent, he stands on the sale and types, and the answer comes
  let hold = null;
  await p.route('**/api/**', async (r) => {
    const q = r.request(); if (!hold || q.method() !== 'POST' || !q.url().endsWith(hold.path)) return r.continue();
    const until = hold.until, a = await r.fetch(); await until; return r.fulfill({ response: a });
  });
  for (const [at, path, fill] of [
    ['#/categories', '/api/categories', async () => { await p.fill('#catNew [name=name]', 'قسم تجربة'); await p.press('#catNew [name=name]', 'Enter'); }],
    ['#/items/' + item + '/edit', '/barcode', async () => { await p.fill('#bcNew', '6221025099990'); await p.click('#bcAdd'); }],
    ['#/suppliers', '/api/suppliers', async () => { await p.fill('#supNew [name=name]', 'مورد آخر'); await p.press('#supNew [name=name]', 'Enter'); }],
    ['#/change-count', '/api/cash/change-count', async () => { for (const box of await p.locator('#ccForm [data-cc]').all()) await box.fill('1'); await p.click('#ccForm button'); }],
  ]) {
    await p.goto(base + '/#/home'); await p.goto(base + '/' + at); await p.reload(); await p.waitForSelector('#app form, #bcNew');
    let go; hold = { path, until: new Promise((x) => { go = x; }) };
    const mine = (r) => r.request().method() === 'POST' && r.url().endsWith(path), sent = p.waitForRequest((r) => r.method() === 'POST' && r.url().endsWith(path)), answer = p.waitForResponse(mine);
    await fill(); await sent; await p.click('nav a[data-nav=pos]'); await p.waitForSelector('#posQ'); await p.fill('#posQ', 'zz'); go(); hold = null;
    const status = (await answer).status(); await p.waitForTimeout(500); const said = await p.locator('#toast').innerText();
    out.forms[path] = [status < 300, ...await sale(), /[a-z]{4}/i.test(said) ? said : ''];                       // told in his words, and no complaint of a box that is not on this screen
  }
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestTheOtherPages(APICase):
    def test_no_page_draws_itself_over_the_sale_and_each_opens_at_its_address(self):
        item = cat.create_item(self.db, self.ctx, {"name_en": "Zanlate 10mg Tab", "public_price": 2000})
        sup = cat.create_supplier(self.db, self.ctx, name="مورد تجربة")
        inv = Purchasing(self.db, self.s).create_manual(self.ctx, supplier_id=sup)
        count = Counting(self.db).create(self.ctx, title="جرد تجربة", scope="items", item_ids=[item])
        user = self.db.one("SELECT id FROM users WHERE username='owner'")["id"]
        out = run_node(self, SCRIPT, OWNER_PW, item, sup, inv, count["id"] if isinstance(count, dict) else count, user)
        self.assertNotIn("errors", out)
        self.assertEqual(out["over"], {})
        self.assertEqual({k for k, ok in out["opens"].items() if not ok}, set())
        self.assertEqual(out["forms"], {path: [True, "#/pos", "zz", ""] for path in ("/api/categories", "/barcode", "/api/suppliers", "/api/cash/change-count")})
