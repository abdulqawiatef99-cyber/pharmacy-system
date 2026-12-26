"""The red legal warning is closed by his own hand, whatever the scanner sends meanwhile (25/12/2026).

A box scanned right after a medicine with a legal rule: the warning opened in the middle of its code. The code's Enter closed the warning unread, or what was left of the code
(«0044») was another item's own code and that medicine went on the bill, with no word. And the warning of the next box took the place of the one that was open. Every name here is
invented, but the ingredients."""
import json
from datetime import timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.core.clock import local_today
from app.inventory import service as inv
from app.sales.cash import CashDrawer
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

LAW, LAW2, LAW3, NEXT, OWN = "6220000000013", "6220000000037", "6220000000051", "6220000000044", "70044"

HEAD = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, CODES] = process.argv.slice(1), [LAW, LAW2, LAW3, NEXT, OWN] = JSON.parse(CODES);
""" + LOGIN + r"""
  await p.setViewportSize({ width: 1366, height: 768 });
  await p.evaluate(async () => { const { organization, user } = await (await fetch('/api/me')).json(); localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); });
  const out = { errors: [], rounds: [] }, wait = (ms) => new Promise((ok) => setTimeout(ok, ms)); p.on('pageerror', (e) => out.errors.push(e.message)); p.on('dialog', (d) => d.accept());
  // keys as a scanner sends them: 6 ms between two of them, however long the screen was busy in the middle
  const cdp = await p.context().newCDPSession(p); let clock = 0;
  const press = async (key, gap, held = 1) => {      // held: how long the key is down, ms
    clock = Math.max(clock, gap ? 0 : Date.now() / 1000) + (gap || 0) / 1000;
    const e = key === 'Enter' ? { key, code: key, windowsVirtualKeyCode: 13, text: '\r' } : { key, code: 'Digit' + key, windowsVirtualKeyCode: key.charCodeAt(0), text: key };
    await cdp.send('Input.dispatchKeyEvent', { type: 'keyDown', timestamp: clock, ...e }); await cdp.send('Input.dispatchKeyEvent', { type: 'keyUp', timestamp: clock + held / 1000, ...e, text: undefined });
  };
  const scan = async (code, at = -1, then = null, stop = 0) => { for (const [i, k] of [...code, 'Enter'].entries()) { if (i === at) await then(); await press(k, i ? 6 + (i === at ? stop : 0) : 0); } };      // stop: the scanner stands still there, ms
  const hand = async (figures) => { for (const [i, k] of [...figures].entries()) await press(k, i ? 30 : 0); await wait(150); };      // typed right before the box is scanned
  const oneByOne = async (figures) => { for (const k of figures) { await press(k, 0, 70); await wait(200); } };      // as a hand types: each key is down for a moment
  // the answers that put these boxes on the bill wait in the page until they are let go, one by one
  const INIT = () => { if (window.H) return; const ask = window.fetch; window.H = { hold: 0, q: [] }; window.fetch = async (...a) => { const r = await ask(...a); if (H.hold && /\/lines$/.test(String(a[0])) && a[1]?.method === 'POST') { H.hold -= 1; await new Promise((ok) => H.q.push(ok)); } return r; }; };
  await p.addInitScript(INIT); await p.evaluate(INIT);
  const legal = '#regDlg[open]', waits = () => p.waitForFunction(() => H.q.length > 0, null, { timeout: 8000 }), held = async (...codes) => { await p.evaluate(() => { H.hold = 0; H.q = []; }); for (const [i, code] of codes.entries()) { await p.evaluate(() => { H.hold += 1; }); await scan(code); await p.waitForFunction((n) => H.q.length === n, i + 1, { timeout: 8000 }); } };      // in the order they are scanned, on any machine
  const opens = async () => { await p.evaluate(() => H.q.shift()()); await p.waitForSelector(legal, { timeout: 5000 }); await wait(60); };
  // what stands in the warning when his hand closes it, one after the other until none is open
  const read = async () => { const seen = []; while (await p.waitForSelector(legal, { timeout: 1200 }).then(() => true, () => false)) { await wait(500); seen.push((await p.$$eval('#regDlg h3 bdi', (x) => x.map((b) => b.innerText.trim().split(' ')[0].toUpperCase())))); await p.click('#regDlg button'); await wait(250); } return seen; };
"""
TAIL = r"""
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""

