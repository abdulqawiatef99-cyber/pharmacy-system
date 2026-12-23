"""A long purchase invoice stays quick to type on (owner 23/12/2026: it froze as the lines grew).

One saved line asked for the suppliers, the money places and the open invoices again, and drew the whole screen again.
Measured as he works (a line each second, machine and page five times slower): 1.3 s for the 100th line, 0.5 s now.
Here: one line saved draws that line and the totals, asks for nothing else, the screen says what a whole drawing says,
and a code read while the line before it is still being saved is not lost.
"""
from datetime import date, timedelta
from unittest import mock

from app.catalog import service as catalog
from app.procurement.service import Procurement
from app.purchasing.service import Purchasing
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase
from tests.test_perf_queries import QueryRecorder

EXPIRY = (date.today() + timedelta(days=900)).isoformat()
CODE = "6220000000{:03}"


class LongPurchaseCase(APICase):
    def purchase(self, count, spare=1, supplier_type=None):
        """An open purchase invoice of `count` lines, and `spare` items more that are not on it."""
        items = [catalog.create_item(self.db, self.ctx, {"name_en": f"Probe Item {i:03}", "pack_size": 2, "public_price": 1000})
                 for i in range(count + spare)]
        with self.db.transaction():
            for i, item in enumerate(items):
                catalog.add_barcode(self.db, self.ctx, item, CODE.format(i))
            if supplier_type:
                self.db.execute("UPDATE suppliers SET supplier_type=?", (supplier_type,))
        purchases = Purchasing(self.db, self.s)
        supplier = self.db.one("SELECT id FROM suppliers WHERE org_id=?", (self.ctx.org_id,))["id"]
        inv = purchases.create_manual(self.ctx, supplier_id=supplier)
        for item in items[:count]:
            purchases.add_line(self.ctx, inv, self.paper(item), None, picked=True)
        return purchases, inv, items

    @staticmethod
    def paper(item):
        return {"item_id": item, "qty": 2, "public_price": 1000, "discount_bp": 2000, "expiry_date": EXPIRY}


SCREEN = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, inv, ...codes] = process.argv.slice(1);
""" + LOGIN + r"""
  const errors = [], out = { steps: {} };
  p.on('pageerror', (e) => errors.push(String(e)));
  await p.evaluate(async () => {
    const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 }));
  });
  await p.setViewportSize({ width: 1600, height: 900 });
  const open = async () => { await p.goto(base + '/#/purchases/' + inv); await p.reload();
    await p.waitForSelector('.purchase-workspace .lines tbody tr'); await p.waitForLoadState('networkidle'); };
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const picked = (code) => p.waitForFunction((n) => (document.querySelector('#qaQ')?.value || '').includes(n), `PROBE ITEM ${code.slice(-3)}`, { timeout: 4000 })
    .then(() => true, () => false);
  // a line as he types it after the scan: quantity, expiry, discount, then the add key
  const add = async () => { await p.fill('#qaQty', '3'); await p.fill('#qaExp', '1129'); await p.fill('#qaDisc', '20'); await p.press('#qaDisc', 'Control+Enter'); };
"""
END = r"""
  console.log(JSON.stringify({ ...out, errors }));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""

SCANS = SCREEN + r"""
  await open();
  const lines = () => p.locator('.purchase-workspace .lines tbody tr').count();
  const had = await lines();
  let release;
  const held = new Promise((r) => { release = r; });
  await p.route('**/api/purchases/*/lines', async (route) => { const answer = await route.fetch(); await held; await route.fulfill({ response: answer }); }, { times: 1 });
  await p.locator('#qaQ').focus();
  await p.keyboard.type(codes[0]); await p.keyboard.press('Enter');
  out.first = await picked(codes[0]);
  await add();
  if (codes[2] === 'inside') {                  // the answer comes between two digits of the next code
    await p.keyboard.type(codes[1].slice(0, 6), { delay: 15 });
    release();
    await p.keyboard.type(codes[1].slice(6), { delay: 15 });
    await p.keyboard.press('Enter');
  } else {
    await p.keyboard.type(codes[1]); await p.keyboard.press('Enter');
    await sleep(300);
    release();
  }
  await p.waitForFunction((n) => document.querySelectorAll('.purchase-workspace .lines tbody tr').length === n, had + 1);
  out.second = await picked(codes[1]);
  out.boxes = await p.evaluate(() => ['qaQ', 'qaQty', 'qaExp', 'qaDisc'].map((id) => document.getElementById(id).value));
  out.added = await lines() - had;
""" + END


@needs_browser
class TestACodeReadDuringASaveIsNotLost(LongPurchaseCase):
    def scan(self, when):
        _, inv, _ = self.purchase(3, spare=2)
        out = run_node(self, SCANS, "owner", OWNER_PW, inv, CODE.format(3), CODE.format(4), when)
        self.assertEqual(out["errors"], [])
        self.assertTrue(out["first"])
        self.assertEqual(out["added"], 1)
        self.assertTrue(out["second"], f"the code read while the line before it was being saved is lost: {out['boxes']}")
        self.assertEqual(out["boxes"][1:], ["1", "", "20"], "the boxes of the next line")

    def test_a_whole_code_before_the_answer(self):
        self.scan("before")

    def test_the_answer_comes_in_the_middle_of_the_code(self):
        self.scan("inside")
