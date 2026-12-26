"""The exchange: two boxes scanned one after the other are both on it, each by its own code (25/12/2026).

The search box was emptied by the answer of the first one, in the middle of the second one's code. What was left of it was read by itself: the end of «70044»
is «0044», another item's own code, and that medicine went on the exchange with no word. Every name here is invented."""
from datetime import timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.core.clock import local_today
from app.inventory import service as inv
from app.sales.cash import CashDrawer
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

SOLD, ONE, TWO, OWN = "6220000000013", "6220000000037", "6220000000044", "70044"

HEAD = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, SOLD, ONE, TWO, OWN, LABEL] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.setViewportSize({ width: 1366, height: 768 });
  await p.evaluate(async () => { const { organization, user } = await (await fetch('/api/me')).json(); localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); });
  const out = { errors: [] }, wait = (ms) => new Promise((ok) => setTimeout(ok, ms)); p.on('pageerror', (e) => out.errors.push(e.message)); p.on('dialog', (d) => d.accept());
  // keys as a scanner sends them: the time between two of them is the scanner's own, however long the screen was busy in the middle
  const cdp = await p.context().newCDPSession(p); let clock = 0;
  const press = async (key, gap) => {
    clock = Math.max(clock, gap ? 0 : Date.now() / 1000) + (gap || 0) / 1000;
    const e = key === 'Enter' ? { key, code: key, windowsVirtualKeyCode: 13, text: '\r' } : { key, code: (/\d/.test(key) ? 'Digit' : 'Key') + key.toUpperCase(), windowsVirtualKeyCode: key.toUpperCase().charCodeAt(0), text: key };
    await cdp.send('Input.dispatchKeyEvent', { type: 'keyDown', timestamp: clock, ...e });
    await cdp.send('Input.dispatchKeyEvent', { type: 'keyUp', timestamp: clock + 0.001, ...e, text: undefined });
  };
  const send = async (keys, first = 0) => { for (const [i, k] of keys.entries()) await press(k, i ? 6 : first); };      // first = 0: a code of its own
  // the answer of `what` waits in the page until this many keys of the next code have come: it lands in the middle of the code, as it does on a busy machine
  const hold = (what, cut = 0) => p.evaluate(([what, cut]) => {
    if (!window.H) {
      const ask = window.fetch; window.H = { opened: 0 };
      window.fetch = async (...a) => {
        const r = await ask(...a), url = String(a[0]), kind = /\/lines$/.test(url) ? 'line' : /\/api\/items\?/.test(url) ? 'search' : /\/api\/sales$/.test(url) ? 'open' : null;
        if (/\/api\/sales$/.test(url)) H.opened += 1;
        if (kind && kind === H.what) { H.what = null; await new Promise((ok) => { H.go = ok; }); }
        return r;
      };
      addEventListener('keyup', () => { if (H.go && H.cut && H.on && (H.keys += 1) === H.cut) { const go = H.go; H.go = null; go(); } }, true);      // keyup: the scanner's own listener keeps the keydown to itself
    }
    Object.assign(H, { what, cut, keys: 0, go: null, on: false });
  }, [what, cut]);
  const held = async () => { await p.waitForFunction(() => !!H.go, null, { timeout: 8000 }); await p.evaluate(() => { H.on = true; }); }, free = () => p.evaluate(() => { const go = H.go; H.go = null; go(); });
  const rows = () => p.$$eval('#exNew tbody tr td:first-child', (x) => x.map((t) => t.innerText.trim().split(' ')[0]).sort()), many = (n) => p.waitForFunction((n) => document.querySelectorAll('#exNew [data-xdel]').length === n, n, { timeout: 4000 }).catch(() => {});
  const empty = async () => { for (let n = (await rows()).length; n > 0; n -= 1) { await p.click('#exNew [data-xdel]'); await many(n - 1); } await p.fill('#exAdd [name=q]', ''); await p.focus('#exAdd [name=q]'); await wait(120); };
  const box = () => p.inputValue('#exAdd [name=q]'), said = () => p.evaluate(() => { const t = document.querySelector('#toast'); return t && !t.hidden ? t.innerText.trim() : ''; });
  await p.goto(base + '/#/pos'); await p.waitForSelector('#posQ'); await p.focus('#posQ'); await send([...SOLD, 'Enter']); await p.waitForSelector('#posCart [data-rm]');
  const was = await p.evaluate(() => document.querySelector('.tab.on')?.dataset.tab); await p.keyboard.press('F9'); await p.waitForFunction((w) => { const t = document.querySelector('.tab.on'); return t && t.dataset.tab !== w; }, was);
  await p.goto(base + '/#/exchange'); await p.waitForSelector('#exF'); await p.fill('#exF [name=q]', '1'); await p.keyboard.press('Enter');
  await p.waitForFunction(() => document.querySelector('#exAdd') || document.querySelector('[data-xs]')); if (!await p.$('#exAdd')) await p.click('[data-xs]'); await p.waitForSelector('#exAdd'); await wait(200);