SALE = HEAD + r"""
  const names = () => p.$$eval('#posCart [data-rm]', (x) => x.map((b) => b.closest('tr').querySelector('.name-line b').innerText.trim().split(' ')[0]).sort());
  const round = async (did) => { await p.focus('#posQ'); await wait(200); await did(); const seen = await read(); out.rounds.push([seen, await names(), await p.inputValue('#posQ')]); await p.keyboard.press('Control+Delete'); await p.waitForFunction(() => !document.querySelector('#posCart [data-rm]')); await wait(300); };
  await p.goto(base + '/#/pos'); await p.waitForSelector('#posQ');
  // the warning opens in the middle of the next box's code: after its first figure, before the end that is another item's code, before its Enter alone
  for (const [code, at] of [[NEXT, 1], [NEXT, 9], [NEXT, 13], [OWN, 1], [OWN, 5]]) await round(async () => { await held(LAW); await wait(200); await scan(code, at, opens); });
  // the scanner stops at its first figures, and the warning opens in that stop: what comes after it («0044») is another medicine's own code. And figures he had typed before a whole code
  for (const at of [1, 2]) await round(async () => { await held(LAW); await wait(200); await scan(OWN, at, opens, 200); });
  await round(async () => { await held(LAW); await wait(200); await hand('15'); await scan(NEXT, 6, opens); });
  // figures that he had typed one by one before the shop's own label: they are no part of it, though with them it is another medicine's own code
  out.typed = []; for (const [figures, label] of [['7', '0044'], ['12', OWN]]) { await round(async () => { await held(LAW); await wait(200); await oneByOne(figures); await scan(label, 2, opens); }); out.typed.push(out.rounds.pop()); }
  // two medicines with a legal rule, one right after the other, and a box scanned behind the first warning: the second one's words stand under the first one's, and the box waits for his hand
  await round(async () => { await held(LAW, LAW2); await wait(200); await opens(); out.first = await p.locator('#regDlg h3').count(); await scan(NEXT); await wait(200); await waits(); await opens(); await wait(500); out.behind = [await names(), await p.locator('#regDlg h3').count()]; });
  // three medicines with a legal rule: the second and the third scanned while the warning of the first is open
  await round(async () => { await scan(LAW); await p.waitForSelector(legal); await wait(200); await scan(LAW2); await wait(200); await scan(LAW3); await wait(200); });
  // on a phone, the three in one box: each one's name and «فهمت» are in sight, whatever the law says of them
  await p.setViewportSize({ width: 390, height: 844 });
  await round(async () => { await held(LAW, LAW2, LAW3); await wait(200); for (let i = 0; i < 3; i += 1) { await waits(); await opens(); } out.sight = await p.evaluate(() => { const box = document.querySelector('#regDlg').getBoundingClientRect(), seen = (x) => { const r = x.getBoundingClientRect(); return r.height > 0 && r.top >= box.top && r.bottom <= Math.min(box.bottom, innerHeight); };
    return [[...document.querySelectorAll('#regDlg .reg-names bdi')].filter(seen).length, seen(document.querySelector('#regDlg button'))]; }); });
""" + TAIL

# the camera's card stands open over the invoice, for box after box: a box scanned with the scanner behind the warning waits for the warning, not for the card
CAMERA = HEAD + r"""
  const names = () => p.$$eval('#posCart [data-rm]', (x) => x.map((b) => b.closest('tr').querySelector('.name-line b').innerText.trim().split(' ')[0]).sort()), rows = (n) => p.waitForFunction((k) => document.querySelectorAll('#posCart [data-rm]').length === k, n, { timeout: 8000 });
  await p.goto(base + '/#/pos'); await p.waitForSelector('#posQ');
  await p.evaluate(() => { navigator.mediaDevices.getUserMedia = async () => document.createElement('canvas').captureStream(); HTMLMediaElement.prototype.play = async () => {};
    globalThis.PharmBarcode = { ...globalThis.PharmBarcode, watch: async (v, o) => { window.reads = (code) => o.onCode(code, 'ean_13'); return { stop() {}, stopped: false }; } }; document.querySelector('#posCam').click(); });
  await p.waitForFunction(() => !!window.reads); await p.evaluate((c) => window.reads(c), LAW); await p.waitForSelector(legal); await wait(200);
  await scan(NEXT); await wait(400); out.rounds.push(await names()); await p.click('#regDlg button'); await rows(2); out.rounds.push(await names(), await p.locator('.scan-dialog[open]').count());
""" + TAIL

