"""A quantity typed on a screen that another screen has moved past is never written (review 21/12, sale screen).

Two screens on the same held invoice. Screen A types 5 boxes and leaves the field; screen B sets 3. Pressing F9 on A
used to blur the field, save 5 boxes (10 units) with no version on the write, and complete the sale at 10: the other
screen's 3 was gone, silently, and the sale went through at a quantity nobody had agreed. Measured here in Chrome
before the fix: the server held qty_base 10 and the invoice was completed.

After the fix the invoice is read before that blur-save: when it has moved on, the typed text is not saved, the screen
shows the invoice as it is now, and the cashier presses again and completes at 3.

Synthetic data only. Nothing is written outside the repository.
"""
import json
from datetime import date, timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.inventory import service as inv
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import run_node
from tests.test_api import APICase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, code] = process.argv.slice(1);
  const b = await chromium.launch();
  const ctx = await b.newContext();
  const p = await ctx.newPage();
  const calls = [];
  p.on('requestfinished', async (req) => {
    const u = req.url();
    if (!u.includes('/api/sales/') || req.method() === 'GET') return;
    const r = await req.response();
    calls.push({ method: req.method(), path: u.replace(base, '').split('/').slice(0, 5).join('/'), status: r ? r.status() : null });
  });
  await p.goto(base + '/');
  await p.evaluate(async ([u, w]) => fetch('/api/auth/login', { method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' },
    body: JSON.stringify({ username: u, password: w }) }), [user, pw]);
  await p.goto(base + '/#/pos');
  await p.waitForSelector('#posQ');
  await p.keyboard.press('Escape');                          // the first-run tour, out of the way
  await p.locator('#posQ').focus();
  await p.keyboard.type(code, { delay: 5 }); await p.keyboard.press('Enter');
  await p.waitForSelector('table.cart [data-qline]', { timeout: 10000 });
  const lineId = await p.evaluate(() => document.querySelector('[data-qline]').dataset.qline);
  const saleId = (calls.map((c) => (c.path.match(/([0-9a-f-]{36})/) || [])[1]).filter(Boolean)[0]) || null;

  // screen A: 5 boxes typed and left in the field, not saved yet
  const box = p.locator('[data-qline] input[data-qp]').first();
  await box.click();
  await box.fill('');
  await box.type('5', { delay: 10 });

  // screen B: the same invoice, 3 boxes
  const p2 = await ctx.newPage();
  await p2.goto(base + '/#/pos');
  await p2.waitForSelector('#posQ');
  const other = await p2.evaluate(async ([sid, lid]) => {
    const r = await fetch(`/api/sales/${sid}/lines/${lid}`, { method: 'PATCH',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' },
      body: JSON.stringify({ qty_base: 3 }) });
    return r.status;
  }, [saleId, lineId]);

  // F9 on screen A, with the field still holding 5
  await box.click().catch(() => {});
  await p.keyboard.press('F9');
  await p.waitForTimeout(2500);
  const afterFirst = await p.evaluate(async (sid) => {
    const r = await fetch(`/api/sales/${sid}`, { headers: { 'X-Requested-With': 'pharm' } });
    const j = await r.json();
    return { status: j.status, version: j.version, qty: (j.lines || []).map((l) => l.qty_base),
             shown: document.querySelector('[data-qline] input[data-qp]')?.value ?? null,
             toast: (document.querySelector('#toast')?.textContent || '').trim(),
             sold: !!document.querySelector('#saleDone') };
  }, saleId);

  // the cashier presses again, on the invoice the screen now shows
  await p.locator('#posQ').focus().catch(() => {});
  await p.keyboard.press('F9');
  await p.waitForTimeout(2500);
  const afterSecond = await p.evaluate(async (sid) => {
    const r = await fetch(`/api/sales/${sid}`, { headers: { 'X-Requested-With': 'pharm' } });
    const j = await r.json();
    return { status: j.status, version: j.version, qty: (j.lines || []).map((l) => l.qty_base),
             sold: !!document.querySelector('#saleDone') };
  }, saleId);

  console.log(JSON.stringify({ lineId, saleId, other, afterFirst, afterSecond, calls }));
  await b.close();
})().catch((e) => { console.log(JSON.stringify({ error: String((e && e.stack) || e) })); process.exit(0); });
"""


@needs_browser
class TestAStaleTypedLineIsNotWritten(APICase):
    def setUp(self):
        super().setUp()
        self.http_login()
        r = self.c.post("/api/cash/open", json={"opening_cash": 10000}, headers={"X-Requested-With": "pharm"})
        self.assertEqual(r.status_code, 201, r.text)
        it = cat.create_item(self.db, self.ctx, {"name_en": "Stale Line Item", "public_price": 2500, "pack_size": 2})
        cat.add_barcode(self.db, self.ctx, it, "6221043010498")
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, it, "B1", (date.today() + timedelta(days=400)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=it, qty_delta=12, batch_id=b, movement_type="purchase",
                              unit_cost=Decimal("5"))

    def test_the_other_screens_three_is_not_overwritten_by_a_typed_five(self):
        out = run_node(self, SCRIPT, "owner", OWNER_PW, "6221043010498")
        self.assertNotIn("error", out, out.get("error"))
        self.assertEqual(out["other"], 200, out)                      # the other screen's 3 is saved

        first = out["afterFirst"]
        self.assertEqual(first["status"], "draft", f"the sale completed at a quantity typed on a stale screen: {first}")
        self.assertEqual(first["qty"], [3], f"the typed 5 boxes overwrote the other screen's 3: {first}")
        self.assertFalse(first["sold"], f"the sale ended on a panel although nothing was sold: {first}")
        self.assertIn("اتغيرت من شاشة تانية", first["toast"])

        second = out["afterSecond"]                                 # pressing again completes at 3
        self.assertEqual(second["status"], "completed", second)
        self.assertEqual(second["qty"], [3], second)
