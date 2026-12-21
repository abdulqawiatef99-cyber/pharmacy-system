"""Codex review of #470 (U4-24 kept sale screen):
- P2: once any save on the screen had finished (a quantity, a discount), the check after coming back thought a save
  was still running and never showed a newer invoice (a line added on another PC);
- P1: a discount being typed in pounds kept its amount through the check's redraw but its unit went back to %,
  so 5 ج would have been saved as 5 %."""
from datetime import date, timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.inventory import service as inv
from app.sales.cash import CashDrawer
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, QTY, run_node
from tests.test_api import APICase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, a, bId] = process.argv.slice(1);
""" + LOGIN + QTY + r"""
  const out = {};
  const H = { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' };
  await p.goto(base + '/#/pos');
  await p.waitForSelector('#posQ');
  await p.waitForTimeout(700);                                 // the first-run tour: «تخطّي»
  if (await p.locator('[data-tour-go=skip]').count()) await p.locator('[data-tour-go=skip]').click();
  const lines = (n) => p.waitForFunction((n) => document.querySelectorAll('table.cart [data-minus]').length === n, n, { timeout: 15000 });
  await p.locator('#posQ').focus();
  await p.keyboard.type(a, { delay: 2 }); await p.keyboard.press('Enter');
  await lines(1);
  const sid = await p.evaluate(() => document.querySelector('.tab.on')?.dataset.tab);
  // a save that finished: one more box with «+»
  const [pr] = await Promise.all([p.waitForResponse((r) => r.request().method() === 'PATCH'), p.locator('[data-plus]').first().click()]);
  out.plus = pr.status();
  await p.waitForTimeout(200);
  const away = async () => { await p.evaluate(() => { location.hash = '#/home'; }); await p.waitForFunction(() => !document.querySelector('#posQ')); };
  const elsewhere = (ref) => p.evaluate(async ([sid, id, H, ref]) => fetch(`/api/sales/${sid}/lines`, { method: 'POST', headers: H,
      body: JSON.stringify({ item_id: id, packs: 1, units: 0, client_ref: ref }) }), [sid, bId, H, ref]);
  await away();
  await elsewhere('elsewhere-1');
  await p.evaluate(() => { location.hash = '#/pos'; });
  await lines(2);                                              // P2: the newer invoice is shown
  out.newerShown = true;
  // P1: pounds chosen and an amount typed while the check is late and brings a newer invoice
  await away();
  await elsewhere('elsewhere-2');
  const slow = (r) => setTimeout(() => r.continue().catch(() => {}), 1500);
  for (const u of ['**/api/sales/drafts', '**/api/settings/receipt', '**/api/settings/ui', `**/api/sales/${sid}`]) await p.route(u, slow);
  await p.evaluate(() => { location.hash = '#/pos'; });
  await p.waitForSelector('[data-damt]');
  const lineId = await p.locator('[data-damt]').first().getAttribute('data-damt');
  await p.locator(`[data-damt="${lineId}"]`).click();
  await p.keyboard.type('5', { delay: 60 });
  await p.waitForFunction(() => [...document.querySelectorAll('table.cart tbody tr')]
    .reduce((t, r) => t + (parseInt(lineQty(r)) || 0), 0) >= 4, null, { timeout: 15000 });   // the check redrew the invoice
  out.amountAfter = await p.locator(`[data-damt="${lineId}"]`).inputValue();   // the pound box keeps 5
  out.unitAfter = (await p.locator(`[data-disc="${lineId}"]`).inputValue()) === out.amountAfter ? 'pct' : 'egp';
  await p.unrouteAll({ behavior: 'ignoreErrors' });
  await p.locator('table.cart thead').click();                 // leave the box: whatever is typed is saved
  await p.waitForTimeout(800);
  out.saved = await p.evaluate(async ([sid, lineId]) => (await (await fetch(`/api/sales/${sid}`,
      { headers: { 'X-Requested-With': 'pharm' } })).json()).lines.find((l) => l.id === lineId)?.discount_amount, [sid, lineId]);
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestCodexOn470(APICase):
    def test_newer_invoice_after_a_save_and_discount_unit_kept(self):
        ids = []
        for name, bc in (("Review Alpha", "6221043010410"), ("Review Beta", "6221043010427")):
            it = cat.create_item(self.db, self.ctx, {"name_en": name, "public_price": 20000})
            cat.add_barcode(self.db, self.ctx, it, bc)
            with self.db.transaction():
                bt = inv.get_or_create_batch(self.db, self.ctx, it, "B1", (date.today() + timedelta(days=400)).isoformat())
                inv.post_movement(self.db, self.ctx, item_id=it, qty_delta=20, batch_id=bt, movement_type="purchase",
                                  unit_cost=Decimal("50"))
            ids.append(it)
        CashDrawer(self.db).open(self.ctx, 0)
        out = run_node(self, SCRIPT, "owner", OWNER_PW, "6221043010410", ids[1])
        self.assertEqual(out["plus"], 200)
        self.assertTrue(out["newerShown"])
        self.assertEqual((out["unitAfter"], float(out["amountAfter"])), ("egp", 5.0))
        self.assertEqual(out["saved"], 500)                      # 5 ج, never 5 %


TENDER = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, a, bId, custId] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {};
  const H = { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' };
  await p.goto(base + '/#/pos');
  await p.waitForSelector('#posQ');
  await p.waitForTimeout(700);
  if (await p.locator('[data-tour-go=skip]').count()) await p.locator('[data-tour-go=skip]').click();
  const lines = (n) => p.waitForFunction((n) => document.querySelectorAll('table.cart [data-minus]').length === n, n, { timeout: 15000 });
  await p.locator('#posQ').focus();
  await p.keyboard.type(a, { delay: 2 }); await p.keyboard.press('Enter');
  await lines(1);
  const sid = await p.evaluate(() => document.querySelector('.tab.on')?.dataset.tab);
  if (custId) await p.evaluate(async ([sid, c, H]) => fetch(`/api/sales/${sid}`, { method: 'PATCH', headers: H,
      body: JSON.stringify({ customer_id: c }) }), [sid, custId, H]);
  if (custId) {                                                // the screen learns the customer first
    await p.evaluate(() => { location.hash = '#/home'; });
    await p.waitForFunction(() => !document.querySelector('#posQ'));
    await p.evaluate(() => { location.hash = '#/pos'; });
    await p.waitForSelector('#keepChange', { state: 'attached' });
    await p.waitForTimeout(500);
  }
  await p.evaluate(() => { location.hash = '#/home'; });
  await p.waitForFunction(() => !document.querySelector('#posQ'));
  await p.evaluate(async ([sid, id, H]) => fetch(`/api/sales/${sid}/lines`, { method: 'POST', headers: H,
      body: JSON.stringify({ item_id: id, packs: 1, units: 0, client_ref: 'elsewhere-t' }) }), [sid, bId, H]);
  const slow = (r) => setTimeout(() => r.continue().catch(() => {}), 1500);
  for (const u of ['**/api/sales/drafts', '**/api/settings/receipt', '**/api/settings/ui', `**/api/sales/${sid}`]) await p.route(u, slow);
  await p.evaluate(() => { location.hash = '#/pos'; });
  await p.waitForSelector('#payGiven:not([disabled])');
  await p.locator('#payGiven').fill(custId ? '220' : '500');
  if (custId) { await p.waitForSelector('#keepChange', { state: 'attached' }); await p.locator('#keepBox').evaluate((b) => { b.hidden = false; });
                await p.locator('#keepChange').check({ force: true }); }
  await p.evaluate(() => { document.querySelector('#keepChange')?.setAttribute('data-old', '1'); });
  await p.locator('#posQ').focus();                          // the cashier moves on before the check comes back
  await lines(2);                                              // the newer invoice is drawn
  await p.waitForTimeout(300);
  out.given = await p.locator('#payGiven').inputValue();
  out.keep = custId ? await p.locator('#keepChange').isChecked() : null;
  out.redrawn = custId ? await p.evaluate(() => !document.querySelector('#keepChange[data-old]')) : null;
  await p.unrouteAll({ behavior: 'ignoreErrors' });
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestTenderKept(APICase):
    def test_typed_tender_survives_the_check_redraw_when_not_focused(self):
        """Codex P2 on #470: the cash given is not saved on blur, so a redraw must not empty it."""
        ids = []
        for name, bc in (("Tender Alpha", "6221043010434"), ("Tender Beta", "6221043010441")):
            it = cat.create_item(self.db, self.ctx, {"name_en": name, "public_price": 20000})
            cat.add_barcode(self.db, self.ctx, it, bc)
            with self.db.transaction():
                bt = inv.get_or_create_batch(self.db, self.ctx, it, "B1", (date.today() + timedelta(days=400)).isoformat())
                inv.post_movement(self.db, self.ctx, item_id=it, qty_delta=20, batch_id=bt, movement_type="purchase",
                                  unit_cost=Decimal("50"))
            ids.append(it)
        CashDrawer(self.db).open(self.ctx, 0)
        out = run_node(self, TENDER, "owner", OWNER_PW, "6221043010434", ids[1], "")
        self.assertEqual(float(out["given"]), 500.0)

    def test_keep_change_choice_survives_with_the_tender(self):
        """Codex P2 on #470: «خليها رصيد للعميل» ticked, then a newer invoice of the same customer is drawn."""
        from app.sales.service import Sales
        ids = []
        for name, bc in (("Keep Alpha", "6221043010458"), ("Keep Beta", "6221043010465")):
            it = cat.create_item(self.db, self.ctx, {"name_en": name, "public_price": 20000})
            cat.add_barcode(self.db, self.ctx, it, bc)
            with self.db.transaction():
                bt = inv.get_or_create_batch(self.db, self.ctx, it, "B1", (date.today() + timedelta(days=400)).isoformat())
                inv.post_movement(self.db, self.ctx, item_id=it, qty_delta=20, batch_id=bt, movement_type="purchase",
                                  unit_cost=Decimal("50"))
            ids.append(it)
        cust = Sales(self.db).create_customer(self.ctx, name="Keep Customer", phone="01000000000")
        CashDrawer(self.db).open(self.ctx, 0)
        out = run_node(self, TENDER, "owner", OWNER_PW, "6221043010458", ids[1], cust)
        self.assertEqual(float(out["given"]), 220.0)
        self.assertTrue(out["redrawn"])                          # the side was drawn again
        self.assertTrue(out["keep"])
