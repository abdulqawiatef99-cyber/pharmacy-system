"""What the seller has to know of a box is said wherever its answer finds him, and asking twice for the next invoice asks once (review of the late answers, 24/12/2026).

A medicine on prescription, scanned just before Insert, went on the invoice it was scanned on, and «بوصفة طبية فقط» was never said: not on the next customer's
invoice, and not when he came back. The same when the box scanned behind it was answered first. And «فاتورة جديدة» pressed again while the first press was on
its way opened two. Every name here is invented."""
from datetime import timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.core.clock import local_today
from app.inventory import service as inv
from app.reports import hikma_claim
from app.sales.cash import CashDrawer
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

NOTE, PLAIN, PART = "6220000000068", "6220000000044", "6220000000013"
RX, SAYS = "بوصفة طبية فقط", "يُسأل العميل عن الضغط"

HEAD = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, NOTE, PLAIN, PART] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.setViewportSize({ width: 1366, height: 768 });
  await p.evaluate(async () => { const { organization, user } = await (await fetch('/api/me')).json(); localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); });
  const out = { errors: [] };
  // how late the server's answer is, in ms, or what it waits for (until): a fast or a slow machine then plays the same story. What was asked is done
  const late = { find: 0, make: 0, change: 0, lines: [] }, wait = (ms) => (ms?.then ? ms : new Promise((ok) => setTimeout(ok, ms))), until = () => { let go; return Object.assign(new Promise((ok) => { go = ok; }), { go }); };
  const ready = async (p) => {
    p.on('pageerror', (e) => out.errors.push(e.message)); p.on('dialog', (d) => d.accept());
    await p.route('**/api/items?**', async (r) => { if (late.find) await wait(late.find); await r.continue(); });
    const held = (match, method, ms) => p.route(match, async (r) => { const n = r.request().method() === method ? ms() : 0; if (!n) return r.continue(); const got = await r.fetch(); await wait(n); await r.fulfill({ response: got }); });
    await held('**/api/sales', 'POST', () => late.make); await held(/\/api\/sales\/[^/]+$/, 'PATCH', () => late.change); await held(/\/api\/sales\/[^/]+\/lines$/, 'POST', () => late.lines.shift() || 0);
    await p.goto(base + '/#/pos'); await p.waitForSelector('#posQ');
  };
  const on = () => p.evaluate(() => document.querySelector('.tab.on')?.dataset.tab), tabs = () => p.locator('[data-tab]').count();
  const said = () => p.evaluate(() => { const t = document.querySelector('#toast'); return t && !t.hidden ? [t.className, t.innerText.trim()] : null; });
  const quiet = () => p.evaluate(() => { document.querySelector('#toast').hidden = true; }), hear = async () => { await p.waitForFunction(() => !document.querySelector('#toast').hidden); return said(); };
  const line = (what) => p[`waitFor${what}`]((r) => (what === 'Request' ? r : r.request()).method() === 'POST' && r.url().endsWith('/lines'));      // the box is being added; it has been
  const scan = async (code) => { await p.keyboard.type(code, { delay: 4 }); await p.keyboard.press('Enter'); };
  const moved = (was) => p.waitForFunction((w) => { const t = document.querySelector('.tab.on'); return t && t.dataset.tab !== w; }, was);
  const next = async () => { const was = await on(); await p.keyboard.press('Insert'); await moved(was); await p.focus('#posQ'); await quiet(); return on(); };
  const bill = () => p.evaluate(() => [...document.querySelectorAll('#posCart .name-line b')].map((x) => x.textContent.trim().split(' ')[0].toUpperCase()));
  await ready(p);
"""
TAIL = r"""
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""

