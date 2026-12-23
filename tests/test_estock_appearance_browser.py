"""Real-browser checks for the per-user E-Stock look, on disposable pharmacy data."""
import json
from datetime import date, timedelta
from decimal import Decimal

from app.catalog import service as catalog
from app.core import accounts
from app.inventory import service as inventory
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase, H


SCRIPT = r"""
const assert = require('node:assert/strict');
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, kind, code] = process.argv.slice(1);
""" + LOGIN + r"""
  const errors = [];
  p.on('pageerror', (e) => errors.push(String(e)));
  await p.evaluate(async () => {
    const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 }));
  });
  const visit = async (page, ready) => {
    await p.goto(`${base}/#/${page}`);
    await p.waitForSelector(ready);
  };
  const select = async (name, value) => {
    const out = p.waitForResponse((r) => r.url().endsWith('/api/me/prefs') && r.request().method() === 'PUT');
    await p.locator(`[name="${name}"][value="${value}"]`).check();
    assert.equal((await out).status(), 200);
  };
  const links = () => p.locator('#estockDock a').evaluateAll((nodes) => nodes.map((a) => a.getAttribute('href')));
  const headers = () => p.locator('#posCart thead th').allTextContents();
  const due = () => p.locator('.pos-bar .due b').textContent();
  const settle = () => p.evaluate(() => new Promise((ok) => requestAnimationFrame(() => requestAnimationFrame(ok))));
  const shot = async (name) => {
    if (process.env.ESTOCK_PROOF_DIR) {
      await p.evaluate(() => window.scrollTo(0, 0)); await settle();
      await p.screenshot({ path: `${process.env.ESTOCK_PROOF_DIR}/${name}.png` });
    }
  };
  await p.setViewportSize({width: 1366, height: 768});
  await visit('me', '[name="theme"][value="estock"]');
  assert.equal(await p.locator('[name="theme"][value="estock"]').isChecked(), false);
  assert.equal(await p.locator('#estockDock').isVisible(), false);
  await select('theme', 'estock');
  await p.locator('#estockDock').waitFor();
  if (kind === 'restricted') {
    assert.deepEqual(await links(), ['#/shortages', '#/items', '#/sales', '#/customers']);
    await visit('pos', '#posCart thead');
    assert(!((await headers()).includes('الرصيد')));
    assert.equal(await p.locator('#estockDock a[href="#/money"]').count(), 0);
    assert.deepEqual(errors, []);
    console.log(JSON.stringify({ restricted: true })); await b.close(); return;
  }
  assert.deepEqual(await links(), ['#/shortages', '#/items', '#/purchases', '#/sales', '#/customers']);
  const writes = [];
  const noteWrite = (r) => { if (r.url().includes('/api/') && !['GET','HEAD'].includes(r.method())) writes.push(r.url()); };
  p.on('request', noteWrite);
  await p.locator('#estockDock a[href="#/items"]').click();
  await p.waitForSelector('#itTable');
  await p.mouse.move(700, 400); await p.evaluate(() => document.activeElement.blur());      // a link rested on has no address
  assert.equal(await p.locator('#estockDock a[aria-current="page"]').getAttribute('href'), '#/items');
  assert.deepEqual(writes, []);
  p.off('request', noteWrite);
  await visit('pos', '#posCart thead');
  assert.deepEqual(await headers(), ['الصنف', 'الصلاحية', 'الوحدة', 'الكمية', 'سعر البيع', 'الرصيد', 'قبل الخصم', 'خصم', 'بعد الخصم', 'حذف']);
  assert.equal(await p.locator('html').getAttribute('dir'), 'rtl');
  assert.equal(await p.locator('#estockSaleTools [data-estock-click="posDone"]').isDisabled(), true);
  await p.locator('#estockSaleTools [data-estock-click="item"]').click();
  assert.equal(await p.evaluate(() => document.activeElement.id), 'posQ');
  await p.locator('#posQ').fill(code); await p.locator('#posQ').press('Enter');
  await p.locator('#posCart [data-plus]').waitFor();
  await p.locator('#posCart [data-plus]').click();
  await p.waitForFunction(() => document.querySelector('.pos-bar .due b')?.textContent.includes('50'));
  const amount = await due();
  assert.equal(await p.locator('.pos-bar .due span').first().textContent(), 'الصافي المطلوب');
  const bounds = async () => Promise.all(['#estockDock', '#estockSaleTools', '#posCart', '#posDone'].map((s) => p.locator(s).boundingBox()));
  const checkDesktop = async () => {
    await settle();
    const [dock, tools, cart] = await bounds();
    assert(tools.x + tools.width < cart.x, JSON.stringify({tools, cart}));
    assert(cart.x + cart.width <= dock.x, JSON.stringify({cart, dock}));
  };
  await checkDesktop(); await shot('estock-look-ar-desktop');
  await visit('me', '[name="lang"][value="en"]'); await select('lang', 'en');
  await p.waitForFunction(() => document.documentElement.dir === 'ltr');
  await visit('pos', '#posCart thead');
  await p.getByText('Net amount due', {exact: true}).waitFor();
  assert.equal(await due(), amount);
  await checkDesktop(); await shot('estock-look-en-desktop');
  await p.setViewportSize({width: 390, height: 650}); await settle();
  const compact = await p.evaluate(() => {
    const visible = (sel) => {
      const el = document.querySelector(sel), r = el.getBoundingClientRect();
      const hit = document.elementFromPoint(r.x + r.width/2, r.y + r.height/2);
      return el.contains(hit) && r.top >= 0 && r.bottom <= innerHeight;
    };
    return { dock: getComputedStyle(document.querySelector('#estockDock')).position,
      tools: !!document.querySelector('#posTools #estockSaleTools'),
      search: visible('#posQ'), pay: visible('#posDone'),
      overflow: document.documentElement.scrollWidth - innerWidth,
      cartHeight: document.querySelector('#posCart .invoice-lines').getBoundingClientRect().height };
  });
  assert.notEqual(compact.dock, 'fixed');
  assert(compact.tools && compact.search && compact.pay && compact.overflow <= 1 && compact.cartHeight > 0, JSON.stringify(compact));
  await shot('estock-look-en-390');
  await p.setViewportSize({width: 1366, height: 768}); await settle();
  const setTopbar = async (pos) => {
    const status = await p.evaluate(async (topbar) => (await fetch('/api/settings/ui', {method: 'PUT',
      headers: {'Content-Type': 'application/json', 'X-Requested-With': 'pharm'}, body: JSON.stringify({topbar})})).status, pos);
    assert.equal(status, 200);
    await p.reload(); await p.waitForSelector('#posCart thead'); await settle();
  };
  for (const pos of ['right', 'left', 'bottom']) {
    await setTopbar(pos);
    await checkDesktop();
    const [dock, nav] = await Promise.all(['#estockDock','#topbar'].map((s) => p.locator(s).boundingBox()));
    assert(dock.x + dock.width <= nav.x + 1 || nav.x + nav.width <= dock.x + 1 ||
           dock.y + dock.height <= nav.y + 1 || nav.y + nav.height <= dock.y + 1, JSON.stringify({pos, dock, nav}));
  }
  await setTopbar('top');
  await visit('me', '[name="theme"][value="light"]'); await select('theme', 'light');
  await p.locator('#estockDock').waitFor({state: 'hidden'});
  await visit('pos', '#posCart thead');
  assert.equal(await p.locator('#estockSaleTools').count(), 0);
  assert.equal((await headers()).length, 7);
  assert.equal(await due(), amount);
  assert.equal(await p.locator('body').getAttribute('data-estock'), null);
  await shot('estock-look-off');
  await visit('me', '[name="theme"][value="estock"]'); await select('theme', 'estock');
  await p.locator('#estockDock').waitFor();
  await visit('pos', '#posCart thead');
  const paid = p.waitForResponse((r) => r.url().endsWith('/complete') && r.request().method() === 'POST');
  await p.locator('#estockSaleTools [data-estock-click="posDone"]').click();
  assert.equal((await paid).status(), 200);
  await p.waitForSelector('#saleDone');
  assert.deepEqual(errors, []);
  console.log(JSON.stringify({ checkout: true, compact, restored: true })); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestEstockLook(APICase):
    def test_owner_layout_sale_and_restore_the_original_view(self):
        code = "6221043010401"
        item = catalog.create_item(self.db, self.ctx, {"name_en": "Synthetic E-Stock Item", "public_price": 2500})
        catalog.add_barcode(self.db, self.ctx, item, code)
        with self.db.transaction():
            batch = inventory.get_or_create_batch(self.db, self.ctx, item, "TEST", (date.today() + timedelta(days=400)).isoformat())
            inventory.post_movement(self.db, self.ctx, item_id=item, qty_delta=20, batch_id=batch,
                                    movement_type="purchase", unit_cost=Decimal("5"))
        self.http_login()
        opened = self.c.post("/api/cash/open", json={"opening_cash": 10000}, headers=H)
        self.assertEqual(opened.status_code, 201, opened.text)
        out = run_node(self, SCRIPT, "owner", OWNER_PW, "owner", code)
        self.assertTrue(out["checkout"] and out["restored"], out)
        completed = self.db.one("SELECT count(*) n, sum(total) total FROM sales WHERE status='completed'")
        self.assertEqual((completed["n"], completed["total"]), (1, 5000))

    def test_shortcuts_and_stock_column_obey_the_signed_in_users_grants(self):
        user = "fixture-limited"
        accounts.add_user(self.db, self.ctx, username=user, full_name="Fixture Limited", password=OWNER_PW,
                          role_code="assistant")
        with self.db.transaction():
            self.db.execute("UPDATE roles SET permissions=? WHERE org_id=? AND code='assistant'",
                            (json.dumps(["items.read", "sales.read", "sales.create"]), self.ctx.org_id))
        self.assertEqual(run_node(self, SCRIPT, user, OWNER_PW, "restricted", ""), {"restricted": True})
