"""The list of the sales invoices on a phone (a day walked with a thumb, 25/12/2026): the first invoice stood at 1,952 px of a glass of 844, under every
filter and every figure. The list comes first: the rest of its filters and of its figures wait behind one line each, a filter that is in use stays in
sight, and the paper has every figure. A wide screen has no such line. Synthetic data only."""
from datetime import date, timedelta
from decimal import Decimal

from app.catalog import service as catalog
from app.inventory import service as inventory
from app.sales.cash import CashDrawer
from app.sales.service import Sales
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import run_node
from tests.test_api import APICase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1), b = await chromium.launch(), out = { errors: [] };
  const enter = async (o) => { const p = await (await b.newContext(o)).newPage(); p.on('pageerror', (e) => out.errors.push(e.message)); await p.goto(base + '/'); await p.waitForSelector('#loginForm');
    await p.evaluate(async ([u, w]) => { await fetch('/api/auth/login', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ username: u, password: w }) });
      const { organization, user } = await (await fetch('/api/me')).json(); localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); }, [user, pw]);
    await p.goto(base + '/#/sales'); await p.reload(); await p.waitForSelector('#iTable tbody tr[data-id]'); await p.waitForTimeout(300); return p; };
  const seen = (p) => p.evaluate(() => { const all = [...document.querySelectorAll('.more-part')]; return [all.filter((e) => e.checkVisibility()).length, all.length]; });
  const rows = (p, n) => p.waitForFunction((n) => document.querySelectorAll('#iTable tbody tr[data-id]').length === n, n);
  const p = await enter({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });
  // ---- the first invoice is on the glass as the list opens, with the three figures he looks for
  out.first = await p.evaluate(() => { const r = document.querySelector('#iTable tbody tr').getBoundingClientRect(), bar = document.querySelector('#alertBar')?.getBoundingClientRect().height || 0; return r.top < innerHeight - bar - 40; });
  out.folded = await seen(p); out.figures = await p.evaluate(() => [...document.querySelectorAll('#iBox .totals > div')].filter((d) => d.checkVisibility()).map((d) => d.innerText.replace(/\s+/g, ' ').trim()));
  // ---- the closer search: opened, used, closed again; what is in use stays in sight
  const [closer, more] = [p.locator('section > .phone-more > summary'), p.locator('#iBox > .phone-more > summary')];
  await closer.tap(); await p.waitForTimeout(100); await p.tap('[data-it=credit]'); await rows(p, 1); await closer.tap(); await p.waitForTimeout(100);
  out.inUse = await p.evaluate(() => [document.querySelector('[data-it=credit]').checkVisibility(), document.querySelector('#iFh').checkVisibility(), document.querySelector('#iItem').checkVisibility()]);
  await p.tap('[data-it=credit]'); await rows(p, 3); out.notInUse = await p.evaluate(() => document.querySelector('[data-it=credit]').checkVisibility());
  // ---- the other figures and the papers: open, and still open after the next answer
  await more.tap(); await p.waitForTimeout(100); out.opened = await p.evaluate(() => [...document.querySelectorAll('#iBox .more-part')].every((e) => e.checkVisibility())); await p.tap('[data-ip=today]'); await p.waitForTimeout(600); await rows(p, 3);
  out.stays = await p.evaluate(() => document.querySelector('#iXl').checkVisibility() && document.querySelector('#iAll').checkVisibility()); await more.tap();
  // ---- the paper made while they are folded has every figure and no line to press
  await p.evaluate(() => { window.print = () => {}; document.querySelector('[data-pr=short]').click(); }); await p.emulateMedia({ media: 'print' });
  out.paper = await p.evaluate(() => { const box = document.querySelector('#printArea .totals'); return [box.children.length, [...box.querySelectorAll('div, b')].every((d) => d.checkVisibility()), !!document.querySelector('#printArea .phone-more')]; });
  const wide = await enter({ viewport: { width: 1366, height: 768 } }); out.wide = [await seen(wide), await wide.evaluate(() => [...document.querySelectorAll('.phone-more')].some((d) => d.checkVisibility()))];
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestTheListOfInvoicesOnAPhone(APICase):
    def test_the_list_comes_first(self):
        item = catalog.create_item(self.db, self.ctx, {"name_en": "Phone Item", "pack_size": 1, "public_price": 1000}, barcodes=["6221043010397"])
        with self.db.transaction():
            lot = inventory.get_or_create_batch(self.db, self.ctx, item, "B1", (date.today() + timedelta(days=700)).isoformat())
            inventory.post_movement(self.db, self.ctx, item_id=item, qty_delta=50, batch_id=lot, movement_type="purchase", unit_cost=Decimal("5"))
        CashDrawer(self.db).open(self.ctx, 0)
        sales = Sales(self.db)
        customer = sales.create_customer(self.ctx, name="عميل تجربة", phone="01000000111", credit_limit=100000)
        for who in (None, None, customer):
            sid = sales.create(self.ctx, who)
            total = sales.add_line(self.ctx, sid, item, units=1)["total"]
            sales.complete(self.ctx, sid, payments=[{"method": "credit" if who else "cash", "amount": total}])
        out = run_node(self, SCRIPT, "owner", OWNER_PW)
        self.assertEqual(out["errors"], [])
        self.assertTrue(out["first"], "the first invoice is under the glass")
        self.assertEqual(out["folded"][0], 0)
        self.assertGreater(out["folded"][1], 12)
        self.assertEqual(out["figures"], ["الفواتير 3", "الصافي 30.00", "النقدي 20.00"])
        self.assertEqual(out["inUse"], [True, False, False], "a filter that is in use went out of sight")
        self.assertFalse(out["notInUse"])
        self.assertTrue(out["opened"])
        self.assertTrue(out["stays"], "the next answer folded what he had opened")
        self.assertEqual(out["paper"][1:], [True, False], "a figure is missing on the paper")
        self.assertGreater(out["paper"][0], 10)
        self.assertEqual(out["wide"], [[out["wide"][0][1]] * 2, False], "the wide screen changed")