# the browser tells of a closing a frame late, and the next warning may stand open by then (here every time): what waits goes on waiting for his hand
AGAIN = HEAD + r"""
  const names = () => p.$$eval('#posCart [data-rm]', (x) => x.map((b) => b.closest('tr').querySelector('.name-line b').innerText.trim().split(' ')[0]).sort());
  const LATE = () => addEventListener('close', (e) => { const box = e.target; if (!e.isTrusted || box.id !== 'regDlg' || window.told) return; window.told = true; e.stopImmediatePropagation();
    const give = () => (box.open ? box.dispatchEvent(new Event('close')) : setTimeout(give, 4)); give(); }, true);
  await p.goto(base + '/#/pos'); await p.waitForSelector('#posQ'); await p.evaluate(LATE); await p.focus('#posQ');
  await held(LAW, LAW2); await opens(); await scan(NEXT); await wait(300); out.rounds.push(await names());
  await p.click('#regDlg button'); await opens(); await wait(500); out.rounds.push(await names(), await p.innerText('#regDlg h3 bdi')); out.rounds.push(await read(), await p.waitForFunction(() => document.querySelectorAll('#posCart [data-rm]').length === 3, null, { timeout: 8000 }).then(names));
""" + TAIL

EXCHANGE = HEAD + r"""
  const Q = '#exAdd [name=q]', names = () => p.$$eval('#exNew tbody tr', (x) => x.map((r) => r.cells[0].innerText.trim().split(' ')[0]).sort());
  await p.goto(base + '/#/pos'); await p.waitForSelector('#posQ'); await p.focus('#posQ'); await scan(NEXT); await p.waitForSelector('#posCart [data-rm]');
  const was = await p.evaluate(() => document.querySelector('.tab.on')?.dataset.tab); await p.keyboard.press('F9'); await p.waitForFunction((w) => { const t = document.querySelector('.tab.on'); return t && t.dataset.tab !== w; }, was);
  await p.goto(base + '/#/exchange'); await p.waitForSelector('#exF'); await p.fill('#exF [name=q]', '1'); await p.keyboard.press('Enter');
  await p.waitForFunction(() => document.querySelector('#exAdd') || document.querySelector('[data-xs]')); if (!await p.$('#exAdd')) await p.click('[data-xs]'); await p.waitForSelector('#exAdd'); await wait(200);
  await p.focus(Q); await held(LAW); await wait(200); await hand('15'); await scan(NEXT, 9, opens); out.rounds.push([await read(), await names(), await p.inputValue(Q)]);
  // a whole box scanned while the warning is open waits for his hand too
  await p.focus(Q); await scan(LAW2); await p.waitForSelector(legal); await wait(200); await scan(LAW3); await wait(200); out.rounds.push([await read(), await names(), await p.inputValue(Q)]);
""" + TAIL

# one expiry at two prices: the square code of a box asks which, and the next box is scanned before he has looked
LOTS = HEAD + r"""
  const [square] = JSON.parse(CODES).slice(5), rows = () => p.$$eval('#posCart [data-rm]', (x) => x.map((b) => { const r = b.closest('tr'); return [r.querySelector('.name-line b').innerText.trim().split(' ')[0], r.querySelector('.c-price').innerText.trim().split(/\s/)[0]]; }).sort());
  await p.goto(base + '/#/pos'); await p.waitForSelector('#posQ'); await p.focus('#posQ'); await scan(square); await p.waitForSelector('.lotdlg[open]'); await wait(200);
  await scan(NEXT); await wait(400); out.rounds.push([await p.locator('.lotdlg[open] .lotbtn').count(), await rows()]);
  await p.locator('.lotdlg .lotbtn').nth(1).click(); await p.waitForFunction(() => document.querySelectorAll('#posCart [data-rm]').length === 2, null, { timeout: 4000 }).catch(() => {}); await wait(200); out.rounds.push(await rows());
""" + TAIL


