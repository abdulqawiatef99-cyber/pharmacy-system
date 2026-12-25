"""The minutes three testers lost at the counter on 23/12/2026, in a real browser: a list opens with the cursor in its search and Enter opens what was typed; the
search is there again after «back»; the number of an invoice opens its return; a problem of a purchase leads to its line. Invented data only."""
from datetime import date, timedelta

from app.catalog import service as cat
from app.purchasing.service import Purchasing
from app.sales.cash import CashDrawer
from app.sales.service import Sales
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import run_node
from tests.test_api import APICase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, item, one, invoice, sale] = process.argv.slice(1), b = await chromium.launch(), out = { errors: [] };
  const open = async (size, more) => { const ctx = await b.newContext({ viewport: size, ...more }), p = await ctx.newPage(); p.on('pageerror', (e) => out.errors.push(e.message));
    await p.goto(base + '/'); await p.waitForSelector('#loginForm');
    await p.evaluate(async ([u, w]) => { await fetch('/api/auth/login', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' },
      body: JSON.stringify({ username: u, password: w }) }); const { organization, user } = await (await fetch('/api/me')).json();
      localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); }, [user, pw]); return p; };
  const p = await open({ width: 1366, height: 768 }, {}), at = () => p.evaluate(() => [document.activeElement?.id, location.hash]);
  const go = async (h, ready) => { await p.goto('about:blank'); await p.goto(base + '/' + h); await p.waitForSelector(ready); await p.waitForTimeout(250); };
  // the items: typed with the hands on the keys only, Enter before the answers are drawn, then back
  await go('#/items', '#itemsBody tr'); out.items = await at();
  await p.keyboard.type('zanminute 20'); await p.keyboard.press('Enter'); await p.waitForFunction((i) => location.hash === '#/items/' + i, item); await p.waitForSelector('#app h1.ltr-name');      // the card's own title: the list he left has an h1 too
  await p.goBack(); await p.waitForFunction(() => document.querySelector('#q')?.value === 'zanminute 20' && document.querySelectorAll('#itemsBody tr').length === 1); out.back = await at();
  await p.keyboard.type('zanminute'); await p.waitForFunction(() => document.querySelectorAll('#itemsBody tr').length === 2); out.replaced = await p.evaluate(() => document.querySelector('#q').value);
  await go('#/pos', '#posQ'); await p.evaluate(() => { location.hash = '#/items'; }); await p.waitForSelector('#itemsBody tr'); await p.waitForTimeout(250); out.fresh = await p.evaluate(() => document.querySelector('#q').value);
  // the customers: two of one name stay a list, one alone opens
  await go('#/customers', '#cuBody tr'); out.customers = await at();
  await p.keyboard.type('زانوب'); await p.keyboard.press('Enter'); await p.waitForTimeout(700); out.two = [await p.evaluate(() => document.querySelectorAll('#cuBody tr').length), (await at())[1]];
  await p.keyboard.type(' وحيد'); await p.keyboard.press('Enter'); await p.waitForFunction((c) => location.hash === '#/customers/' + c, one); out.one = true;
  // a return by the number on the receipt
  await go('#/exchange', '#exF input'); await p.keyboard.type(sale); await p.keyboard.press('Enter'); await p.waitForSelector('#exSale [data-xr]'); await p.waitForTimeout(200);
  out.exchange = await p.evaluate(() => [document.querySelector('#exSale h2').innerText, 'xr' in document.activeElement.dataset]);
  // the row is pressed as it always was, though its number opened it: what he has begun to type stays
  await p.fill('#exSale [data-xr]', '1'); await p.fill('#exAdd [name=q]', 'zan'); await p.click('#exList [data-xs]'); await p.waitForTimeout(700);
  out.typed = [await p.inputValue('#exSale [data-xr]'), await p.inputValue('#exAdd [name=q]')];
  await p.click('#exF button'); await p.waitForFunction(() => document.querySelector('#exAdd [name=q]')?.value === '');      // asked again, it is read again
  // line 25 of 30 has a near expiry: the problem leads to its box
  await go('#/purchases/' + invoice, '[data-to-line]'); await p.click('[data-to-line]:text-is("سطر 25")'); await p.waitForTimeout(200);
  out.line = await p.evaluate(() => { const a = document.activeElement, r = a.getBoundingClientRect(), w = a.closest('.invoice-lines').getBoundingClientRect(), tr = a.closest('tr');
    return [tr.rowIndex, a.dataset.field, tr.hasAttribute('data-chosen'), r.top >= w.top && r.bottom <= w.bottom && r.bottom < innerHeight]; });
  // a phone: the keyboard waits to be asked
  const q = await open({ width: 390, height: 844 }, { hasTouch: true, isMobile: true });
  await q.goto(base + '/#/items'); await q.waitForSelector('#itemsBody tr'); await q.waitForTimeout(250); out.phone = await q.evaluate(() => document.activeElement === document.body);
  await q.goto(base + '/#/purchases/' + invoice); await q.waitForSelector('[data-to-line]'); await q.click('[data-to-line]:text-is("سطر 25")'); await q.waitForTimeout(300);
  out.phoneLine = await q.evaluate(() => { const a = document.activeElement, r = a.getBoundingClientRect(); return [a.dataset.field, r.top > 60 && r.bottom < innerHeight - 30]; });
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestTheMinutes(APICase):
    def test_reached_with_the_keys(self):
        CashDrawer(self.db).open(self.ctx, 0)
        cat.create_item(self.db, self.ctx, {"name_en": "Zanminute 10mg Tab", "public_price": 2000})
        item = cat.create_item(self.db, self.ctx, {"name_en": "Zanminute 20mg Tab", "public_price": 3000}, force=True)
        sales = Sales(self.db)
        sales.create_customer(self.ctx, name="زانوب الأولى")
        one = sales.create_customer(self.ctx, name="زانوب وحيد")
        buying = Purchasing(self.db, self.s)
        invoice = buying.create_manual(self.ctx, supplier_id=cat.create_supplier(self.db, self.ctx, name="مورد تجربة"))
        for n in range(30):
            it = cat.create_item(self.db, self.ctx, {"name_en": f"Zanline {n + 1:02d}", "public_price": 4000}, force=True)
            buying.add_line(self.ctx, invoice, {"item_id": it, "qty": 2, "public_price": 4000, "discount_bp": 2000,
                                                "expiry_date": (date.today() + timedelta(days=60 if n == 24 else 900)).isoformat()}, None, picked=True)
        service = cat.create_item(self.db, self.ctx, {"name_en": "Zanservice", "public_price": 1500, "is_service": 1})
        sid = sales.create(self.ctx)
        sales.add_line(self.ctx, sid, service, packs=1)
        done = sales.complete(self.ctx, sid, paid_cash=1500)
        o = run_node(self, SCRIPT, "owner", OWNER_PW, item, one, invoice, str(done["sale_no"]))
        self.assertEqual(o["errors"], [])
        self.assertEqual((o["items"], o["back"], o["replaced"], o["fresh"]), (["q", "#/items"], ["q", "#/items"], "zanminute", ""))
        self.assertEqual((o["customers"], o["two"], o["one"]), (["cuQ", "#/customers"], [2, "#/customers"], True))
        self.assertIn(str(done["sale_no"]), o["exchange"][0])
        self.assertTrue(o["exchange"][1], "the cursor stands in the quantity that comes back")
        self.assertEqual(o["typed"], ["1", "zan"])
        self.assertEqual((o["line"], o["phone"], o["phoneLine"]), ([25, "expiry_date", True, True], True, ["expiry_date", True]))
