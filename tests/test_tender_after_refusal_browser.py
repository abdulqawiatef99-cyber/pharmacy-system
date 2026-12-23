"""A change the server refuses leaves the total as it was, so what the customer handed over and «خليها رصيد للعميل» stay as they
were typed. When the refusal drew the payment side again without them, the next F9 sold at the exact amount and the change he
left was written nowhere. Driven in a real browser; synthetic data only."""
from app.catalog import service as cat
from app.sales.cash import CashDrawer
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_owner_plan_priority_1_2 import PlanCase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, field, typed] = process.argv.slice(1);
""" + LOGIN + r"""
  p.on('dialog', (d) => d.accept());
  await p.goto(base + '/#/pos');
  await p.waitForSelector('#posQ');
  await p.fill('#posQ', 'Trial Syrup');
  await p.waitForSelector('#posRes [data-add]');
  await p.click('#posRes [data-add="0"]');
  await p.waitForSelector('#posCart [data-qty]');
  await p.fill('#posCust', 'SYNTHETIC CUSTOMER');
  await p.waitForSelector('#posCustRes button');
  await p.click('#posCustRes button');
  await p.waitForSelector('#custClear', { state: 'attached' });
  await p.fill('#payGiven', '60');                               // 50.00 to pay: 10.00 is left as his credit
  await p.waitForSelector('#keepBox:not([hidden])');
  await p.check('#keepChange');
  const tender = () => p.evaluate(() => ({ given: document.querySelector('#payGiven').value, keep: document.querySelector('#keepChange').checked,
    shown: !document.querySelector('#keepBox').hidden, qty: document.querySelector('#posCart [data-qty]').value }));
  const out = { typed: await tender() };
  await p.fill(field, typed);                                    // the server refuses it
  await p.press(field, 'Enter');
  await p.waitForSelector('#toast.error:not([hidden])', { timeout: 10000 });
  await p.waitForTimeout(500);
  out.refused = { ...(await tender()), toast: (await p.textContent('#toast')).trim() };
  for (let i = 0; i < 3 && !(await p.$('#posAfter, .sale-done, [data-again], #doneNew')); i++) { await p.keyboard.press('F9'); await p.waitForTimeout(900); }
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestTheTenderStaysAfterARefusal(PlanCase):
    def setUp(self):
        super().setUp()
        CashDrawer(self.db).open(self.ctx, 10000)
        self.syrup = cat.create_item(self.db, self.ctx, {"name_en": "Trial Syrup 120ml", "pack_size": 1, "public_price": 5000})
        self.stock(self.syrup, 5, "30")
        self.customer = self.call("POST", "/api/customers", 201, json={"name": "SYNTHETIC CUSTOMER"})["id"]

    def _sold_with_his_change(self, field, typed, why):
        out = run_node(self, SCRIPT, "owner", OWNER_PW, field, typed)
        self.assertEqual(out["typed"], {"given": "60", "keep": True, "shown": True, "qty": "1"})
        self.assertIn(why, out["refused"].pop("toast"), out)
        self.assertEqual(out["refused"], out["typed"], out)                      # were «» and unchecked: the side was drawn anew
        sale = self.db.one("SELECT total, status FROM sales WHERE org_id=? AND customer_id=?", (self.ctx.org_id, self.customer))
        self.assertEqual((sale["status"], sale["total"]), ("completed", 5000), out)
        self.assertEqual(self.call("GET", f"/api/customers/{self.customer}")["balance"], -1000, out)     # the 10.00 he left is his

    def test_a_refused_quantity(self):
        self._sold_with_his_change("#posCart [data-qty]", "7", "الكمية المتاحة")

    def test_a_refused_discount_on_the_invoice(self):
        self._sold_with_his_change("#posInvAmt", "70", "")
