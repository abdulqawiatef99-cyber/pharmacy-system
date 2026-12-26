"""He presses «سجّل» on a page and goes to the sale screen before the answer has come (a slow phone, a busy counter, a supplier's invoice that is being
read). The answer is told, and the sale screen stays as it stands: the page he left used to draw itself over it, or to take him away to what it had made,
and what he was typing was gone. Synthetic data only."""
import re
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from app.catalog import service as cat
from app.core import people
from app.core.clock import local_day_bounds, local_today
from app.finance import expenses, money
from app.inventory import service as inv
from app.inventory.counting import Counting
from app.reports import hikma_claim
from app.sales.cash import CashDrawer
from app.sales.service import Sales
from tests.fixtures.make_invoices import excel_invoice
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import run_node
from tests.r3_debt import owe
from tests.test_api import APICase
from tests.test_estock_history_api import ApiBase
from tests.test_money_wiring import WiringCase
from tests.test_old_return_form import twenty_boxes

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, pw, ...args] = process.argv.slice(1), H = { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, out = {};
  const b = await chromium.launch(), p = await b.newPage();
  p.on('pageerror', (e) => (out.errors ||= []).push(e.message)); p.on('dialog', (d) => d.accept());
  await p.goto(base + '/'); await p.waitForSelector('#loginForm');
  await p.evaluate(([pw, H]) => fetch('/api/auth/login', { method: 'POST', headers: H, body: JSON.stringify({ username: 'owner', password: pw }) }), [pw, H]);
  const typed = (form, n = '1') => async () => { await p.fill(`${form} [name=a]`, n); await p.click(`${form} button:not([type=button])`); };
  const forms = [__FORMS__];                       // the page, what its form sends, the form, and how it is filled
  let hold = null;                                 // the form's answer, and no other, waits until he stands on the other screen
  await p.route('**/api/**', async (r) => {
    const q = r.request(); if (!hold || q.method() !== 'POST' || !q.url().endsWith(hold.path)) return r.continue();
    const { until, path } = hold;
    if (path.endsWith('/import')) { await until; return r.continue(); }        // fetch() here keeps no file: the whole reading waits
    const a = await r.fetch(); await until; return r.fulfill({ response: a });
  });
  for (const [page, path, form, fill] of forms) {
    await p.goto(base + '/#/home'); await p.goto(base + '/' + page); await p.reload(); await p.waitForSelector(form, { state: 'attached' });
    let go; hold = { path, until: new Promise((x) => { go = x; }) };
    const sent = p.waitForRequest((r) => r.method() === 'POST' && r.url().endsWith(path)), answer = p.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith(path));
    await fill(); await sent;
    await p.click('nav a[data-nav=pos]'); await p.waitForSelector('#posQ');
    await p.fill('#posQ', 'zz'); await p.evaluate(() => { document.querySelector('#toast').hidden = true; });
    go(); hold = null;
    const status = (await answer).status(); await p.waitForTimeout(900);
    out[path] = await p.evaluate(([form, status]) => {
      const t = document.querySelector('#toast'), said = t.hidden ? '' : t.classList.contains('error') ? 'error: ' + t.innerText : t.innerText;
      return [status < 300, location.hash, document.querySelector('#posQ')?.value ?? null, !!document.querySelector(form), said];
    }, [form, status]);
  }
  __STAYS__
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""
HE_STAYS_ON_THE_SALE = [True, "#/pos", "zz", False]