NOTES = HEAD + r"""
  // where he stands, as before: no name, for it is the line he has just added
  await next(); await scan(NOTE); await p.waitForSelector('#posCart [data-rm]'); out.here = await said();
  for (const [name, code] of [['left', NOTE], ['strip', PART], ['plain', PLAIN]]) {
    const first = await next(), found = late.find = until(), added = line('Response'); await scan(code); await p.keyboard.press('Insert'); await moved(first); late.find = 0; found.go(); await added;
    out[name] = { first, said: name === 'plain' ? await wait(300).then(said) : await hear(), bill: await bill() };
  }
  // two boxes, and the answer of the second comes first
  { await next(); const first = until(); late.lines = [first, 0]; await scan(NOTE); await scan(PLAIN); await p.waitForSelector('#posCart [data-rm]'); await quiet(); first.go(); out.crossed = { said: await hear(), bill: await bill() }; }
  // he went to another screen while the box was being added
  { await next(); const answer = until(), asked = line('Request'); late.lines = [answer]; await scan(NOTE); await asked; await p.evaluate(() => { location.hash = '#/home'; }); await p.waitForFunction(() => !document.querySelector('#posQ')); answer.go(); out.away = await hear(); }
""" + TAIL

TWICE = HEAD + r"""
  await p.focus('#posQ'); await scan(PLAIN); await p.waitForSelector('#posCart [data-rm]');                 // no empty invoice stands ready anywhere
  const filled = async () => { const s = await next(); await scan(PLAIN); await p.waitForSelector('#posCart [data-rm]'); return s; };
  const ask = async (name, act) => { await filled(); const n = await tabs(), was = await on(); late.make = 500; await act(); await wait(1600); late.make = 0; out[name] = [await tabs() - n, await on() !== was]; await p.focus('#posQ'); await scan(PLAIN); await p.waitForSelector('#posCart [data-rm]'); };
  await ask('Insert twice', async () => { await p.keyboard.press('Insert'); await wait(150); await p.keyboard.press('Insert'); });
  await ask('the button twice', async () => { await p.click('#tabNew'); await wait(150); await p.click('#tabNew'); });
  await ask('closed, then Insert', async () => { await p.keyboard.press('Control+Delete'); await wait(150); await p.keyboard.press('Insert'); });
  // one after the other is two, as asked
  await ask('again, once it is open', async () => { late.make = 0; const was = await on(); await p.keyboard.press('Insert'); await moved(was); await p.keyboard.press('Insert'); });
""" + TAIL

STAYS = HEAD + r"""
  const method = () => p.evaluate(() => document.querySelector('#posSide .paym .on')?.dataset.m);
  // the branch is chosen on the first invoice, and its answer comes when he is on the next: that one stays cash
  const first = await next(); await scan(PLAIN); await p.waitForSelector('#posCart [data-rm]'); await p.fill('#posCust', 'فرع'); await p.waitForSelector('#posCustRes [data-cust]');
  late.change = 500; await p.click('#posCustRes [data-cust]'); const second = await next(); await wait(900); late.change = 0; await scan(PLAIN); await p.waitForSelector('#posCart [data-rm]'); out.second = await method();
  await p.click(`[data-tab="${first}"]`); await moved(second); await wait(300); out.first = await method();
  // a phone (this page is told that it is not on the pharmacy's PC), where a press leaves the cursor in the box he was writing in: what he wrote is saved on its invoice
  p = await (await b.newContext({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true, storageState: await p.context().storageState() })).newPage();
  await p.route(/\/static\/app\.js/, async (r) => { const got = await r.fetch(), js = await got.text(); out.told = js.includes('const IS_THIS_PC = ['); await r.fulfill({ response: got, body: js.replace(/const IS_THIS_PC = .*?;/, 'const IS_THIS_PC = false;') }); });
  await ready(p);
  const now = await on(); await p.evaluate(() => { document.querySelector('#tabNew').click(); }); await moved(now); out.phone = await on(); await p.fill('#posQ', 'corvanol'); await p.waitForSelector('#posRes [data-add]'); await p.click('#posRes [data-add]'); await p.waitForSelector('#posCart [data-rm]');
  if (!await p.isVisible('#posSide [data-kind=delivery]')) await p.click('#posDetailsToggle'); await p.click('#posSide [data-kind=delivery]'); await p.waitForSelector('#posSide [data-dl=address]'); await p.fill('#posSide [data-dl=address]', 'ش تجربة');
  out.at = await p.evaluate(() => { const at = document.activeElement?.dataset.dl; document.querySelector('#tabNew').click(); return at; }); await moved(out.phone); await wait(500);
""" + TAIL