"""
TAIL = r"""
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""

SCRIPT = HEAD + r"""
  // the invoice of the exchange is being opened for the first box when the second one's whole code is in: one invoice, not two
  await p.focus('#exAdd [name=q]'); await hold('open'); await send([...ONE, 'Enter']); await held(); await send([...TWO, 'Enter'], 200); await wait(200); await free(); await many(2); await wait(150); out.first = await rows(); await empty();
  // what a hand types while a box is being added stays as it was typed
  await hold('line'); await send([...ONE, 'Enter']); await held(); await p.keyboard.type('corv', { delay: 60 }); await free(); await many(1); await wait(150); out.typed = [await rows(), await box()]; await empty();
  // the answer of the first box comes after this many keys of the second one's code
  out.cut = [];
  for (const [step, code, cut] of [['line', OWN, 1], ['line', OWN, 2], ['line', OWN, 5], ['line', OWN, 6], ['line', TWO, 1], ['line', TWO, 9], ['line', TWO, 14], ['search', OWN, 1], ['search', TWO, 9], ['search', TWO, 14], ['line', LABEL, 3], ['search', LABEL, 12]]) {
    await p.focus('#exAdd [name=q]'); await hold(step, cut); await send([...ONE, 'Enter']); await held(); await send([...code, 'Enter'], 200);
    await many(2); await wait(150); out.cut.push([step, code, cut, await rows(), await box()]); await empty();
  }
  out.opened = await p.evaluate(() => H.opened);          // one invoice, however quick he is
  // the cursor is in the reason: a scan is a scan, and no letter of it is typed there
  await p.fill('#exWhy', 'غيّر الصنف'); await p.focus('#exWhy'); await send([...TWO, 'Enter']); await many(1); await wait(150); out.why = [await rows(), await p.inputValue('#exWhy')]; await empty();
  // a code of no item: he is told, the code is in sight, and the next box is right
  await send([...'6229999999999', 'Enter']); await wait(400); out.none = [await rows(), await box(), await said()]; await send([...ONE, 'Enter'], 300); await many(1); await wait(150); out.after = [await rows(), await box()]; await empty();
  // a name he was typing, and then a box: the box alone is asked for
  await p.keyboard.type('alph', { delay: 60 }); await send([...TWO, 'Enter']); await many(1); await wait(150); out.over = [await rows(), await box()]; await empty();
  await p.keyboard.type('alph', { delay: 60 }); await send([...LABEL, 'Enter']); await many(1); await wait(150); out.overLabel = [await rows(), await box()]; await empty();
  // a pause inside a code, of the scanner or of a busy screen: the whole of it is the code, and never what came after the pause («0044» and «044» are other items' own codes)
  out.pause = [];
  for (const [code, cut] of [[TWO, 9], [TWO, 10], [OWN, 1], [OWN, 2], [LABEL, 6]]) { await send([...code].slice(0, cut)); await send([...[...code].slice(cut), 'Enter'], 60); await many(1); await wait(150); out.pause.push([await rows(), await box()]); await empty(); }
  // the box that finds the invoice reads its own scan
  await p.focus('#exF [name=q]'); await p.fill('#exF [name=q]', ''); await send([...SOLD, 'Enter']); await wait(400); out.find = [await rows(), await p.inputValue('#exF [name=q]')];
  await p.click('[data-xs]'); await p.waitForFunction(() => document.querySelector('#exWhy')?.value === ''); await wait(200); await p.fill('#exSale [data-xr]', '1'); await p.fill('#exWhy', 'غيّر الصنف'); await p.focus('#exAdd [name=q]');
  // «سجّل» right after the scan: the box he scanned is part of it
  await hold('line'); await send([...TWO, 'Enter']); await held(); await p.click('#exGo'); await wait(150); await free(); await p.waitForFunction(() => /^#\/sales\//.test(location.hash), null, { timeout: 5000 }).catch(() => {});
  out.done = await p.evaluate(() => location.hash.split('/').pop());
""" + TAIL

