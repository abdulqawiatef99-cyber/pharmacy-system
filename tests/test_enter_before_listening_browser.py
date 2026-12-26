"""Enter pressed before the screen listens never opens the program again (24/12/2026, an answer that comes late as on a phone).

The exchange drew its search box and then waited for the list of payment devices before it listened: Enter in that moment was the browser's own sending
of the form, the whole program was loaded again and the invoice's number was gone. Synthetic data only."""
from datetime import date, timedelta
from decimal import Decimal

from app.inventory import service as inventory
from app.sales.cash import CashDrawer
from app.sales.service import Sales
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, item] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {};
  await p.goto(base + '/#/home'); await p.reload(); await p.waitForSelector('#topbar:not([hidden])'); await p.waitForTimeout(400); await p.evaluate(() => { window.same = true; });
  // ---- the exchange: the devices' answer is two seconds late, the number is typed and entered at once
  await p.route('**/api/payment-channels', async (r) => { await new Promise((ok) => setTimeout(ok, 2000)); await r.continue().catch(() => {}); });
  await p.evaluate(() => { location.hash = '#/exchange'; }); await p.waitForSelector('#exF [name=q]'); const t0 = Date.now();
  await p.focus('#exF [name=q]'); await p.keyboard.type('1'); await p.keyboard.press('Enter');
  await p.waitForSelector('#exList [data-xs]', { timeout: 8000 }).catch(() => {}); out.early = Date.now() - t0 < 1900; out.same = await p.evaluate(() => [!!window.same, location.search]);
  if (out.same[0]) { await p.waitForSelector('#exSale [data-xr]', { timeout: 8000 }); await p.selectOption('#exPm', 'card'); out.devices = await p.evaluate(() => document.querySelectorAll('#exCh option').length); }
  // ---- the item's card: with the reasons late nothing of it is on the glass before all of it listens
  await p.route('**/api/stock/reasons', async (r) => { await new Promise((ok) => setTimeout(ok, 1200)); await r.continue().catch(() => {}); });
  await p.evaluate((i) => { location.hash = '#/items/' + i; }, item); await p.waitForSelector('[data-qprice]');
  await p.focus('[data-qprice] [name=qp]'); await p.fill('[data-qprice] [name=qp]', ''); await p.keyboard.press('Enter'); await p.waitForTimeout(150);
  out.card = await p.evaluate(() => [!!window.same, location.search, document.querySelector('[data-qp-msg]')?.textContent, document.querySelector('#adjForm [name=why]')?.options.length > 1]).catch(() => [false]);
  // ---- any other form that nobody listens to yet; and a box still closes by its own button
  if (out.same[0] && out.card[0]) { await p.evaluate(() => { document.querySelector('#app').insertAdjacentHTML('beforeend', '<form id="deaf"><input name="z"></form><dialog id="box"><form method="dialog"><button id="shut">x</button></form></dialog>'); document.querySelector('#box').showModal(); });
  await p.click('#shut'); out.box = await p.evaluate(() => document.querySelector('#box').open);
  await p.focus('#deaf input'); await p.keyboard.type('kept'); await p.keyboard.press('Enter'); await p.waitForTimeout(500);
  out.deaf = await p.evaluate(() => [!!window.same, location.search, document.querySelector('#deaf input')?.value]); }
  // ---- the reasons never come: the card is there all the same, without the form that needs them, and he is told
  await p.unroute('**/api/stock/reasons'); await p.route('**/api/stock/reasons', (r) => r.fulfill({ status: 500, json: { error: { code: 'x', message: 'no reasons' } } }));
  await p.goto(base + '/#/items/' + item); await p.reload(); await p.waitForSelector('[data-qprice]', { timeout: 8000 }).catch(() => {}); out.without = await p.evaluate(() => [!!document.querySelector('[data-qprice]'), !!document.querySelector('#adjForm'), document.querySelector('#toast').innerText]);
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestEnterBeforeTheScreenListens(APICase):
    def test_the_program_is_not_opened_again(self):
        sales = Sales(self.db)
        CashDrawer(self.db).open(self.ctx, 0)
        with self.db.transaction():
            lot = inventory.get_or_create_batch(self.db, self.ctx, self.pan, "B1", (date.today() + timedelta(days=400)).isoformat())
            inventory.post_movement(self.db, self.ctx, item_id=self.pan, qty_delta=20, batch_id=lot, movement_type="purchase", unit_cost=Decimal("15"))
        sid = sales.create(self.ctx)
        total = sales.add_line(self.ctx, sid, self.pan, units=2)["total"]
        sales.complete(self.ctx, sid, payments=[{"method": "cash", "amount": total}],
                       safety_decisions={i: "ok" for i in range(len(sales.safety_check(self.ctx, sid)))})
        out = run_node(self, SCRIPT, "owner", OWNER_PW, self.pan)
        self.assertEqual(out["same"], [True, ""], "the program was opened again, and the number he typed was gone")
        self.assertTrue(out["early"], "the search waited for the list of payment devices")
        self.assertGreater(out["devices"], 0)
        self.assertEqual(out["card"][:2], [True, ""])
        self.assertTrue(out["card"][2], "Enter in the price's box was heard by nobody")
        self.assertTrue(out["card"][3])
        self.assertFalse(out["box"], "a box no longer closes by its own button")
        self.assertEqual(out["deaf"], [True, "", "kept"])
        self.assertEqual(out["without"], [True, False, "no reasons"], "one read that failed took the whole card with it")