MONEY = r"""
    ['#/customers/' + args[0], '/payments', '#cPay', typed('#cPay')],
    ['#/suppliers/' + args[1], '/pay', '#supPay', typed('#supPay')],
    ['#/money', '/api/money/transfer', '#mTr', typed('#mTr')],
    ['#/money', '/api/money/owner', '#mOwn', typed('#mOwn', '2')],
    ['#/money', '/count', '#mTr', async () => { await p.click('[data-count]'); await p.fill('#mCountF [name=c]', '5'); await p.fill('#mCountF [name=r]', 'تجربة'); await p.click('#mCountF button'); }],
    ['#/money/' + args[2], '/adjust', '#maAdj', async () => { await p.fill('#maAdj [name=v]', '900'); await p.fill('#maAdj [name=r]', 'تجربة'); await p.click('#maAdj button'); await p.click('#maAdj button'); }],
    ['#/expenses', '/api/expenses', '#exNew', typed('#exNew')],
    ['#/shift', '/api/cash/movements', '#shPay', async () => { await p.fill('#shPay [name=n]', 'تجربة'); await typed('#shPay')(); }],
    ['#/staff', '/api/staff', '.staff', async () => { await p.click('.staff summary'); await p.fill('.staff [data-f=adv]', '1'); await p.click('.staff [data-a=advance]'); }],
"""
MONEY_STAYS = r"""                                         // he stays: the page is drawn anew with what was saved, as before
  await p.goto(base + '/#/customers/' + args[0]); await p.reload(); await p.waitForSelector('#cPay');
  await typed('#cPay', '7')();
  out.stays = await p.waitForFunction(() => [...document.querySelectorAll('#app table tr')].some((t) => /7\.00/.test(t.innerText) && /دفعة/.test(t.innerText))).then(() => true).catch(() => false);
"""

WORK = r"""
    ['#/purchases', '/api/purchases/import', '#upForm', async () => { await p.setInputFiles('#upForm [name=file]', args[0]); await p.click('#upForm button[type=submit]'); }],
    ['#/purchases', '/api/purchases', '#manForm', async () => {
      await p.evaluate(() => { const s = document.querySelector('#manForm [name=supplier_id]'); s.value = [...s.options].find((o) => o.value).value; });
      await p.fill('#manForm [name=invoice_no]', 'T-77'); await p.click('#manForm button[type=submit]'); }],
    ['#/counts/' + args[1], '/approve', '#cntVar', async () => { await p.click('#cntVar'); await p.click('#cntApprove:not([disabled])'); }],
    ['#/counts', '/api/counts', '#cntDaily', async () => { await p.click('#cntDaily'); }],
    ['#/items/' + args[2], '/adjust', '#adjForm', async () => {
      await p.evaluate(() => { for (let x = document.querySelector('#adjForm'); x; x = x.parentElement) if (x.tagName === 'DETAILS') x.open = true; });
      await p.selectOption('#adjForm [name=mode]', 'out'); await p.fill('#adjForm [name=q]', '1'); await p.fill('#adjForm [name=note]', 'تجربة تجربة');
      await p.selectOption('#adjForm [name=b]', { index: 1 }); await p.click('#adjForm button'); await p.click('#adjForm button'); }],
    ['#/customers', '/api/customers', '#cuNew', async () => { await p.evaluate(() => { for (let x = document.querySelector('#cuNew'); x; x = x.parentElement) if (x.tagName === 'DETAILS') x.open = true; }); await p.fill('#cuNew [name=name]', 'عميل جديد'); await p.click('#cuNew button'); }],
    ['#/suppliers', '/api/suppliers', '#supNew', async () => { await p.fill('#supNew [name=name]', 'مورد جديد'); await p.click('#supNew button'); }],
"""
WORK_STAYS = r"""                                          // he stays: he is taken to what was made, as before
  await p.goto(base + '/#/purchases'); await p.reload(); await p.waitForSelector('#manForm');
  await p.evaluate(() => { const s = document.querySelector('#manForm [name=supplier_id]'); s.value = [...s.options].find((o) => o.value).value; });
  await p.fill('#manForm [name=invoice_no]', 'T-78'); await p.click('#manForm button[type=submit]');
  out.stays = await p.waitForFunction(() => /^#\/purchases\/.+/.test(location.hash) && document.querySelector('#app h1')?.innerText.startsWith('فاتورة شراء')).then(() => true).catch(() => false);
"""

OLD_RETURN = r"""
    ['#/estock/sale/1', '/return', '#esRet', async () => { await p.click('#esRet'); await p.fill('#esRetF [data-line="1"]', '2'); await p.fill('#esRetF [name=reason]', 'تجربة'); await p.click('#esRetF button:not([type=button])'); }],
"""

CLAIM = r"""
    ['#/hikma-claim', '/issue', '#hkSave', async () => { await p.fill('#hkF', args[0]); await p.fill('#hkT', args[1]); await p.click('#hkGo'); await p.waitForSelector('#hkOut .totals'); await p.click('#hkSave:not([disabled])'); }],
"""

