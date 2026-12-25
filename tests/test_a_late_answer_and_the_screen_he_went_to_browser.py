"""He presses «سجّل» on a page of money and goes to the sale screen before the answer has come (a slow phone, a busy counter). The answer is told, and the
sale screen stays as it stands: the page he left used to draw itself over it, under the sale's own address, and what he was typing was gone.
Synthetic data only."""
from app.catalog import service as cat
from app.core import people
from app.finance import expenses, money
from app.sales.cash import CashDrawer
from app.sales.service import Sales
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import run_node
from tests.r3_debt import owe
from tests.test_api import APICase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, pw, cid, sup, safe] = process.argv.slice(1), H = { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, out = {};
  const b = await chromium.launch(), p = await b.newPage();
  p.on('pageerror', (e) => (out.errors ||= []).push(e.message)); p.on('dialog', (d) => d.accept());
  await p.goto(base + '/'); await p.waitForSelector('#loginForm');
  await p.evaluate(([pw, H]) => fetch('/api/auth/login', { method: 'POST', headers: H, body: JSON.stringify({ username: 'owner', password: pw }) }), [pw, H]);
  const typed = (form, n = '1') => async () => { await p.fill(`${form} [name=a]`, n); await p.click(`${form} button:not([type=button])`); };
  const forms = [                                  // the page, what its form sends, the form, and how it is filled
    ['#/customers/' + cid, '/payments', '#cPay', typed('#cPay')],
    ['#/suppliers/' + sup, '/pay', '#supPay', typed('#supPay')],
    ['#/money', '/api/money/transfer', '#mTr', typed('#mTr')],
    ['#/money', '/api/money/owner', '#mOwn', typed('#mOwn', '2')],
    ['#/money', '/count', '#mTr', async () => { await p.click('[data-count]'); await p.fill('#mCountF [name=c]', '5'); await p.fill('#mCountF [name=r]', 'تجربة'); await p.click('#mCountF button'); }],
    ['#/money/' + safe, '/adjust', '#maAdj', async () => { await p.fill('#maAdj [name=v]', '900'); await p.fill('#maAdj [name=r]', 'تجربة'); await p.click('#maAdj button'); await p.click('#maAdj button'); }],
    ['#/expenses', '/api/expenses', '#exNew', typed('#exNew')],
    ['#/shift', '/api/cash/movements', '#shPay', async () => { await p.fill('#shPay [name=n]', 'تجربة'); await typed('#shPay')(); }],
    ['#/staff', '/api/staff', '.staff', async () => { await p.click('.staff summary'); await p.fill('.staff [data-f=adv]', '1'); await p.click('.staff [data-a=advance]'); }],
  ];
  let hold = null;                                 // the form's answer, and no other, waits until he stands on the other screen
  await p.route('**/api/**', async (r) => {
    const q = r.request(); if (!hold || q.method() !== 'POST' || !q.url().endsWith(hold.path)) return r.continue();
    const until = hold.until, a = await r.fetch(); await until; return r.fulfill({ response: a });
  });
  for (const [page, path, form, fill] of forms) {
    await p.goto(base + '/#/home'); await p.goto(base + '/' + page); await p.reload(); await p.waitForSelector(form);
    let go; hold = { path, until: new Promise((x) => { go = x; }) };
    const sent = p.waitForRequest((r) => r.method() === 'POST' && r.url().endsWith(path)), answer = p.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith(path));
    await fill(); await sent;
    await p.click('nav a[data-nav=pos]'); await p.waitForSelector('#posQ');
    await p.fill('#posQ', 'zz'); await p.evaluate(() => { document.querySelector('#toast').hidden = true; });
    go(); hold = null;
    const status = (await answer).status(), said = await p.locator('#toast:not([hidden])').innerText();
    await p.waitForTimeout(600);
    out[path] = await p.evaluate(([form, status, said]) => [status, said.startsWith('✓') || said.startsWith('تم') || said.startsWith('سُجّل'), location.hash, document.querySelector('#posQ')?.value ?? null, !!document.querySelector(form)], [form, status, said]);
  }
  // he stays: the page is drawn anew with what was saved, as before
  await p.goto(base + '/#/customers/' + cid); await p.reload(); await p.waitForSelector('#cPay');
  await typed('#cPay', '7')();
  out.stays = await p.waitForFunction(() => [...document.querySelectorAll('#app table tr')].some((t) => /7\.00/.test(t.innerText) && /دفعة/.test(t.innerText))).then(() => true).catch(() => false);
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestALateAnswer(APICase):
    def test_the_page_he_left_stays_away_and_what_was_saved_is_told(self):
        sales = Sales(self.db)
        expenses.ensure_defaults(self.db)
        cid = sales.create_customer(self.ctx, name="عميل تجربة", credit_limit=100_000)
        owe(self.db, self.ctx, cid, 50_000)
        sup = cat.create_supplier(self.db, self.ctx, name="مورد تجربة")
        with self.db.transaction():
            self.db.execute("INSERT INTO supplier_ledger (id, org_id, supplier_id, amount, kind) VALUES ('o', ?, ?, 90000, 'opening')", (self.ctx.org_id, sup))
        people.add_user(self.db, self.ctx, username="samy", full_name="سامي", password="Staff-Pass-2026", role_code="assistant")
        safe = money.treasury_id(self.db, self.ctx)
        money.owner_movement(self.db, self.ctx, safe, 100_000, "owner_deposit")
        CashDrawer(self.db).open(self.ctx, 100_000)
        out = run_node(self, SCRIPT, OWNER_PW, cid, sup, safe)
        self.assertNotIn("errors", out)
        stays = out.pop("stays")
        self.assertEqual({k: v for k, v in out.items() if v != [v[0], True, "#/pos", "zz", False] or v[0] not in (200, 201)}, {})
        self.assertEqual((len(out), stays), (9, True))
