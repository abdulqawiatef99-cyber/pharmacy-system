"""A customer marked «آجل فقط» on the real sale screen (Chromium): his invoice starts on credit with its badge, a
click on cash with no reason keeps it on credit, and with a written reason the cash is taken. Synthetic data only."""
from datetime import date, timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.db import new_id
from app.inventory import service as inv
from app.sales.cash import CashDrawer
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, code] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {};
  const method = () => p.$$eval('#posSide [data-m]', (bs) => bs.filter((b) => b.classList.contains('on')).map((b) => b.dataset.m));
  await p.goto(base + '/#/pos');
  await p.waitForSelector('#posQ');
  await p.locator('#posQ').focus();
  await p.keyboard.type(code, { delay: 5 }); await p.keyboard.press('Enter');
  await p.waitForFunction(() => document.querySelectorAll('table.cart [data-minus]').length === 1);
  await p.locator('#posCust').fill('مستشفى تجربة');
  await p.waitForSelector('#posCustRes [data-cust]');
  await p.locator('#posCustRes [data-cust]').first().click();
  await p.waitForSelector('#posCreditOnly', { state: 'attached' });
  out.start = await method();
  out.badge = (await p.locator('#posCreditOnly').textContent()).trim();
  // cash with no reason: the box is dismissed, the invoice stays on credit
  p.once('dialog', (d) => d.dismiss());
  await p.locator('#posSide [data-m="cash"]').click();
  await p.waitForTimeout(300);
  out.no_reason = await method();
  // the split link with no reason (Codex P2 on #822): asked too, and dismissed it stays on credit with no split
  p.once('dialog', (d) => { out.split_asked = d.message().includes('آجل فقط'); d.dismiss(); });
  await p.locator('#splitOn').dispatchEvent('click');
  await p.waitForTimeout(300);
  out.split_dismissed = { method: await method(), parts: await p.locator('[data-pa]').count() };
  // cash with a written reason: taken
  p.once('dialog', (d) => d.accept('العميل دفع نقدي هذه المرة'));
  await p.locator('#posSide [data-m="cash"]').click();
  await p.waitForFunction(() => document.querySelector('#posSide [data-m="cash"]')?.classList.contains('on'));
  out.with_reason = await method();
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestCreditOnlyOnTheSaleScreen(APICase):
    def test_starts_on_credit_and_cash_needs_a_reason(self):
        it = cat.create_item(self.db, self.ctx, {"name_en": "Credit Only Item", "public_price": 2000})
        cat.add_barcode(self.db, self.ctx, it, "6221043010397")
        with self.db.transaction():
            bt = inv.get_or_create_batch(self.db, self.ctx, it, "B1", (date.today() + timedelta(days=400)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=it, qty_delta=5, batch_id=bt, movement_type="purchase",
                              unit_cost=Decimal("5"))
            self.db.execute("INSERT INTO customers (id, org_id, name, credit_limit, credit_only) VALUES (?,?,?,100000,1)",
                            (new_id(), self.ctx.org_id, "مستشفى تجربة"))
        CashDrawer(self.db).open(self.ctx, 0)
        out = run_node(self, SCRIPT, "owner", OWNER_PW, "6221043010397")
        self.assertEqual(out["start"], ["credit"])
        self.assertIn("آجل فقط", out["badge"])
        self.assertEqual(out["no_reason"], ["credit"])
        self.assertTrue(out["split_asked"])
        self.assertEqual(out["split_dismissed"], {"method": ["credit"], "parts": 0})
        self.assertEqual(out["with_reason"], ["cash"])