INVOICE = r"""
    ['#/sales/' + args[0], '/void', '#vReason', async () => { await p.fill('#vReason', 'تجربة تجربة'); await p.click('#vGo'); await p.click('#vGo'); }],
    ['#/sales/' + args[1], '/return', '#rReason', async () => {      // the sum is asked for first, and only the return itself waits
      const held = hold; hold = null; await p.fill('[data-ret]', '1'); await p.fill('#rReason', 'تجربة'); await p.click('#rGo');
      await p.waitForSelector('#rConfirm[open]'); hold = held; await p.click('#rConfirm [value=ok]'); }],
"""


def script(forms: str, stays: str = "") -> str:
    return SCRIPT.replace("__FORMS__", forms).replace("__STAYS__", stays)


class TestEachPageAtItsOwnAddress(unittest.TestCase):
    JS = (Path(__file__).resolve().parent.parent / "app" / "web" / "app.js").read_text(encoding="utf-8")

    def test_the_address_that_a_page_asks_for_is_the_one_the_router_gives_it(self):
        """A wrong word in that one line would leave the page empty for everybody."""
        table = self.JS[self.JS.index("\nconst routes = ["):]
        table = table[:table.index("\n];")]
        at = dict(re.findall(r"^async function (view\w+)\([^\n]*\n(?:  if \(id === \"new\"\)[^\n]*\n)?  if \(!isAt\(([^\n]+)\)\) return;$", self.JS, re.M))
        self.assertGreaterEqual(len(at), 27)
        del at["viewItemEdit"]                    # two addresses, an item's and a new one's: asked in the browser, with the rest of these pages, by the next file
        for page, address in at.items():
            said = address.strip('"`').replace("${id}", "a1-b2").replace("${kind}", "sale")
            here = [r for r, does in re.findall(r"^  \[/(.+?)/, (.+)\],$", table, re.M) if re.search(rf"\b{page}\b", does)]
            self.assertEqual([bool(re.fullmatch(r.replace("\\/", "/"), said)) for r in here], [True], (page, address, here))


@needs_browser
class TestALateAnswer(APICase):
    def drawer(self):
        money.owner_movement(self.db, self.ctx, money.treasury_id(self.db, self.ctx), 100_000, "owner_deposit")
        CashDrawer(self.db).open(self.ctx, 100_000)

    def test_the_page_of_money_he_left_stays_away_and_what_was_saved_is_told(self):
        sales = Sales(self.db)
        expenses.ensure_defaults(self.db)
        cid = sales.create_customer(self.ctx, name="عميل تجربة", credit_limit=100_000)
        owe(self.db, self.ctx, cid, 50_000)
        sup = cat.create_supplier(self.db, self.ctx, name="مورد تجربة")
        with self.db.transaction():
            self.db.execute("INSERT INTO supplier_ledger (id, org_id, supplier_id, amount, kind) VALUES ('o', ?, ?, 90000, 'opening')", (self.ctx.org_id, sup))
        people.add_user(self.db, self.ctx, username="samy", full_name="سامي", password="Staff-Pass-2026", role_code="assistant")
        self.drawer()
        out = run_node(self, script(MONEY, MONEY_STAYS), OWNER_PW, cid, sup, money.treasury_id(self.db, self.ctx))
        self.assertNotIn("errors", out)
        self.assertTrue(out.pop("stays"))
        self.assertEqual({k: v for k, v in out.items() if v[:4] != HE_STAYS_ON_THE_SALE or not v[4] or v[4].startswith("error")}, {})
        self.assertEqual(len(out), 9)

    def test_he_is_not_taken_out_of_the_sale_to_what_he_left_working(self):
        db, ctx = self.db, self.ctx
        cat.create_supplier(db, ctx, name="مورد تجربة")
        items = [cat.create_item(db, ctx, {"name_en": n, "pack_size": 2, "public_price": 4000}) for n in ("Probe Alpha 500 mg 20 tab", "Probe Delta cream 30 gm")]
        for n, item in enumerate(items):
            with db.transaction():
                batch = inv.get_or_create_batch(db, ctx, item, f"L{n}", "2030-01-01", "month")
                inv.post_movement(db, ctx, item_id=item, qty_delta=40, batch_id=batch, movement_type="opening", ref_type="test", ref_id="t")
        self.drawer()
        count = Counting(db).create(ctx, title="رف", scope="items", item_ids=items[:1])
        Counting(db).record(ctx, count, item_id=items[0], qty=40, batch_id=db.one("SELECT id FROM batches WHERE item_id=?", (items[0],))["id"])
        with tempfile.TemporaryDirectory() as d:
            paper = Path(d) / "inv.xlsx"
            paper.write_bytes(excel_invoice([("Probe Alpha 500 mg 20 tab", 10, 0, 40, 20, 32, 320, "P2", "2030-05", None)], supplier="مورد تجربة"))
            out = run_node(self, script(WORK, WORK_STAYS), OWNER_PW, str(paper), count, items[0])
        self.assertNotIn("errors", out)
        self.assertTrue(out.pop("stays"))
        self.assertEqual({k: v for k, v in out.items() if v[:4] != HE_STAYS_ON_THE_SALE or v[4].startswith("error")}, {})
        self.assertEqual(len(out), 7)
        self.assertEqual(out["/api/purchases/import"][4], "✓ الفاتورة اتقرت: هتلاقيها في «الشراء»")
        self.assertEqual(db.one("SELECT count(*) n FROM purchase_invoices")["n"], 3)      # read, begun by hand, and the one he stayed for