@needs_browser
class EachLegalWarningIsRead(APICase):
    def setUp(self):
        super().setUp()
        for name, code, own, what in (("Gabatest 300mg 50 cap", LAW, None, "Gabapentin"), ("Pregatest 75mg 20 cap", LAW2, None, "Pregabalin"), ("Tramatest 50mg 20 cap", LAW3, None, "Tramadol"),
                                      ("Corvanol 5mg 30 tab", NEXT, OWN, None), ("Wrongadol 1g 10 tab", None, "0044", None)):
            item = cat.create_item(self.db, self.ctx, {"name_en": name, "pack_size": 1, "public_price": 5000, "active_ingredient": what, **({"code": own} if own else {})}, barcodes=[code] if code else [], force=True)
            with self.db.transaction():
                lot = inv.get_or_create_batch(self.db, self.ctx, item, "A", (local_today() + timedelta(days=400)).isoformat())
                inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=100, batch_id=lot, movement_type="purchase", unit_cost=Decimal("5"))
        CashDrawer(self.db).open(self.ctx, 0)

    def run_it(self, script, *more):
        out = run_node(self, script, "owner", OWNER_PW, json.dumps([LAW, LAW2, LAW3, NEXT, OWN, *more]))
        self.assertEqual(out["errors"], [])
        return out

    def test_at_the_sale(self):
        out = self.run_it(SALE)
        rounds = out["rounds"]
        for got in rounds[:-3]:
            self.assertEqual(got, [[["GABATEST"]], ["CORVANOL", "GABATEST"], ""])
        self.assertEqual(out["typed"], [[[["GABATEST"]], ["GABATEST", "WRONGADOL"], "7"], [[["GABATEST"]], ["CORVANOL", "GABATEST"], "12"]])
        self.assertEqual((out["first"], out["behind"], rounds[-3]), (1, [["GABATEST", "PREGATEST"], 2], [[["GABATEST", "PREGATEST"]], ["CORVANOL", "GABATEST", "PREGATEST"], ""]))
        for seen, names, _ in rounds[-2:]:
            self.assertEqual((sorted(sum(seen, [])), names), (["GABATEST", "PREGATEST", "TRAMATEST"],) * 2, "each of the three stood in the warning when he closed it")
        self.assertEqual((out["sight"], len(rounds[-1][0])), ([3, True], 1))

    def test_with_the_cameras_card_open(self):
        self.assertEqual(self.run_it(CAMERA)["rounds"], [["GABATEST"], ["CORVANOL", "GABATEST"], 1])

    def test_the_next_warning_opens_as_the_first_one_closes(self):
        first, second, open_now, seen, last = self.run_it(AGAIN)["rounds"]
        self.assertEqual((first, second, open_now.split()[0].upper()), (["GABATEST"], ["GABATEST", "PREGATEST"], "PREGATEST"))      # the box behind them is not on the bill while a warning is open
        self.assertEqual((seen, last), ([["PREGATEST"]], ["CORVANOL", "GABATEST", "PREGATEST"]))

    def test_on_the_exchange(self):
        first, second = self.run_it(EXCHANGE)["rounds"]
        self.assertEqual(first, [[["GABATEST"]], ["CORVANOL", "GABATEST"], ""])
        self.assertEqual(second, [[["PREGATEST"], ["TRAMATEST"]], ["CORVANOL", "GABATEST", "PREGATEST", "TRAMATEST"], ""])

    def test_behind_the_choice_of_a_lot(self):
        """The Enter of the next box chose the first price, which nobody had looked at, and that box was on no invoice."""
        item = cat.create_item(self.db, self.ctx, {"name_en": "Lotsadol 20 tab", "pack_size": 1, "public_price": 10000}, barcodes=["6221000012345"], force=True)
        day = (local_today() + timedelta(days=700)).replace(day=28)
        with self.db.transaction():
            first = inv.get_or_create_batch(self.db, self.ctx, item, "33", day.isoformat())
            cols = ", ".join(r["name"] for r in self.db.all("PRAGMA table_info(batches)") if r["name"] not in ("id", "price_variant"))
            self.db.execute(f"INSERT INTO batches (id, price_variant, {cols}) SELECT 'second', 1, {cols} FROM batches WHERE id=?", (first,))      # the same lot bought again at a new price
            for key, price in ((first, 10000), ("second", 12000)):
                self.db.execute("UPDATE batches SET public_price=? WHERE id=?", (price, key))
                inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=2, batch_id=key, movement_type="purchase", unit_cost=Decimal("5"))
        asked, sold = self.run_it(LOTS, f"010622100001234517{day:%y%m%d}1033")["rounds"]
        self.assertEqual(asked, [2, []])
        self.assertEqual(sold, [["CORVANOL", "50.00"], ["LOTSADOL", "120.00"]])