@needs_browser
class TestALateBoxSaysItsNote(APICase):
    def setUp(self):
        super().setUp()
        for name, code, pack, qty, more in (("Notarex 5mg 30 tab", NOTE, 1, 60, {"rx_required": True, "sale_note": SAYS}), ("Corvanol 5mg 30 tab", PLAIN, 1, 60, {}),
                                            ("Zentrovex 20mg 20 tab", PART, 3, 2, {"base_unit_name": "شريط"})):
            item = cat.create_item(self.db, self.ctx, {"name_en": name, "pack_size": pack, "public_price": 6000, **more}, barcodes=[code], force=True)
            with self.db.transaction():
                lot = inv.get_or_create_batch(self.db, self.ctx, item, "A", (local_today() + timedelta(days=400)).isoformat())
                inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=qty, batch_id=lot, movement_type="purchase", unit_cost=Decimal("5"))
        CashDrawer(self.db).open(self.ctx, 0)

    def play(self, script):
        out = run_node(self, script.replace("const p = await b.newPage();", "let p = await b.newPage();"), "owner", OWNER_PW, NOTE, PLAIN, PART)
        self.assertEqual(out.pop("errors"), [])
        return out

    def lines(self, sale):
        return [r["n"].split()[0].upper() for r in self.db.all("SELECT i.name_en n FROM sale_lines l JOIN items i ON i.id=l.item_id WHERE l.sale_id=? ORDER BY l.line_no", (sale,))]

    def test_what_he_has_to_know_of_it(self):
        out = self.play(NOTES)
        self.assertEqual(out["here"], ["error", f"{RX} · {SAYS}"])
        self.assertEqual((self.lines(out["left"]["first"]), out["left"]["bill"]), (["NOTAREX"], []))
        self.assertEqual(out["left"]["said"], ["error", f"«NOTAREX 5MG 30 TAB» أُضيف إلى الفاتورة السابقة · {RX} · {SAYS}"])
        self.assertEqual((self.lines(out["strip"]["first"]), out["strip"]["said"]), (["ZENTROVEX"], ["", "«ZENTROVEX 20MG 20 TAB» أُضيف إلى الفاتورة السابقة · مفيش علبة كاملة، اتنزل شريط"]))
        self.assertEqual((self.lines(out["plain"]["first"]), out["plain"]["said"]), (["CORVANOL"], None))                    # nothing to know: nothing is said
        self.assertEqual(sorted(out["crossed"]["bill"]), ["CORVANOL", "NOTAREX"])
        self.assertEqual(out["crossed"]["said"], ["error", f"«NOTAREX 5MG 30 TAB» · {RX} · {SAYS}"])
        self.assertEqual(out["away"], ["error", f"«NOTAREX 5MG 30 TAB» أُضيف إلى الفاتورة السابقة · {RX} · {SAYS}"])

    def test_the_next_invoice_is_asked_for_once(self):
        out = self.play(TWICE)
        self.assertEqual(out, {"Insert twice": [1, True], "the button twice": [1, True], "closed, then Insert": [0, True], "again, once it is open": [2, True]})
        blank = self.db.one("SELECT count(*) c FROM sales s WHERE s.status='draft' AND NOT EXISTS (SELECT 1 FROM sale_lines l WHERE l.sale_id=s.id)")["c"]
        self.assertEqual(blank, 1)                                       # the one he asked for before the last

    def test_the_payment_and_the_address_stay_with_their_invoice(self):
        self.http_login()
        made = self.c.post("/api/customers", json={"name": "فرع تجربة", "credit_limit": 10_000_000}, headers={"X-Requested-With": "pharm"})
        self.assertEqual(made.status_code, 201, made.text)
        hikma_claim.save_settings(self.db, self.ctx, "shibin", made.json()["id"])
        out = self.play(STAYS)
        self.assertEqual((out["second"], out["first"]), ("cash", "credit"))
        self.assertTrue(out["told"])
        self.assertEqual((out["at"], self.db.one("SELECT address FROM sale_deliveries WHERE sale_id=?", (out["phone"],))["address"]), ("address", "ش تجربة"))
