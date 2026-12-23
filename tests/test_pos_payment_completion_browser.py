"""Owner, at the machine: a credit invoice, switched away from and back, must be SAVED as credit. The buttons are not
the proof: the sale is completed and the payment stored on it (server answer and sale_payments) is read back.
Real Chromium."""
from datetime import date, timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.db import new_id
from app.inventory import service as inv
from app.sales.cash import CashDrawer
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

COMPLETE_SCRIPT = r"""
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
  const tab = async (i) => {
    await p.locator('[data-tab]').nth(i).click();
    await p.waitForFunction((n) => document.querySelectorAll('[data-tab]')[n]?.classList.contains('on'), i);
    await p.waitForSelector('#posSide [data-m]');
  };
  const complete = async () => {
    const [resp] = await Promise.all([
      p.waitForResponse((r) => /\/api\/sales\/[^/]+\/complete$/.test(r.url()) && r.request().method() === 'POST'),
      p.locator('#posDone').click(),
    ]);
    const body = await resp.json();
    return { status: resp.status(), id: body.id, payments: body.payments };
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
  await p.locator('#tabNew').click();
  await p.waitForFunction(() => document.querySelectorAll('[data-tab]').length === 2);
  await p.waitForSelector('#posQ');
  await add();
  await p.locator('#posSide [data-m="card"]').click();
  out.second_set = await method();
  await tab(0);                                  // back to the credit invoice
  out.first_back = await method();
  out.first_done = await complete();             // the sale is saved from here
  // the invoice that waits stays in its tab, beside a new empty one (it used to come back by itself, and the next
  // customer's box went on it, 23/12/2026): he presses it, and it is the card one
  await p.waitForFunction(() => { const t = document.querySelectorAll('[data-tab]'); return t.length === 2 && t[1].classList.contains('on'); });
  await tab(0);
  out.after_first = await method();
  out.second_done = await complete();
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestCompletedSaleKeepsInvoicePayment(APICase):
    def test_completed_sale_is_stored_with_the_payment_method_of_its_own_invoice(self):
        it = cat.create_item(self.db, self.ctx, {"name_en": "Stay Item", "public_price": 2000})
        cat.add_barcode(self.db, self.ctx, it, "6221043010380")
        with self.db.transaction():
            bt = inv.get_or_create_batch(self.db, self.ctx, it, "B1", (date.today() + timedelta(days=400)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=it, qty_delta=5, batch_id=bt, movement_type="purchase",
                              unit_cost=Decimal("5"))
            self.db.execute("INSERT INTO customers (id, org_id, name, credit_limit) VALUES (?,?,?,100000)",
                            (new_id(), self.ctx.org_id, "عميل الآجل"))
        CashDrawer(self.db).open(self.ctx, 0)
        out = run_node(self, COMPLETE_SCRIPT, "owner", OWNER_PW, "6221043010380")
        self.assertEqual(out["first_back"], ["credit"])
        self.assertEqual(out["after_first"], ["card"])
        for key in ("first_done", "second_done"):
            self.assertEqual(out[key]["status"], 200, out[key])

        def stored(sale_id):
            return [r["method"] for r in self.db.all(
                "SELECT method FROM sale_payments WHERE sale_id = ? ORDER BY created_at, id", (sale_id,))]
        # the stored payment, read from the database: the credit invoice is credit, not cash
        self.assertEqual(stored(out["first_done"]["id"]), ["credit"])
        self.assertEqual(stored(out["second_done"]["id"]), ["card"])
        # and the server's own answer says the same
        self.assertEqual([p["method"] for p in out["first_done"]["payments"]], ["credit"])
        self.assertEqual([p["method"] for p in out["second_done"]["payments"]], ["card"])
