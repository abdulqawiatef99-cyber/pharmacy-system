"""F9 ends this customer's invoice: a box scanned while his sale is on its way is for the next one (25/12/2026, on the releases before it too).

Its keys fell on a screen that was asleep, so the box was on no invoice, with no word. When the answer came in the middle of the code, what was left of it was
read by itself: the end of «70044» is «0044», another item's own code, and that medicine went on the next customer's invoice. Every name here is invented."""
from datetime import timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.core.clock import local_today
from app.inventory import service as inv
from app.sales.cash import CashDrawer
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

FIRST, NEXT, OWN = "6220000000013", "6220000000044", "70044"
WHY = "بعد «إتمام البيع»، ولم يتم البيع"

HEAD = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, FIRST, NEXT, OWN, LABEL] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.setViewportSize({ width: 1366, height: 768 });
  await p.evaluate(async () => { const { organization, user } = await (await fetch('/api/me')).json(); localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); });
  const out = { errors: [] }, wait = (ms) => new Promise((ok) => setTimeout(ok, ms)); p.on('pageerror', (e) => out.errors.push(e.message)); p.on('dialog', (d) => d.accept());
  // the sale is done, or refused, and its answer waits until it is let go
  let go = null, refuse = false;
  await p.route(/\/api\/sales\/[^/]+\/complete$/, async (r) => {
    const got = refuse ? null : await r.fetch(); await new Promise((ok) => { go = ok; });
    await (got ? r.fulfill({ response: got }) : r.fulfill({ status: 409, json: { error: { code: 'x', message: 'السعر تغيّر' } } }));
  });
  // keys as a scanner sends them: the time between two of them is the scanner's own, however long the screen was busy in the middle
  const cdp = await p.context().newCDPSession(p); let clock = 0;
  const press = async (key, gap) => {
    clock = Math.max(clock, gap ? 0 : Date.now() / 1000) + (gap || 0) / 1000;
    const e = key === 'Shift' ? { key, code: 'ShiftLeft', windowsVirtualKeyCode: 16 } : key === 'Enter' ? { key, code: key, windowsVirtualKeyCode: 13, text: '\r' } : { key, code: (/\d/.test(key) ? 'Digit' : 'Key') + key.toUpperCase(), windowsVirtualKeyCode: key.toUpperCase().charCodeAt(0), text: key };
    await cdp.send('Input.dispatchKeyEvent', { type: 'keyDown', timestamp: clock, ...e });
    await cdp.send('Input.dispatchKeyEvent', { type: 'keyUp', timestamp: clock + 0.001, ...e, text: undefined });
  };
  const send = async (keys, first = 0, gap = 6) => { for (const [i, k] of keys.entries()) await press(k, i ? gap : first); };      // first = 0: a code of its own
  const on = () => p.evaluate(() => document.querySelector('.tab.on')?.dataset.tab);
  const seen = (sel) => p.evaluate((s) => { const t = document.querySelector(s); return t && !t.hidden ? t.innerText.replace(/\s+/g, ' ').trim() : ''; }, sel);
  const asleep = (yes) => p.waitForFunction((y) => document.querySelector('#app').inert === y, yes), lines = (n) => p.waitForFunction((n) => document.querySelectorAll('#posCart [data-rm]').length === n, n, { timeout: 5000 }).catch(() => {});
  const one = async () => { await p.focus('#posQ'); await p.keyboard.type(FIRST, { delay: 4 }); await p.keyboard.press('Enter'); await lines(1); return on(); };
  const f9 = async () => { go = null; await p.keyboard.press('F9'); while (!go) await wait(20); await asleep(true); };
  const free = () => { const now = go; go = null; now(); }, answer = async () => { free(); await asleep(false); await wait(150); };
  const close = async () => { await wait(300); const was = await on(); await p.focus('#posQ'); await p.keyboard.press('Escape'); await p.keyboard.press('Control+Delete');
    await p.waitForFunction((w) => { const t = document.querySelector('.tab.on'); return t && t.dataset.tab !== w; }, was); };
  await p.goto(base + '/#/pos'); await p.waitForSelector('#posQ');
"""
TAIL = r"""
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""

