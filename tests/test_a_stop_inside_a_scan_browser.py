"""A scanner that stops for a moment inside a code (a wireless one, a busy line), with the cursor anywhere on the sale screen but in the search: the code is whole (25/12/2026).

What came after the stop was read by itself. The end of «6220000000044» is «0044», another item's own code, and that medicine went on the bill, with no word. Every name here is invented."""
from datetime import timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.core.clock import local_today
from app.inventory import service as inv
from app.sales.cash import CashDrawer
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

FIRST, BOX, OWN = "6220000000013", "6220000000044", "70044"

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, FIRST, BOX, OWN] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.setViewportSize({ width: 1366, height: 768 });
  await p.evaluate(async () => { const { organization, user } = await (await fetch('/api/me')).json(); localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); });
  const out = { errors: [], scans: [] }, wait = (ms) => new Promise((ok) => setTimeout(ok, ms)); p.on('pageerror', (e) => out.errors.push(e.message)); p.on('dialog', (d) => d.accept());
  const cdp = await p.context().newCDPSession(p);
  // each key with the time after the one before it: the times are on the keys, and a stop is waited for too
  const send = async (keys) => { let at = Date.now() / 1000; for (const [k, ms] of keys) { at += ms / 1000; if (ms > 6) await wait(ms); const e = k === 'Enter' ? { key: k, code: k, windowsVirtualKeyCode: 13, text: '\r' } : { key: k, code: 'Digit' + k, windowsVirtualKeyCode: k.charCodeAt(0), text: k };
    await cdp.send('Input.dispatchKeyEvent', { type: 'keyDown', timestamp: at, ...e }); await cdp.send('Input.dispatchKeyEvent', { type: 'keyUp', timestamp: at + 0.001, ...e, text: undefined }); } };
  // a scanner's 6 ms, and one stop (60, once 200 and once 600) before the key at `cut`
  const scan = (code, cut = -1, stop = 60) => send([...code, 'Enter'].map((k, i) => [k, i === cut ? stop : i && 6]));
  const count = () => p.$$eval('#posCart [data-rm]', (x) => x.length), more = (n) => p.waitForFunction((n) => document.querySelectorAll('#posCart [data-rm]').length > n, n, { timeout: 2500 }).catch(() => {});
  await p.goto(base + '/#/pos'); await p.waitForSelector('#posQ');
  for (const [where, code, cut, stop] of [['', BOX, 9], ['', BOX, 13], ['', OWN, 1], ['[data-disc]', BOX, 7], ['[data-disc]', BOX, 10], ['[data-disc]', OWN, 2], ['#posCust', BOX, 9], ['#posCust', OWN, 4], ['', BOX, 9, 200], ['', BOX, 9, 600]]) {
    await p.focus('#posQ'); await scan(FIRST); await more(0); await wait(120);
    if (where === '[data-disc]') { await p.click(where); await p.keyboard.type('5', { delay: 130 }); } else if (where) await p.focus(where); else await p.evaluate(() => document.activeElement?.blur());
    await scan(code, cut, stop); await more(1); await wait(200);
    out.scans.push([await p.$$eval('#posCart [data-rm]', (x) => x.map((r) => r.closest('tr').querySelector('.name-line b').innerText.trim().split(' ')[0]).sort()), await p.evaluate(() => [[...document.querySelectorAll('#posCart [data-disc]')].map((b) => b.value).filter(Boolean).join('+'), document.querySelector('#posCust')?.value])]);
    await p.keyboard.press('Control+Delete'); await p.waitForFunction(() => !document.querySelector('#posCart [data-rm]')); await wait(300);
  }
  // a keyboard's «000» key: 5000 is what the customer gave, and Enter sells
  await p.focus('#posQ'); await scan(FIRST); await more(0); await wait(200); await p.focus('#payGiven'); await send([['5', 0], ['0', 90], ['0', 1], ['0', 2], ['Enter', 60]]);
  await p.waitForSelector('#saleDone', { timeout: 5000 }).catch(() => {}); await wait(300); out.sold = await p.evaluate(() => [(document.querySelector('#saleDone')?.innerText || '').includes('4,950.00'), document.querySelectorAll('#posCart [data-rm]').length]);
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class AStopInsideAScan(APICase):
    def test_the_whole_code_is_the_box_wherever_the_cursor_is(self):
        for name, code, own in (("Zentrovex 20mg 20 tab", FIRST, None), ("Corvanol 5mg 30 tab", BOX, OWN), ("Wrongex 3g 10 tab", None, "000044"), ("Wrongadol 1g 10 tab", None, "0044"), ("Wrongalin 2g 10 tab", None, "044")):
            item = cat.create_item(self.db, self.ctx, {"name_en": name, "pack_size": 1, "public_price": 5000, **({"code": own} if own else {})}, barcodes=[code] if code else [], force=True)
            with self.db.transaction():
                lot = inv.get_or_create_batch(self.db, self.ctx, item, "A", (local_today() + timedelta(days=400)).isoformat())
                inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=100, batch_id=lot, movement_type="purchase", unit_cost=Decimal("5"))
        CashDrawer(self.db).open(self.ctx, 0)
        out = run_node(self, SCRIPT, "owner", OWNER_PW, FIRST, BOX, OWN)
        with self.subTest("a key of three zeros: 5,000 for 50, and the change is 4,950"):
            self.assertEqual(out["sold"], [True, 0])
        self.assertEqual([rows for rows, _ in out["scans"]], [["CORVANOL", "ZENTROVEX"]] * 10)
        self.assertEqual([boxes for _, boxes in out["scans"]], [["", ""]] * 3 + [["5", ""]] * 3 + [["", ""]] * 4)      # the discount he had typed is kept, and no figure of a code is in a box
        self.assertEqual(out["errors"], [])
