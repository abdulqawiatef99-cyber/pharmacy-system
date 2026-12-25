"""The exchange: two boxes scanned one after the other are both on it, each by its own code (25/12/2026).

The search box was emptied by the answer of the first one, in the middle of the second one's code. What was left of it was read by itself: the end of «70044»
is «0044», another item's own code, and that medicine went on the exchange with no word. Every name here is invented."""
import json
import shutil
import subprocess
import unittest
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from app.catalog import service as cat
from app.core.clock import local_today
from app.inventory import service as inv
from app.sales.cash import CashDrawer
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

SOLD, ONE, TWO, OWN = "6220000000013", "6220000000037", "6220000000044", "70044"

SCRIPT = r"""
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
  // the shop's own label, or its short code, first, and a box behind it while it is looked for: both free the search at once
  out.first_own = [];
  for (const code of [LABEL, OWN]) { await hold('search', 6); await send([...code, 'Enter']); await held(); await send([...ONE, 'Enter'], 200); await many(2); await wait(150); out.first_own.push([await rows(), await box()]); await empty(); }
  // a code of no item stands there, and the next one, a short one, is typed over it
  await send([...'6229999999999', 'Enter']); await wait(400); await send([...OWN, 'Enter']); await many(1); await wait(150); out.over_none = [await rows(), await box()]; await empty();
  // a name he was typing, and then a box: the box alone is asked for
  await p.keyboard.type('alph', { delay: 60 }); await send([...TWO, 'Enter']); await many(1); await wait(150); out.over = [await rows(), await box()]; await empty();
  // a pause inside a code, of the scanner or of a busy screen: the whole of it is the code, and never what came after the pause («0044» and «044» are other items' own codes)
  out.pause = [];
  for (const [code, cut] of [[TWO, 9], [TWO, 10], [OWN, 1], [OWN, 2], [LABEL, 6]]) { await send([...code].slice(0, cut)); await send([...[...code].slice(cut), 'Enter'], 60); await many(1); await wait(150); out.pause.push([await rows(), await box()]); await empty(); }
  // the same behind a name he was typing: too little came after the pause to be cut out of it, so nothing is added, and the answers are his to look at
  await p.keyboard.type('corv', { delay: 60 }); await send([...TWO].slice(0, 9)); await send([...TWO.slice(9), 'Enter'], 60); await wait(500); out.behind = [await rows(), await box()]; await empty();
  // the box that finds the invoice reads its own scan
  await p.focus('#exF [name=q]'); await p.fill('#exF [name=q]', ''); await send([...SOLD, 'Enter']); await wait(400); out.find = [await rows(), await p.inputValue('#exF [name=q]')];
  await p.click('[data-xs]'); await p.waitForFunction(() => document.querySelector('#exWhy')?.value === ''); await wait(200); await p.fill('#exSale [data-xr]', '1'); await p.fill('#exWhy', 'غيّر الصنف'); await p.focus('#exAdd [name=q]');
  // «سجّل» right after the scan: the box he scanned is part of it
  await hold('line'); await send([...TWO, 'Enter']); await held(); await p.click('#exGo'); await wait(150); await free(); await p.waitForFunction(() => /^#\/sales\//.test(location.hash), null, { timeout: 5000 }).catch(() => {});
  out.done = await p.evaluate(() => location.hash.split('/').pop());
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TwoBoxesOnTheExchange(APICase):
    def test_each_box_is_on_the_exchange_by_its_own_code(self):
        for name, code, own in (("Zentrovex 20mg 20 tab", SOLD, None), ("Alphazeta 10mg 20 tab", ONE, None), ("Corvanol 5mg 30 tab", TWO, OWN),
                                ("Wrongadol 1g 10 tab", None, "0044"), ("Wrongalin 2g 10 tab", None, "044"), ("Labelodin 5mg 10 tab", None, None)):
            item = cat.create_item(self.db, self.ctx, {"name_en": name, "pack_size": 1, "public_price": 5000, **({"code": own} if own else {})}, barcodes=[code] if code else [], force=True)
            with self.db.transaction():
                lot = inv.get_or_create_batch(self.db, self.ctx, item, "A", (local_today() + timedelta(days=400)).isoformat())
                inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=100, batch_id=lot, movement_type="purchase", unit_cost=Decimal("5"))
            label = item[-12:]                       # an item with no barcode and no code: what the bars of the shop's own label hold, letters and figures
        CashDrawer(self.db).open(self.ctx, 0)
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
        self.assertEqual(out["over"], [["CORVANOL"], ""])
        self.assertEqual(out["first_own"], [[["ALPHAZETA", "LABELODIN"], ""], [["ALPHAZETA", "CORVANOL"], ""]])
        self.assertEqual(out["over_none"], [["CORVANOL"], ""])
        self.assertEqual(out["behind"], [[], f"corv{TWO}"])
        self.assertEqual(out["pause"], [[["CORVANOL"], ""]] * 4 + [[["LABELODIN"], ""]])
        self.assertEqual(out["find"][1], SOLD)
        sold = self.db.all("SELECT i.name_en n, l.qty_base q, s.status FROM sales s JOIN sale_lines l ON l.sale_id=s.id JOIN items i ON i.id=l.item_id WHERE s.id=?", (out["done"],))
        self.assertEqual([(r["n"].split()[0], r["q"], r["status"]) for r in sold], [("Corvanol", 1, "completed")])
        self.assertEqual(self.db.one("SELECT COUNT(*) n FROM sale_returns")["n"], 1)
        self.assertEqual(out["errors"], [])


@unittest.skipUnless(shutil.which("node"), "node is needed")
class WhatTheScannerSent(unittest.TestCase):
    def test_the_code_is_cut_out_only_when_it_is_a_code_by_itself(self):
        """The one rule of both search boxes, cut out of app.js: what stands in the box, and the end of it that came at a scanner's pace."""
        app = (Path(__file__).resolve().parents[1] / "app" / "web" / "app.js").read_text(encoding="utf-8")
        rule = "\n".join(line for line in app.splitlines() if line.startswith(("const wholeCode = ", "const scanOf = ")))
        plain, other = "70044123", "70044125"        # eight figures and no check digit: a code of the shop's own
        cases = (("a whole code behind a name", f"corv{TWO}", TWO, TWO),
                 ("a code with no check digit behind a letter", f"c{plain}", plain, plain),
                 ("two codes with no check digit, one behind the other", plain + other, other, other),
                 ("a figure left in the box, then a whole code", f"5{TWO}", TWO, TWO),
                 ("a stop inside a whole code: only its end came at the pace", TWO, TWO[3:], TWO),
                 ("the same, late in the code", TWO, TWO[-4:], TWO),
                 ("the same, and its end is a whole code too", "6220612345670", "12345670", "6220612345670"),
                 ("the end of a short code is another item's own code", OWN, OWN[1:], OWN),
                 ("a short end behind a name", f"corv{OWN}", OWN, f"corv{OWN}"),
                 ("nothing before it", TWO, TWO, TWO))
        said = json.loads(subprocess.run([shutil.which("node"), "-e", rule + "\nconsole.log(JSON.stringify(JSON.parse(process.argv[1]).map(([all, last]) => scanOf(all, last))));",
                                          json.dumps([[box, end] for _, box, end, _ in cases])], capture_output=True, text=True, timeout=30, check=True).stdout)
        for (what, box, end, code), got in zip(cases, said, strict=True):
            with self.subTest(what, box=box, end=end):
                self.assertEqual(got, code)