SOLD = HEAD + r"""
  // the answer comes after this many of the keys: after the first of them, in the middle, before Enter, and after it. Then the shop's own label, whose letters
  // a scanner sends with Shift; and a scanner that stops for a moment inside a code
  out.cut = [];
  const shift = [...LABEL].flatMap((k) => (/\d/.test(k) ? [k] : ['Shift', k]));
  for (const [what, keys, cut, gap, step = 6] of [[NEXT, [...NEXT], 1], [NEXT, [...NEXT], 7], [NEXT, [...NEXT], 13], [NEXT, [...NEXT], 14], [OWN, [...OWN], 1], [OWN, [...OWN], 2], [OWN, [...OWN], 5], [OWN, [...OWN], 6], ['label', shift, 6], ['a pause', [...NEXT], 7, 80], ['a long pause', [...NEXT], 9, 200], ['a slow scanner', [...NEXT], 9, 40, 40], ['a stop before it is known', [...OWN], 1, 80]]) {
    const first = await one(); keys.push('Enter'); await f9(); await send(keys.slice(0, cut), 0, step); await answer(); if (cut < keys.length) await send(keys.slice(cut), gap || 6, step); await wait(450);
    out.cut.push({ what, cut, first, next: await on(), box: await p.inputValue('#posQ') }); await close();
  }
  // two boxes one after the other; the change he owes the last customer stays in sight, and goes with the box that is scanned when it is there
  const first = await one(); await p.fill('#payGiven', '80'); await p.focus('#posQ'); await f9(); await send([...NEXT, 'Enter']); await send([...OWN, 'Enter'], 200); await answer(); await wait(450);
  out.two = { first, next: await on(), panel: await seen('#saleDone') }; await p.focus('#posQ'); await p.keyboard.type(FIRST, { delay: 4 }); await p.keyboard.press('Enter'); await lines(2); await wait(150); out.two.then = await seen('#saleDone');
  // what a hand types in that time is no scan: nothing is taken for a code
  await close(); const typed = await one(); await f9(); await send(['0', '4', '4', 'Enter'], 0, 120); await answer(); await wait(300); out.typed = { first: typed, next: await on() }; await close();
  // he asked for the exchange meanwhile: the box is on no invoice, and he is told
  const gone = await one(); await f9(); await p.keyboard.press('F7'); await send([...NEXT, 'Enter']); await answer(); await wait(300); out.gone = { first: gone, at: await p.evaluate(() => location.hash), said: await seen('#toast') };
""" + TAIL

REFUSED = HEAD + r"""
  refuse = true; out.cut = []; // said in the red line that waits for his hand (#posMissed), and where that line is not there yet, among the answers
  const told = () => p.waitForSelector('#posMissed b >> text=CORVANOL, #posRes .b-err b >> text=CORVANOL', { timeout: 3000 }).catch(() => {}), where = async () => await seen('#posMissed') || seen('#posRes'), seenIt = () => p.click('#posMissed [data-seen]', { timeout: 1000 }).catch(() => {});
  for (const cut of [5, 14]) {
    const first = await one(), keys = [...NEXT, 'Enter']; await f9(); await send(keys.slice(0, cut)); await answer(); if (cut < keys.length) await send(keys.slice(cut), 6); await told();
    out.cut.push({ first, open: await on(), missed: await where(), said: await seen('#toast'), box: await p.inputValue('#posQ') }); await seenIt(); await close();
  }
  // F9 again says it once, and does not sell. The one after it does what it always did; and a code that begins with the refusal on the screen is for the invoice he sees
  const first = await one(); await f9(); await send([...NEXT, 'Enter']); await answer(); await told(); await p.focus('#posQ'); await p.keyboard.press('F9'); await wait(400); out.again = { waits: await p.locator('#posMissed').count(), sent: !!go, said: await seen('#toast') }; if (go) await answer();
  await f9(); await answer(); await send([...NEXT, 'Enter']); await lines(2); out.after = { first, open: await on() }; await seenIt(); await close();
  // F9 pressed twice, and a box behind it: the press that waited does not sell by itself. With no box behind it, it does, as before
  await one(); await f9(); await p.keyboard.press('F9'); await send([...NEXT, 'Enter']); await answer(); await wait(500); out.waited = !!go; if (go) await answer(); await seenIt(); await close();
  await one(); await f9(); await p.keyboard.press('F9'); free(); await wait(600); out.alone = !!go; if (go) await answer();
  // the same, and the refusal comes in the middle of the code: after its fifth key, and after its second, while the press that waited reads the invoice again
  const keys = [...NEXT, 'Enter']; let read = null, readOn = null; await p.route(/\/api\/sales\/[^/]+$/, async (r) => { if (r.request().method() === 'GET') await read; await r.continue(); });
  await close(); out.middle = [];
  for (const cut of [5, 2]) {
    await one(); await f9(); await p.keyboard.press('F9'); read = cut === 2 && new Promise((ok) => { readOn = ok; }); await send(keys.slice(0, cut)); free(); await wait(200); await send(keys.slice(cut), 6); await wait(100); readOn?.(); read = null; await wait(500);
    out.middle.push(!!go); if (go) await answer(); await seenIt(); await close();
  }
  // that press is selling already when the code is known for one: the sale is done, so the box is the next customer's
  const sold = await one(); await f9(); await p.keyboard.press('F9'); await send(keys.slice(0, 1)); refuse = false; free(); await wait(200); while (!go) await wait(20); await send(keys.slice(1), 6); await answer(); await wait(450);
  out.then = { first: sold, next: await on() }; refuse = true; await close(); await one();
  // the sale asks for an approval: what is typed at any pace is the PIN's
  await p.unroute(/\/api\/sales\/[^/]+\/complete$/); await p.route(/\/api\/sales\/[^/]+\/complete$/, (r) => r.fulfill({ status: 403, json: { error: { code: 'approval_required', message: 'x', details: { permission: 'sales.credit', label: 'x', challenge: 'c' } } } }));
  await p.route('**/api/approvers?**', (r) => r.fulfill({ json: { approvers: [{ id: '1', full_name: 'x', role_name: 'y' }], owner_only: false } }));
  await p.focus('#posQ'); await p.keyboard.press('F9'); await p.waitForSelector('#approveDlg[open]'); await send(['9', '7', '5', '3']); out.pin = await p.inputValue('#approveDlg [name=pin]');
""" + TAIL


