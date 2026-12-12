"""Owner 10/12/2026 (the inspectors' test purchase), Codex P1 on #776: an item with a legal dispensing rule opens the
full-screen red warning the moment it enters the invoice; the cashier closes it himself, and it does not open again
for the same ingredient in the same invoice (more of the item, or another item with the same ingredient)."""
from datetime import date, timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.inventory import service as inv
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  const opened = () => p.evaluate(() => !!document.querySelector('#regDlg')?.open);
  const add = async (q) => {
    await p.locator('#posQ').fill(q);
    await p.waitForSelector('#posRes [data-kind=pack]');
    const saved = p.waitForResponse((r) => r.url().includes('/api/sales') && r.request().method() !== 'GET');
    await p.locator('#posRes [data-kind=pack]').first().click();
    await saved;
    await p.waitForTimeout(300);
  };
  await p.goto(base + '/#/pos');
  await p.waitForSelector('#posQ');
  await add('Gabatest');
  await p.waitForSelector('#regDlg[open]', { timeout: 10000 });
  const first = await opened();
  const text = await p.locator('#regDlg').innerText();
  await p.locator('#regDlg button').click();
  await p.waitForFunction(() => !document.querySelector('#regDlg').open, null, { timeout: 10000 });
  const closed = !(await opened());
  const more = p.waitForResponse((r) => r.url().includes('/api/sales') && r.request().method() !== 'GET');
  await p.locator('table.cart [data-plus]').first().click();
  await more;
  await p.waitForTimeout(300);
  const afterMore = await opened();
  await add('Gabaother');
  const afterSecond = await opened();
  const lines = await p.locator('table.cart [data-minus]').count();
  console.log(JSON.stringify({ first, text, closed, afterMore, afterSecond, lines }));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestRegDialogInBrowser(APICase):
    def test_the_warning_opens_once_per_ingredient_per_invoice(self):
        for name in ("Gabatest 300mg 50 cap", "Gabaother 400mg 50 cap"):
            it = cat.create_item(self.db, self.ctx, {"name_en": name, "active_ingredient": "Gabapentin",
                                                     "public_price": 10000})
            with self.db.transaction():
                b = inv.get_or_create_batch(self.db, self.ctx, it, "G1", (date.today() + timedelta(days=400)).isoformat())
                inv.post_movement(self.db, self.ctx, item_id=it, qty_delta=9, batch_id=b, movement_type="purchase",
                                  unit_cost=Decimal("20"))
        out = run_node(self, SCRIPT, "owner", OWNER_PW)
        self.assertTrue(out["first"])                     # opens the moment the item enters the invoice
        self.assertIn("Gabatest", out["text"])
        self.assertTrue(out["closed"])                    # the cashier closes it himself
        self.assertFalse(out["afterMore"])                # one more box of the same item: no second dialog
        self.assertFalse(out["afterSecond"])              # another item, same ingredient, same invoice: none either
        self.assertEqual(out["lines"], 2)


EXCHANGE = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, saleNo] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.goto(base + '/#/exchange');
  await p.waitForSelector('#exF');
  await p.locator('#exF input[name=q]').fill(saleNo);
  await p.locator('#exF button').click();
  await p.waitForSelector('#exList [data-xs]');
  await p.locator('#exList [data-xs]').first().click();
  await p.waitForSelector('#exAdd');
  await p.locator('#exAdd input[name=q]').fill('Gabatest');
  const saved = p.waitForResponse((r) => r.url().includes('/lines') && r.request().method() === 'POST');
  await p.locator('#exAdd button').click();
  await saved;
  await p.waitForSelector('#regDlg[open]', { timeout: 10000 });
  const text = await p.locator('#regDlg').innerText();
  console.log(JSON.stringify({ opened: true, text }));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestRegDialogOnExchange(APICase):
    def test_a_regulated_replacement_item_warns_when_added(self):      # Codex P2 on #789
        from app.sales.cash import CashDrawer
        from app.sales.service import Sales
        ids = {}
        for name, ingredient in (("Panatest 24 tab", None), ("Gabatest 300mg 50 cap", "Gabapentin")):
            it = cat.create_item(self.db, self.ctx, {"name_en": name, "active_ingredient": ingredient,
                                                     "public_price": 10000})
            with self.db.transaction():
                b = inv.get_or_create_batch(self.db, self.ctx, it, "G1", (date.today() + timedelta(days=400)).isoformat())
                inv.post_movement(self.db, self.ctx, item_id=it, qty_delta=9, batch_id=b, movement_type="purchase",
                                  unit_cost=Decimal("20"))
            ids[name] = it
        CashDrawer(self.db).open(self.ctx, 0)
        s = Sales(self.db)
        sid = s.create(self.ctx)
        d = s.add_line(self.ctx, sid, ids["Panatest 24 tab"], units=1)
        done = s.complete(self.ctx, sid, paid_cash=d["total"])
        out = run_node(self, EXCHANGE, "owner", OWNER_PW, str(done["sale_no"]))
        self.assertTrue(out["opened"])
        self.assertIn("Gabatest", out["text"])
