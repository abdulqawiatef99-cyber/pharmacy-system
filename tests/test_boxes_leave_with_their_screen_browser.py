"""A box of the sale, or of a return, leaves with the screen it was opened on (the owner's day on the phone, 24/12/2026).

The phone's «back» took the sale away and the price's box stayed over the first screen: «غيّر السعر» there answered an error in English, and the
price had changed on an invoice he no longer saw. A return confirmed the same way was never written, after the money had been given."""
from datetime import timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.core.clock import local_today
from app.inventory import service as inv
from app.sales.cash import CashDrawer
from app.sales.service import Sales
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import run_node
from tests.test_api import APICase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, sold] = process.argv.slice(1), b = await chromium.launch(), out = { errors: [], left: {} };
  const p = await (await b.newContext({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true })).newPage();
  p.on('pageerror', (e) => out.errors.push(e.message)); p.on('dialog', (d) => d.accept());
  await p.goto(base + '/'); await p.waitForSelector('#loginForm');
  await p.evaluate(async ([u, w]) => { await fetch('/api/auth/login', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' },
    body: JSON.stringify({ username: u, password: w }) }); const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); }, [user, pw]);
  const writes = []; p.on('request', (r) => { if (r.method() !== 'GET' && /\/api\/(sales|customers)/.test(r.url())) writes.push(`${r.method()} ${new URL(r.url()).pathname.split('/').at(-1)}`); });
  const boxes = () => p.locator('dialog[open]').count(), at = () => p.evaluate(() => location.hash);
  const screen = async (hash, sel) => { await p.evaluate((h) => { location.hash = h; }, hash); await p.waitForSelector(sel); await p.waitForTimeout(250); };
  // from the first screen to the sale, a box opened there, and the phone's «back»
  const back = async (name, open) => {
    await screen('#/home', '#app h1, #app h2'); await screen('#/pos', '#posQ'); await open(); await p.waitForSelector('dialog[open]'); const n = writes.length;
    await p.goBack(); await p.waitForFunction(() => location.hash === '#/home'); await p.waitForTimeout(300); out.left[name] = { boxes: await boxes(), wrote: writes.slice(n) };
  };
  await screen('#/home', '#app h1, #app h2'); await screen('#/pos', '#posQ'); await p.fill('#posQ', 'Zentrovex'); await p.waitForSelector('#posRes [data-add]'); await p.click('#posRes [data-add][data-kind=pack]'); await p.waitForSelector('#posCart [data-rm]');
  await back('price', () => p.click('#posCart [data-price-pick]'));
  await back('lot', () => p.click('#posCart [data-lot-pick]'));
  await back('quantity', async () => { await p.fill('#posQ', 'Zentrovex'); await p.waitForSelector('#posRes [data-mix]'); await p.click('#posRes [data-mix]'); });
  // the price was on its way when he left: it is saved, nothing is said in English, and it stands on the line when he is back
  await p.route('**/api/sales/*/lines/*', async (r) => { await new Promise((ok) => setTimeout(ok, 700)); await r.continue(); });
  await screen('#/pos', '#posQ'); await p.click('#posCart [data-price-pick]'); await p.waitForSelector('dialog[open] [name=p]'); await p.fill('dialog[open] [name=p]', '45'); await p.click('dialog[open] [data-ok]');
  await p.goBack(); await p.waitForFunction(() => location.hash === '#/home'); await p.waitForTimeout(1300);
  out.late = { boxes: await boxes(), said: await p.evaluate(() => { const t = document.querySelector('#toast'); return t && !t.hidden ? t.innerText : ''; }) };
  await screen('#/pos', '#posQ'); out.late.price = (await p.innerText('#posCart [data-price-pick]')).trim();
  await back('customer', async () => { if (!await p.isVisible('#posCustNew')) await p.click('#posDetailsToggle'); await p.click('#posCustNew'); });
  // a return: the confirmation is open, then «back»
  await screen('#/sales/' + sold, '[data-ret]'); await p.fill('[data-ret]', '1'); await p.fill('#rReason', 'العميل غيّر رأيه'); await p.click('#rGo'); await p.waitForSelector('#rConfirm[open]');
  const n = writes.length; await p.goBack(); await p.waitForFunction((s) => location.hash !== '#/sales/' + s, sold); await p.waitForTimeout(400); out.left.return = { boxes: await boxes(), wrote: writes.slice(n) };
  // and the box itself still works where it stands
  await screen('#/sales/' + sold, '[data-ret]'); await p.fill('[data-ret]', '1'); await p.fill('#rReason', 'العميل غيّر رأيه'); await p.click('#rGo'); await p.waitForSelector('#rConfirm[open]'); await p.click('#rConfirm [value=ok]');
  await p.waitForFunction(() => !document.querySelector('dialog[open]')); await p.waitForTimeout(700); out.at = await at();
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestBoxesLeaveWithTheirScreen(APICase):
    def test_the_phones_back(self):
        item = cat.create_item(self.db, self.ctx, {"name_en": "Zentrovex 20mg 20 tab", "pack_size": 2, "base_unit_name": "شريط", "public_price": 5000}, force=True)
        with self.db.transaction():
            for batch, days in (("A", 400), ("B", 700)):
                lot = inv.get_or_create_batch(self.db, self.ctx, item, batch, (local_today() + timedelta(days=days)).isoformat())
                inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=20, batch_id=lot, movement_type="purchase", unit_cost=Decimal("5"))
        CashDrawer(self.db).open(self.ctx, 0)
        s = Sales(self.db)
        sold = s.create(self.ctx)
        s.add_line(self.ctx, sold, item, packs=2)
        s.complete(self.ctx, sold, paid_cash=10000)
        out = run_node(self, SCRIPT, "owner", OWNER_PW, sold)
        self.assertEqual(out["errors"], [])
        for name, got in out["left"].items():
            with self.subTest(box=name):
                self.assertEqual(got, {"boxes": 0, "wrote": []})
        self.assertEqual(sorted(out["left"]), ["customer", "lot", "price", "quantity", "return"])
        self.assertEqual(out["late"], {"boxes": 0, "said": "", "price": "45.00"})
        self.assertEqual(out["at"], f"#/sales/{sold}")
        self.assertEqual([r["total"] for r in self.db.all("SELECT total FROM sale_returns WHERE sale_id=?", (sold,))], [2500])      # one strip, once