@needs_browser
class TestABoxScannedAfterF9(APICase):
    def setUp(self):
        super().setUp()
        for name, codes, own in (("Zentrovex 20mg 20 tab", [FIRST], None), ("Corvanol 5mg 30 tab", [NEXT], OWN), ("Finidrex 10mg 20 tab", [], "0044"), ("Volexan 1g 10 tab", [], "044"), ("Paramolin 1g 15 tab", [], None)):
            item = cat.create_item(self.db, self.ctx, {"name_en": name, "pack_size": 1, "public_price": 5000, **({"code": own} if own else {})}, barcodes=codes, force=True)
            with self.db.transaction():
                lot = inv.get_or_create_batch(self.db, self.ctx, item, "A", (local_today() + timedelta(days=400)).isoformat())
                inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=90, batch_id=lot, movement_type="purchase", unit_cost=Decimal("5"))
            self.label = item[-12:]                      # the last of them has no code and no barcode: its label carries this
        CashDrawer(self.db).open(self.ctx, 0)

    def play(self, script):
        out = run_node(self, script, "owner", OWNER_PW, FIRST, NEXT, OWN, self.label)
        self.assertEqual(out.pop("errors"), [])
        return out

    def on(self, sale):
        rows = self.db.all("SELECT i.name_en n, l.qty_base q FROM sale_lines l JOIN items i ON i.id=l.item_id WHERE l.sale_id=? ORDER BY l.line_no", (sale,))
        return self.db.one("SELECT status FROM sales WHERE id=?", (sale,))["status"], [f"{r['n'].split()[0]} x{r['q']}" for r in rows]

    def test_it_is_on_the_next_customers_invoice(self):
        out = self.play(SOLD)
        for r in out["cut"]:
            with self.subTest(what=r["what"], cut=r["cut"]):
                self.assertEqual((self.on(r["first"]), self.on(r["next"])[1], r["box"]), (("completed", ["Zentrovex x1"]), ["Paramolin x1" if r["what"] == "label" else "Corvanol x1"], ""))
        self.assertEqual(len(out["cut"]), 13)
        two = out["two"]
        self.assertEqual((self.on(two["first"])[0], self.on(two["next"])[1]), ("completed", ["Corvanol x2", "Zentrovex x1"]))
        self.assertIn("الباقي 30.00 ج", two["panel"])
        self.assertEqual(two["then"], "")
        self.assertEqual((self.on(out["typed"]["first"])[0], self.on(out["typed"]["next"])[1]), ("completed", []))
        self.assertEqual((self.on(out["gone"]["first"]), out["gone"]["at"]), (("completed", ["Zentrovex x1"]), "#/exchange"))
        self.assertIn("لم يُضف إليها ما مسحته", out["gone"]["said"])

    def test_a_sale_that_was_not_done(self):
        out = self.play(REFUSED)
        for r in out["cut"]:
            with self.subTest(r=r):
                self.assertEqual((r["first"], self.on(r["first"])[1], r["box"]), (r["open"], ["Zentrovex x1"], ""))
                self.assertIn("CORVANOL 5MG 30 TAB — ", r["missed"])
                self.assertIn(WHY, r["missed"])
                self.assertIn("السعر تغيّر", r["said"])                               # the refusal of the sale is still what the screen says
        self.assertEqual(len(out["cut"]), 2)
        self.assertNotEqual(bool(out["again"]["waits"]), out["again"]["sent"])            # with the line that waits, the next F9 says it and does not sell
        if out["again"]["waits"]:
            self.assertIn("لم يُضف إلى الفاتورة: CORVANOL 5MG 30 TAB", out["again"]["said"])
        self.assertEqual((out["after"]["first"], self.on(out["after"]["first"])[1]), (out["after"]["open"], ["Zentrovex x1", "Corvanol x1"]))
        self.assertEqual((out["waited"], out["alone"], out["pin"]), (False, True, "9753"))
        self.assertEqual(out["middle"], [False, False])
        self.assertEqual((self.on(out["then"]["first"]), self.on(out["then"]["next"])[1]), (("completed", ["Zentrovex x1"]), ["Corvanol x1"]))
