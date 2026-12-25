"""An exchange he leaves takes its open invoice with it, and an answer that comes late touches nothing of what came after (24/12/2026).

The invoice that holds the new items stayed open when he left the exchange, or opened another invoice there: one more each time, which nobody had opened. When the
exchange was the first screen he had opened, it came to the sale screen by itself, and the next customer's box went on it. Every name here is invented."""
from datetime import timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.core.clock import local_today
from app.inventory import service as inv
from app.sales.cash import CashDrawer
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

SOLD, NEW, NEXT = "6220000000013", "6220000000037", "6220000000044"

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, SOLD, NEW, NEXT] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.setViewportSize({ width: 1366, height: 768 });
  await p.evaluate(async () => { const { organization, user } = await (await fetch('/api/me')).json(); localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); });
  const out = { errors: [] }, wait = (ms) => new Promise((ok) => setTimeout(ok, ms)); p.on('pageerror', (e) => out.errors.push(e.message)); p.on('dialog', (d) => d.accept());
  const scan = async (code) => { await p.keyboard.type(code, { delay: 6 }); await p.keyboard.press('Enter'); };
  const call = (path, method = 'GET') => p.evaluate(async ([path, method]) => (await fetch(path, { method, headers: { 'X-Requested-With': 'pharm', 'Content-Type': 'application/json' }, body: method === 'POST' ? '{}' : undefined })).json(), [path, method]);
  // what the server has open: the items of each invoice
  const open = async () => { const all = []; for (const d of (await call('/api/sales/drafts')).drafts) all.push((await call('/api/sales/' + d.id)).lines.map((l) => l.item.name.split(' ')[0].toUpperCase())); return all; };
  const closed = (n) => p.waitForFunction(async (n) => (await (await fetch('/api/sales/drafts', { headers: { 'X-Requested-With': 'pharm' } })).json()).drafts.length <= n, n, { timeout: 5000 }).catch(() => {});
  const tabs = () => p.$$eval('.tab[data-tab]', (x) => x.map((t) => (t.innerText.match(/(\d+) صنف/) || [0, 0])[1] * 1)), bill = () => p.$$eval('#posCart [data-rm]', (x) => x.length);
  const quiet = () => p.evaluate(() => { document.querySelector('#toast').hidden = true; }), said = () => p.evaluate(() => { const t = document.querySelector('#toast'); return t && !t.hidden ? t.innerText.trim() : ''; });
  // the program just started: nothing is open, on the server or in this window
  const start = async (hash) => { await p.goto(base + '/#/home'); await wait(200); for (const d of (await call('/api/sales/drafts')).drafts) await call(`/api/sales/${d.id}/discard`, 'POST'); await p.evaluate(() => { sessionStorage.clear(); for (const k of Object.keys(localStorage)) if (k.startsWith('posLast')) localStorage.removeItem(k); }); await p.goto('about:blank'); await p.goto(base + '/' + hash); };
  // the answer of this one waits in the page until GO(): a write by the end of its address, or 'search', 'figures', 'off' (a line taken off)
  const hold = (what) => p.evaluate((what) => { window.GO = null; if (window.HELD == null) { const ask = window.fetch; window.fetch = async (...a) => { const r = await ask(...a), url = String(a[0]), way = a[1]?.method || 'GET', figures = /"preview":true/.test(a[1]?.body);
    const it = way === 'DELETE' ? HELD === 'off' : figures ? HELD === 'figures' : way === 'POST' ? HELD && url.endsWith(HELD) : HELD === 'search' && /\/api\/items\?/.test(url);
    if (it) { window.HELD = ''; await new Promise((ok) => { window.GO = ok; }); } return r; }; } window.HELD = what; }, what);
  const held = () => p.waitForFunction(() => !!window.GO, null, { timeout: 4000 }).catch(() => {}), go = async () => { await p.evaluate(() => window.GO?.()); await wait(300); };
  const find = async (no) => { await p.waitForSelector('#exF'); await p.fill('#exF [name=q]', String(no)); await p.focus('#exF [name=q]'); await p.keyboard.press('Enter'); await p.waitForFunction((no) => document.querySelector('#exSale h2')?.innerText.includes('فاتورة ' + no), no, { timeout: 6000 }); await wait(150); out.said = await said(); await quiet(); };
  const box = async (there = true) => { await p.focus('#exAdd [name=q]'); await scan(NEW); if (there) { await p.waitForSelector('#exNew [data-xdel]', { timeout: 5000 }).catch(() => {}); await wait(150); } };
  const sale = async () => { await p.evaluate(() => { location.hash = '#/pos'; }); await p.waitForSelector('#posQ'); await wait(400); };
  // the sale screen, and the next customer's box on it
  const next = async () => { if (!await p.$('#posQ')) return { taken_to: await p.evaluate(() => location.hash.split('/')[1]) }; const got = { tabs: await tabs(), bill: await bill(), said: await said() }; await p.focus('#posQ'); await scan(NEXT); await p.waitForFunction((n) => document.querySelectorAll('#posCart [data-rm]').length > n, got.bill, { timeout: 5000 }).catch(() => {}); await wait(200); got.open = await open(); return got; };

  await p.goto(base + '/#/pos'); await p.waitForSelector('#posQ');
  for (let i = 0; i < 4; i += 1) { await p.focus('#posQ'); await scan(SOLD); await p.waitForSelector('#posCart [data-rm]'); const was = await p.evaluate(() => document.querySelector('.tab.on')?.dataset.tab); await p.keyboard.press('F9'); await p.waitForFunction((w) => { const t = document.querySelector('.tab.on'); return t && t.dataset.tab !== w; }, was); await wait(150); }

  // he leaves it: from the sale and back to it; as the first screen he opened; loaded again in the middle, on the exchange and on another screen
  await start('#/pos'); await p.waitForSelector('#posQ'); await wait(300); await p.keyboard.press('F7'); await find(1); await box(); out.held = await open(); await sale(); out.back = await next();
  await start('#/exchange'); await find(1); await box(); await sale(); out.first = await next();
  await start('#/exchange'); await find(1); await box(); await p.reload(); await p.waitForSelector('#exF'); await sale(); out.again = await next();
  await start('#/exchange'); await find(1); await box(); await p.evaluate(() => { history.replaceState(null, '', '#/home'); location.reload(); }); await p.waitForFunction(() => !document.querySelector('#exF')); await wait(500); await sale(); out.elsewhere = await next();
  await start('#/exchange'); await find(1); await box(); await p.reload(); await find(1); await box(); await closed(1); out.anew = await open();
  // another invoice is opened on the exchange: its own new item stays, the last one's goes; and a box whose answer comes after that is not on it
  await start('#/exchange'); await find(1); await box(); await find(2); const told = [out.said]; await box(); await closed(1); out.second = await open(); await find(3); told.push(out.said); await closed(0); out.third = await open(); await find(1); told.push(out.said); out.said = told;
  await hold('/lines'); await box(false); await held(); const all = out.said; await find(2); all.push(out.said); await go(); await closed(0); out.late = [await p.$$eval('#exNew tbody tr', (x) => x.length), await said(), await open()];
  await hold('/api/sales'); await box(false); await quiet(); await held(); await find(1); all.push(out.said); await go(); await closed(0); out.opening = [await p.$$eval('#exNew tbody tr', (x) => x.length), await said(), await open()];
  await box(); out.usable = await open(); const words = all;
  // the same when the answer that is late is the search of his box, with another box behind it; the ✕ of a line; and the figures «سجّل» asks for
  const row = () => p.$$eval('#exNew tbody tr', (x) => x.length); out.others = [];
  await hold('search'); await box(false); await held(); await box(false); await find(2); await box(); await go(); out.others.push([await row(), await open(), await p.innerText('#exNew [data-xqty]')]); await find(1); await closed(0);
  await box(); await hold('off'); await p.click('#exNew [data-xdel]'); await held(); await find(3); await go(); await closed(0); out.others.push([await row(), await open()]); await box(); out.others.push([await row(), await open()]);
  await p.fill('#exSale [data-xr]', '1'); await wait(250); await p.fill('#exWhy', 'غيّر الصنف'); await hold('figures'); await p.click('#exGo'); await held(); await find(2); await quiet(); await go(); await closed(0); out.others.push([await row(), await open(), await said()]);
  // he is on the sale screen when the answer of his box comes: no word of the program's own on it
  await start('#/pos'); await p.waitForSelector('#posQ'); await wait(300); await p.keyboard.press('F7'); await find(1); await hold('/lines'); await box(false); await held(); await sale(); await go(); out.sale = await next();

  // «سجّل», and he goes on to the next customer while it is being recorded: it is recorded, he is told, and stays where he is
  const fill = async (why) => { await p.fill('#exSale [data-xr]', '1'); await p.fill('#exWhy', why); await wait(250); };
  await start('#/pos'); await p.waitForSelector('#posQ'); await wait(300); await p.keyboard.press('F7'); await find(1); await box(); await fill('غيّر الصنف'); await hold('/exchange'); await p.click('#exGo'); await held(); await sale(); out.during = await tabs(); await go();
  out.recorded = { where: await p.evaluate(() => location.hash), ...await next() };
  // refused, with him there, and he leaves it so. Refused, and he corrects it and records it, by two quick presses. Then refused after he has left: he is told what was not recorded, and nothing of it stays open
  await start('#/exchange'); await find(2); await box(); await fill(''); await p.click('#exGo'); await wait(400); out.refused = [await said(), await open()]; await sale(); out.gone = await open();
  await start('#/exchange'); await find(2); await box(); await fill(''); await p.click('#exGo'); await wait(400); await fill('غيّر الصنف');
  await p.evaluate(() => { const b = document.querySelector('#exGo'); b.click(); b.click(); }); await p.waitForFunction(() => /^#\/sales\//.test(location.hash), null, { timeout: 5000 }).catch(() => {}); await wait(700); out.twice = [await said(), await open()];
  await start('#/exchange'); await find(3); await box(); await fill(''); await hold('/exchange'); await p.click('#exGo'); await held(); await sale(); await go(); await closed(1); out.not = { ...await next() };
  // he presses it with a box still on its way, and leaves before it could be sent
  await start('#/exchange'); await find(3); await box(); await fill('غيّر الصنف'); await hold('/lines'); await box(false); await held(); await p.click('#exGo'); await sale(); await go(); await closed(1); out.before = { ...await next() };
  out.said = words; console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class AnExchangeHeLeft(APICase):
    def test_its_open_invoice_goes_with_it(self):
        for name, code in (("Zentrovex 20mg 20 tab", SOLD), ("Alphazeta 10mg 20 tab", NEW), ("Corvanol 5mg 30 tab", NEXT)):
            item = cat.create_item(self.db, self.ctx, {"name_en": name, "pack_size": 1, "public_price": 5000}, barcodes=[code], force=True)
            with self.db.transaction():
                lot = inv.get_or_create_batch(self.db, self.ctx, item, "A", (local_today() + timedelta(days=400)).isoformat())
                inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=100, batch_id=lot, movement_type="purchase", unit_cost=Decimal("5"))
        CashDrawer(self.db).open(self.ctx, 0)
        out = run_node(self, SCRIPT, "owner", OWNER_PW, SOLD, NEW, NEXT)
        self.assertEqual(out["held"], [[], ["ALPHAZETA"]])                                   # while he is on it, it is open
        left = "لم يُسجَّل المرتجع والاستبدال: تركت فاتورته قبل أن يتم. لتسجيله افتحها من جديد"
        for way, said in (("back", left), ("first", left), ("again", ""), ("elsewhere", ""), ("sale", left)):
            with self.subTest(way):                                                          # one empty invoice, and the next customer's box alone on it
                self.assertEqual(out[way], {"tabs": [0], "bill": 0, "said": said, "open": [["CORVANOL"]]})
        self.assertEqual(out["anew"], [["ALPHAZETA"]])                                       # loaded again, and begun again: the new one alone
        self.assertEqual((out["second"], out["third"]), ([["ALPHAZETA"]], []))
        self.assertEqual((out["late"], out["opening"], out["usable"]), ([0, left, []], [0, left, []], [["ALPHAZETA"]]))
        self.assertEqual(out["others"], [[1, [["ALPHAZETA"]], "1 وحدة"], [0, []], [1, [["ALPHAZETA"]]], [0, [], ""]])      # one box on it, his second; the two of the exchange he left are on neither
        self.assertEqual(out["said"], [left, left, "", "", ""])                              # when something stood on the one he left, and only then
        # recorded behind him
        self.assertEqual((out["during"], out["recorded"]["where"], out["recorded"].get("bill"), out["recorded"].get("open")), ([0], "#/pos", 0, [["CORVANOL"]]))
        self.assertIn("✓ اتسجل", out["recorded"]["said"])
        # refused
        self.assertEqual(out["refused"][1], [["ALPHAZETA"]])
        self.assertNotIn("لم يُسجَّل المرتجع", out["refused"][0])
        self.assertEqual(out["gone"], [[]])                                                  # the empty one of the sale screen, and nothing else
        self.assertIn("✓ اتسجل", out["twice"][0])
        self.assertEqual(out["twice"][1], [])
        self.assertIn("لم يُسجَّل المرتجع والاستبدال: ", out["not"]["said"])
        self.assertEqual(out["before"]["said"], left)
        self.assertEqual((out["not"]["open"], out["before"]["open"]), ([["CORVANOL"]], [["CORVANOL"]]))
        # two exchanges in the books, each once; and what was left with an item on it is told to the owner, as a tab closed by hand is
        self.assertEqual(self.db.one("SELECT COUNT(*) n FROM sale_returns")["n"], 2)
        self.assertEqual(self.db.one("SELECT COUNT(*) n FROM audit_log WHERE action='sale.exchange'")["n"], 2)
        self.assertGreaterEqual(self.db.one("SELECT COUNT(*) n FROM audit_log WHERE action='sale.tab_discarded'")["n"], 8)
        self.assertEqual(out["errors"], [])