# The number typed beside a box is of that box alone, whatever of the box before it is still on its way
COUNTS = HEAD + r"""
  const N = '#exAdd [name=n]', Q = '#exAdd [name=q]', each = () => p.$$eval('#exNew tbody tr', (x) => x.map((r) => [r.cells[0].innerText.trim().split(' ')[0], parseInt(r.cells[1].innerText)]).sort());
  const round = async (name, n, did) => { await did(); await many(n); await wait(200); out[name] = [await each(), await p.inputValue(N), await box()]; await empty(); await p.fill(N, '1'); await p.focus(Q); };
  const first = async (keys = [...ONE, 'Enter']) => { await p.focus(Q); await hold('line'); await send(keys); await held(); };      // a box whose answer waits
  await round('typed for the second', 2, async () => { await first(); await p.fill(N, '3'); await send([...TWO, 'Enter'], 200); await wait(150); await free(); });
  await round('typed for the first', 2, async () => { await p.fill(N, '3'); await first(); await send([...TWO, 'Enter'], 200); await wait(150); await free(); });
  await round('a name', 2, async () => { await first(); await p.fill(N, '2'); await p.focus(Q); await p.keyboard.type('corvanol', { delay: 60 }); await p.keyboard.press('Enter'); await wait(150); await free(); });
  // the answer of the first one comes while he is typing «12» for the next: the cursor stays where he types
  await round('in the middle of a number', 2, async () => { await first(); await p.focus(N); await p.keyboard.press('Control+A'); await p.keyboard.type('1'); await free(); await many(1); await wait(200); await p.keyboard.type('2'); await wait(150); await send([...TWO, 'Enter']); });
  // a code of no item: the number is back in its place for the right box
  await round('of no item', 1, async () => { await p.fill(N, '3'); await p.focus(Q); await send([...'6229999999999', 'Enter']); await wait(500); out.back = await p.inputValue(N); await send([...ONE, 'Enter'], 300); });
  // and it is not put back when another box was scanned since, nor over the number he is typing for the next one
  await round('of no item, then another', 1, async () => { await p.fill(N, '3'); await p.focus(Q); await hold('search'); await send([...'6229999999999', 'Enter']); await held(); await send([...TWO, 'Enter'], 200); await wait(150); await free(); });
  await round('of no item, then a number', 1, async () => { await p.fill(N, '3'); await p.focus(Q); await hold('search'); await send([...'6229999999999', 'Enter']); await held(); await p.focus(N); await p.keyboard.press('Control+A'); await p.keyboard.type('5'); await free(); await wait(300); await send([...TWO, 'Enter']); });
  // one box twice: the answer of the first comes between the last figure of the second and its Enter, and finds the very code it was asked for
  await round('the same box twice', 1, async () => { await first(); await send([...ONE], 200); await free(); await many(1); await wait(200); await press('Enter', 6); await p.waitForFunction(() => parseInt(document.querySelector('#exNew [data-xqty]').innerText) === 2, null, { timeout: 4000 }).catch(() => {}); });
  // a box that has expired, and the next one before its answer: the next one is on the exchange, and what is said of the first stays in sight
  await round('expired', 1, async () => { await p.focus(Q); await hold('search'); await send([...LABEL, 'Enter']); await held(); await send([...ONE, 'Enter'], 200); await wait(150); await free(); await many(1); await wait(200); out.said = await p.innerText('#exRes'); await p.fill(Q, ''); });
""" + TAIL


