"""A figure that a hand left in the search is no part of the code that is scanned behind it (26/12/2026).

«7» stood in the search and the shop's own label «0044» was scanned: the two stood as «70044», another item's own code, and that medicine went on the bill with no word, four seconds after
the figure as well. A scanner's own stop inside a code still leaves the code whole. Every name and code here is invented."""
from datetime import timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.core.clock import local_today
from app.inventory import service as inv
from app.sales.cash import CashDrawer
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

HEAD = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.setViewportSize({ width: 1366, height: 768 });
  await p.evaluate(async () => { const { organization, user } = await (await fetch('/api/me')).json(); localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); });
  const out = { errors: [] }, wait = (ms) => new Promise((ok) => setTimeout(ok, ms)); p.on('pageerror', (e) => out.errors.push(e.message)); p.on('dialog', (d) => d.accept());
  // each key with its own time and its own release: a hand holds a key for a moment, a scanner does not
  const cdp = await p.context().newCDPSession(p); let clock = 0;
  const press = async (key, gap, held = 1) => {
    clock = Math.max(clock, gap ? 0 : Date.now() / 1000) + (gap || 0) / 1000; const n = key.length > 1 ? { Enter: 13, F12: 123, Backspace: 8 }[key] : key.toUpperCase().charCodeAt(0);
    const e = { key, code: key.length > 1 ? key : /\d/.test(key) ? 'Digit' + key : 'Key' + key.toUpperCase(), windowsVirtualKeyCode: n, ...(key === 'Enter' ? { text: '\r' } : key.length === 1 ? { text: key } : {}) };
    await cdp.send('Input.dispatchKeyEvent', { type: 'keyDown', timestamp: clock, ...e }); await cdp.send('Input.dispatchKeyEvent', { type: 'keyUp', timestamp: clock + held / 1000, ...e, text: undefined });
  };
  const scan = async (code, at = -1, stop = 0) => { for (const [i, k] of [...code, 'Enter'].entries()) await press(k, i ? 6 + (i === at ? stop : 0) : 0); };      // stop: the scanner stands still before that key, ms
  const type = async (text, ms = 200) => { for (const k of text) { await press(k, 0, 70); await wait(ms); } };
"""
TAIL = r"""
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""

SALE = HEAD + r"""
  await p.goto(base + '/#/pos'); await p.waitForSelector('#posQ');
  const names = () => p.$$eval('#posCart [data-rm]', (x) => x.map((b) => b.closest('tr').querySelector('.name-line b').innerText.trim().split(' ')[0].toUpperCase()));
  const round = async (name, did) => { await p.focus('#posQ'); await wait(150); await did(); await p.waitForSelector('#posCart [data-rm]', { timeout: 4000 }).catch(() => {}); await wait(250); out[name] = [await names(), await p.inputValue('#posQ')];
    if (out[name][0].length) { await p.keyboard.press('Control+Delete'); await p.waitForFunction(() => !document.querySelector('#posCart [data-rm]')); } await p.fill('#posQ', ''); await wait(200); };
  await round('one figure', async () => { await type('7'); await scan('0044'); });
  await round('long ago', async () => { await type('7', 1500); await scan('0044'); });
  await round('two', async () => { await type('12'); await scan('70044'); });
  await round('letters', async () => { await type('pa'); await scan('0044'); });
  await round('a key of the scanner first', async () => { await type('7'); await press('F12', 0); await scan('0044', 0); });
  await round('and the scanner stops', async () => { await type('7'); await scan('0044', 1, 200); });
  // the scanner's own stop, with nothing of a hand before it; and the same while its key is down
  await round('stops at one', () => scan('70044', 1, 200)); await round('stops at two', () => scan('70044', 2, 200));
  await round('stops with its key down', async () => { await press('7', 0, 203); for (const [i, k] of [...'0044', 'Enter'].entries()) await press(k, i ? 6 : 206); });
  // what a hand typed is the whole of it: his own code, slowly, or the last figures and Enter in a quick roll
  await round('all by hand', async () => { await type('70044', 120); await press('Enter', 0, 70); });
  await round('ended in a roll', async () => { await type('70', 150); await press('0', 0, 60); for (const k of ['4', '4', 'Enter']) await press(k, 25, 60); });
  await round('its Enter at once', async () => { await type('7004', 150); await press('4', 0, 60); await press('Enter', 8, 60); });
  await round('three zeros by one key', async () => { await type('7'); for (const [i, k] of ['0', '0', '0', 'Enter'].entries()) await press(k, i ? 2 : 0); });
  // the box was emptied, or typed over, since: nothing of it is left
  await round('taken off', async () => { await type('7'); await press('Backspace', 0, 60); await wait(120); await scan('70044'); });
  await round('typed over', async () => { await type('7'); await p.keyboard.press('Control+A'); await wait(60); await scan('70044'); });
  await round('after a code of nobody', async () => { await type('7'); await scan('9999'); await p.waitForFunction(() => document.querySelector('#posRes').innerText.trim(), null, { timeout: 4000 }); await wait(200); await scan('70044'); });
""" + TAIL