@needs_browser
class TestALateAnswerOnAnInvoice(APICase):
    def test_an_invoice_cancelled_or_given_back_leaves_the_sale_alone(self):
        db, ctx, sales = self.db, self.ctx, Sales(self.db)
        item = cat.create_item(db, ctx, {"name_en": "Probe Zeta 500 mg 20 tab", "public_price": 4000})
        with db.transaction():
            inv.post_movement(db, ctx, item_id=item, qty_delta=40, batch_id=inv.get_or_create_batch(db, ctx, item, "Z", "2030-01-01", "month"), movement_type="opening", ref_type="test", ref_id="t")
        CashDrawer(db).open(ctx, 100_000)
        sold = []
        for _ in range(2):
            sold.append(sales.create(ctx))
            sales.complete(ctx, sold[-1], paid_cash=sales.add_line(ctx, sold[-1], item, units=2)["total"], safety_decisions={})
        out = run_node(self, script(INVOICE), OWNER_PW, *sold)
        self.assertNotIn("errors", out)
        self.assertEqual({k: v[:4] for k, v in out.items()}, {"/void": HE_STAYS_ON_THE_SALE, "/return": HE_STAYS_ON_THE_SALE})
        self.assertTrue(out["/void"][4].startswith("تم إلغاء الفاتورة") and out["/return"][4].startswith("تم تسجيل المرتجع"), out)


class TestALateAnswerOfAnOldInvoice(ApiBase):
    TABLES = staticmethod(twenty_boxes)

    @needs_browser
    def test_a_return_that_was_recorded_is_said_so_and_not_as_an_error(self):
        """The money was given back and written, and he read an error: he would have written it again."""
        out = run_node(self, script(OLD_RETURN), OWNER_PW)
        self.assertNotIn("errors", out)
        self.assertEqual(out["/return"][:4], HE_STAYS_ON_THE_SALE)
        self.assertTrue(out["/return"][4].startswith("✓ اتسجل المرتجع"), out)


@needs_browser
class TestALateAnswerOfTheClaim(WiringCase):
    def test_a_claim_that_was_recorded_is_said_so_and_not_as_an_error(self):
        last = local_today().replace(day=1) - timedelta(days=1)
        cust = self.call("POST", "/api/customers", 201, json={"name": "فرع تجربة", "credit_limit": 10_000_000})["id"]
        hikma_claim.save_settings(self.db, self.ctx, "shibin", cust)
        item = cat.create_item(self.db, self.ctx, {"name_en": "Probe Epsilon", "pack_size": 1, "public_price": 2000})
        self.stock(item, 20, "15.00")
        sale = self.sell(item, payments=[{"method": "credit", "amount": 4000}], customer=cust, units=2)
        with self.db.transaction():
            self.db.execute("UPDATE sales SET completed_at=? WHERE id=?", (local_day_bounds(last)[0], sale["id"]))
        out = run_node(self, script(CLAIM), OWNER_PW, last.replace(day=1).strftime("%d/%m/%Y"), last.strftime("%d/%m/%Y"))
        self.assertNotIn("errors", out)
        self.assertEqual(out["/issue"], [*HE_STAYS_ON_THE_SALE, "✓ المطالبة اتسجلت"])
