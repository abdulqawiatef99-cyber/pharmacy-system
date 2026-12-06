"""Owner, at the machine: the payment method set on an open invoice (credit on a customer with a balance, a split)
came back as cash after moving to another invoice and back. It now stays with the invoice itself. Real Chromium."""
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
  const add = async () => {
    await p.locator('#posQ').focus();
    await p.keyboard.type(code, { delay: 5 }); await p.keyboard.press('Enter');
    await p.waitForFunction(() => document.querySelectorAll('table.cart [data-minus]').length === 1);
  };
  await p.goto(base + '/#/pos');
  await p.waitForSelector('#posQ');
  await add();
  await p.locator('#posCust').fill('عميل الآجل');
  await p.waitForSelector('#posCustRes [data-cust]');
  await p.locator('#posCustRes [data-cust]').first().click();
  await p.waitForSelector('#posSide [data-m="credit"]:not([disabled])');
  await p.locator('#posSide [data-m="credit"]').click();
  out.first_set = await method();
  // another invoice: a fresh one starts as cash
  await p.locator('#tabNew').click();
  await p.waitForFunction(() => document.querySelectorAll('[data-tab]').length === 2);
  await p.waitForSelector('#posQ');
  out.second_fresh = await method();
  await p.locator('#posSide [data-m="card"]').click();
  out.second_set = await method();
  // back to the first
  await p.locator('[data-tab]').first().click();
  await p.waitForFunction(() => document.querySelector('[data-tab].on') === document.querySelector('[data-tab]'));
  await p.waitForSelector('#posSide [data-m]');
  out.first_back = await method();
  await p.locator('[data-tab]').nth(1).click();
  await p.waitForFunction(() => document.querySelector('[data-tab].on') === document.querySelectorAll('[data-tab]')[1]);
  await p.waitForSelector('#posSide [data-m]');
  out.second_back = await method();
  // a split on the first invoice
  await p.locator('[data-tab]').first().click();
  await p.waitForFunction(() => document.querySelector('[data-tab].on') === document.querySelector('[data-tab]'));
  await p.waitForSelector('#splitOn', { state: 'attached' });
  await p.locator('#splitOn').dispatchEvent('click');
  await p.waitForSelector('[data-pa]', { state: 'attached' });
  await p.locator('#partAdd').dispatchEvent('click');
  out.split_set = await p.$$eval('[data-pm]', (s) => s.map((x) => x.value));
  await p.locator('[data-tab]').nth(1).click();
  await p.waitForFunction(() => document.querySelector('[data-tab].on') === document.querySelectorAll('[data-tab]')[1]);
  await p.waitForSelector('#posSide [data-m]');
  out.second_after_split = { split: await p.locator('[data-pa]').count(), method: await method() };
  await p.locator('[data-tab]').first().click();
  await p.waitForFunction(() => document.querySelector('[data-tab].on') === document.querySelector('[data-tab]'));
  await p.waitForSelector('[data-pa]', { state: 'attached', timeout: 3000 }).catch(() => null);
  out.split_back = await p.$$eval('[data-pm]', (s) => s.map((x) => x.value));
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestPaymentStaysWithTheInvoice(APICase):
    def test_method_and_split_survive_moving_between_invoices(self):
        it = cat.create_item(self.db, self.ctx, {"name_en": "Stay Item", "public_price": 2000})
        cat.add_barcode(self.db, self.ctx, it, "6221043010380")
        with self.db.transaction():
            bt = inv.get_or_create_batch(self.db, self.ctx, it, "B1", (date.today() + timedelta(days=400)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=it, qty_delta=5, batch_id=bt, movement_type="purchase",
                              unit_cost=Decimal("5"))
            self.db.execute("INSERT INTO customers (id, org_id, name, credit_limit) VALUES (?,?,?,100000)",
                            (new_id(), self.ctx.org_id, "عميل الآجل"))
        CashDrawer(self.db).open(self.ctx, 0)
        out = run_node(self, SCRIPT, "owner", OWNER_PW, "6221043010380")
        self.assertEqual(out["first_set"], ["credit"])
        self.assertEqual(out["second_fresh"], ["cash"])
        self.assertEqual(out["second_set"], ["card"])
        self.assertEqual(out["first_back"], ["credit"])        # the owner's case: it came back as cash
        self.assertEqual(out["second_back"], ["card"])
        self.assertEqual(out["split_back"], out["split_set"])
        self.assertEqual(out["second_after_split"], {"split": 0, "method": ["card"]})