EXCHANGE = HEAD + r"""
  await p.goto(base + '/#/pos'); await p.waitForSelector('#posQ'); await p.focus('#posQ'); await scan('70044'); await p.waitForSelector('#posCart [data-rm]');
  const was = await p.evaluate(() => document.querySelector('.tab.on')?.dataset.tab); await p.keyboard.press('F9'); await p.waitForFunction((w) => { const t = document.querySelector('.tab.on'); return t && t.dataset.tab !== w; }, was);
  await p.goto(base + '/#/exchange'); await p.waitForSelector('#exF'); await p.fill('#exF [name=q]', '1'); await p.keyboard.press('Enter');
  await p.waitForFunction(() => document.querySelector('#exAdd') || document.querySelector('[data-xs]')); if (!await p.$('#exAdd')) await p.click('[data-xs]'); await p.waitForSelector('#exAdd'); await wait(200);
  const names = () => p.$$eval('#exNew tbody tr', (x) => x.map((r) => r.cells[0].innerText.trim().split(' ')[0].toUpperCase()));
  await p.focus('#exAdd [name=q]'); await type('7'); await scan('0044'); await p.waitForSelector('#exNew tbody tr', { timeout: 4000 }).catch(() => {}); await wait(250); out.one = [await names(), await p.inputValue('#exAdd [name=q]')];
""" + TAIL


@needs_browser
class AFigureLeftInTheSearch(APICase):
    def setUp(self):
        super().setUp()
        for name, own in (("Corvanol 5mg 30 tab", "70044"), ("Wrongadol 1g 10 tab", "0044"), ("Endanol 20 tab", "044"), ("Zeranol 20 tab", "7000")):
            item = cat.create_item(self.db, self.ctx, {"name_en": name, "pack_size": 1, "public_price": 5000, "code": own}, barcodes=[], force=True)
            with self.db.transaction():
                lot = inv.get_or_create_batch(self.db, self.ctx, item, "A", (local_today() + timedelta(days=400)).isoformat())
                inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=100, batch_id=lot, movement_type="purchase", unit_cost=Decimal("5"))
        CashDrawer(self.db).open(self.ctx, 0)

    def run_it(self, script):
        out = run_node(self, script, "owner", OWNER_PW)
        self.assertEqual(out.pop("errors"), [])
        return out

    def test_at_the_sale(self):
        out = self.run_it(SALE)
        scanned = {"one figure": "WRONGADOL", "long ago": "WRONGADOL", "letters": "WRONGADOL", "a key of the scanner first": "WRONGADOL", "and the scanner stops": "WRONGADOL",
                   "three zeros by one key": "ZERANOL"}
        for name, got in out.items():
            with self.subTest(name):
                self.assertEqual(got, [[scanned.get(name, "CORVANOL")], ""])
        self.assertEqual(len(out), 16)

    def test_on_the_exchange(self):
        self.assertEqual(self.run_it(EXCHANGE)["one"], [["WRONGADOL"], ""])