@needs_browser
class TwoBoxesOnTheExchange(APICase):
    def shelf(self, *items, days=400):
        for name, code, own in items or (("Zentrovex 20mg 20 tab", SOLD, None), ("Alphazeta 10mg 20 tab", ONE, None), ("Corvanol 5mg 30 tab", TWO, OWN)):
            item = cat.create_item(self.db, self.ctx, {"name_en": name, "pack_size": 1, "public_price": 5000, **({"code": own} if own else {})}, barcodes=[code] if code else [], force=True)
            with self.db.transaction():
                lot = inv.get_or_create_batch(self.db, self.ctx, item, "A", (local_today() + timedelta(days=days)).isoformat())
                inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=100, batch_id=lot, movement_type="purchase", unit_cost=Decimal("5"))
        return item

    def test_the_number_typed_beside_a_box_is_of_that_box(self):
        self.shelf()
        self.shelf(("Gammaprim 5mg 10 tab", "6220000000051", None), days=-40)                  # all of it has expired
        CashDrawer(self.db).open(self.ctx, 0)
        out = run_node(self, COUNTS, "owner", OWNER_PW, SOLD, ONE, TWO, OWN, "6220000000051")
        for name, rows in (("typed for the second", [["ALPHAZETA", 1], ["CORVANOL", 3]]), ("typed for the first", [["ALPHAZETA", 3], ["CORVANOL", 1]]), ("a name", [["ALPHAZETA", 1], ["CORVANOL", 2]]),
                           ("in the middle of a number", [["ALPHAZETA", 1], ["CORVANOL", 12]]), ("of no item", [["ALPHAZETA", 3]]),
                           ("of no item, then a number", [["CORVANOL", 5]]), ("the same box twice", [["ALPHAZETA", 2]]), ("expired", [["ALPHAZETA", 1]])):
            with self.subTest(name):
                self.assertEqual(out[name], [rows, "1", ""])
        self.assertEqual(out["of no item, then another"], [[["CORVANOL", 1]], "1", "6229999999999"])      # and the code that is on no item is still in sight
        self.assertEqual((out["back"], "GAMMAPRIM" in out["said"], "نفد" in out["said"]), ("3", True, True), out["said"])
        self.assertEqual(out["errors"], [])

    def test_each_box_is_on_the_exchange_by_its_own_code(self):
        self.shelf()
        item = self.shelf(("Wrongadol 1g 10 tab", None, "0044"), ("Wrongalin 2g 10 tab", None, "044"), ("Labelodin 5mg 10 tab", None, None))
        CashDrawer(self.db).open(self.ctx, 0)
        label = item[-12:]                           # an item with no barcode and no code: what the bars of the shop's own label hold, letters and figures
        out = run_node(self, SCRIPT, "owner", OWNER_PW, SOLD, ONE, TWO, OWN, label)
        self.assertEqual(out["first"], ["ALPHAZETA", "CORVANOL"])
        self.assertEqual(out["typed"], [["ALPHAZETA"], "corv"])
        for step, code, cut, rows, box in out["cut"]:
            with self.subTest(step, code=code, cut=cut):
                self.assertEqual((rows, box), (["ALPHAZETA", "LABELODIN" if code == label else "CORVANOL"], ""))
        self.assertEqual(out["opened"], 1)
        self.assertEqual(out["why"], [["CORVANOL"], "غيّر الصنف"])
        self.assertEqual(out["none"][:2], [[], "6229999999999"])
        self.assertIn("الصنف غير موجود", out["none"][2])
        self.assertEqual(out["after"], [["ALPHAZETA"], ""])
        self.assertEqual((out["over"], out["overLabel"]), ([["CORVANOL"], ""], [["LABELODIN"], ""]))
        self.assertEqual(out["pause"], [[["CORVANOL"], ""]] * 4 + [[["LABELODIN"], ""]])
        self.assertEqual(out["find"][1], SOLD)
        sold = self.db.all("SELECT i.name_en n, l.qty_base q, s.status FROM sales s JOIN sale_lines l ON l.sale_id=s.id JOIN items i ON i.id=l.item_id WHERE s.id=?", (out["done"],))
        self.assertEqual([(r["n"].split()[0], r["q"], r["status"]) for r in sold], [("Corvanol", 1, "completed")])
        self.assertEqual(self.db.one("SELECT COUNT(*) n FROM sale_returns")["n"], 1)
        self.assertEqual(out["errors"], [])
