"""«إتمام البيع» is pressed, and he goes to another screen before the program has answered: it is sold, or he is told that it is not, and the sale screen works when he is back (25/12/2026).

Nothing was sold and nothing said so: the money was in the drawer, the boxes had left with the customer, and the invoice stood open for the next customer's. And when what was on its
way was a read of the screen he had left, the sale screen was dead when he came back: every box he scanned was on no invoice, with no word, and the button did nothing, until the page
was loaded again. The server's answer is held here until he stands on the other screen: nothing counts a time. Every name here is invented."""
from datetime import timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.core import people
from app.core.clock import local_today
from app.inventory import service as inv
from app.sales.cash import CashDrawer
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

TOLD = "لم يتم البيع — خرجت من شاشة البيع قبل إتمامه. ارجع إلى الفاتورة واضغط «إتمام البيع» مرة أخرى"

HEAD = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async () => { const { organization, user } = await (await fetch('/api/me')).json(); localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); });
  const out = { errors: [] }, wait = (ms) => new Promise((ok) => setTimeout(ok, ms)); p.on('pageerror', (e) => out.errors.push(e.message)); p.on('dialog', (d) => d.accept());
  const held = {}, hold = (name) => { const h = {}; h.came = new Promise((ok) => { h.arrived = ok; }); h.wait = new Promise((ok) => { h.go = ok; }); held[name] = h; return h; };
  const gate = (name, match, method) => p.route(match, async (r) => { const h = r.request().method() === method ? held[name] : null; if (!h) return r.fallback(); delete held[name]; const got = await r.fetch(); h.arrived(); await h.wait; await r.fulfill({ response: got }); });
  await gate('check', /\/api\/sales\/[^/]+\/check$/, 'POST'); await gate('sold', /\/api\/sales\/[^/]+\/complete$/, 'POST'); await gate('change', /\/api\/sales\/[^/]+\/lines\/[^/]+$/, 'PATCH'); await gate('items', '**/api/items?**', 'GET');
  const flying = new Set(); p.on('request', (r) => { if (r.url().includes('/api/')) flying.add(r); }); for (const done of ['requestfinished', 'requestfailed']) p.on(done, (r) => flying.delete(r));
  const quiet = async () => { for (let still = 0; still < 5;) { await wait(50); still = flying.size ? 0 : still + 1; } };
  const on = () => p.evaluate(() => document.querySelector('.tab.on')?.dataset.tab), said = () => p.evaluate(() => { const t = document.querySelector('#toast'); return t.hidden ? '' : t.innerText.replace(/\s+/g, ' ').trim(); });
  const go = async (hash) => { await p.evaluate((h) => { location.hash = h; }, hash); await p.waitForFunction((pos) => !!document.querySelector('#posQ') === pos, hash === '#/pos'); };
  const box = async () => { await p.focus('#posQ'); await p.keyboard.type('6220000000044', { delay: 4 }); await p.keyboard.press('Enter'); await p.waitForSelector('#posCart [data-rm]'); await quiet(); await p.evaluate(() => { document.querySelector('#toast').hidden = true; }); };
  const busy = () => p.waitForFunction(() => document.querySelector('#posDone')?.getAttribute('aria-busy') === 'true');
  await go('#/pos'); await quiet();
"""
TAIL = r"""
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""

SCRIPT = HEAD + r"""
  { await box(); const sale = await on(), h = hold('check'); await p.keyboard.press('F9'); await h.came; await go('#/home'); h.go(); await quiet(); out.check = { sale, there: await said() };
    // back on the invoice, and pressed again: sold, once
    await go('#/pos'); await quiet(); out.check.back = await on() === sale; await p.focus('#posQ'); await p.keyboard.press('F9'); await p.waitForSelector('#saleDone'); await quiet(); }
  { await box(); const sale = await on(), h = hold('change'); await p.click('#posCart [data-plus]'); await h.came; await p.keyboard.press('F9'); await busy(); await go('#/home'); h.go(); await quiet(); out.change = { sale, there: await said() }; await go('#/pos'); await quiet(); }
  // it was on its way to be sold: it is, and he is told that
  { const sale = await on(), h = hold('sold'); await p.focus('#posQ'); await p.keyboard.press('F9'); await h.came; await go('#/home'); h.go(); await quiet(); out.sold = { sale, there: await said() }; await go('#/pos'); await quiet(); }
  // he looked at another screen and was back before the answer: nothing to tell, it is sold
  { await box(); const sale = await on(), h = hold('check'); await p.keyboard.press('F9'); await h.came; await go('#/home'); await go('#/pos'); h.go(); await p.waitForSelector('#saleDone'); await quiet(); out.back = { sale, there: await said() }; }
  // the last box is still being looked up when he presses
  { await box(); const sale = await on(), h = hold('items'); await p.keyboard.type('6220000000044', { delay: 4 }); await p.keyboard.press('Enter'); await h.came; await p.keyboard.press('F9'); await busy(); await go('#/home'); h.go(); await quiet(); out.box = { sale, there: await said() }; }
""" + TAIL

# what is on its way is a read of the screen he leaves. Then he is back: a box with the cursor in the search, a box with the cursor nowhere, and he sells
ALIVE = HEAD + r"""
  await gate('drafts', '**/api/sales/drafts', 'GET'); await gate('open', /\/api\/sales\/[0-9a-f-]{12,}$/, 'GET'); await gate('approvers', '**/api/approvers?**', 'GET');
  let refuse = null; await p.route(/\/api\/sales\/[^/]+\/complete$/, async (r) => { if (!refuse) return r.fallback(); const error = refuse; refuse = null; await r.fulfill({ status: 409 - 6 * (error.code === 'approval_required'), json: { error } }); });
  const rows = (n) => p.waitForFunction((k) => document.querySelectorAll('#posCart [data-rm]').length === k, n, { timeout: 5000 }).then(() => true, () => false), f9 = () => p.keyboard.press('F9'), code = async (c) => { await p.keyboard.type(c, { delay: 4 }); await p.keyboard.press('Enter'); };
  // away: to another screen; or the sale screen itself, asked for once more in the search of the bar (drawn anew, with no change of its address)
  const again = async () => { await p.fill('#gsQ', 'شاشة البيع'); await p.click('#gsBox a[href="#/pos"]'); await p.waitForFunction(() => !document.querySelector('#gsQ').value); };
  const way = async (name, press, away = () => go('#/home')) => {
    await box(); const h = await press(); await away(); h.go(); await quiet(); const there = await said(), boxes = await p.locator('dialog[open]').count();
    await go('#/pos'); await quiet(); const had = await p.locator('#posCart [data-rm]').count(), was = await on(); await p.focus('#posQ'); await code('6220000000068'); const one = await rows(had + 1);
    await p.evaluate(() => document.activeElement?.blur()); await code('6220000000013'); const two = await rows(had + 2); await quiet();
    await p.focus('#posQ'); await f9(); const sells = await p.waitForFunction((w) => { const t = document.querySelector('.tab.on'); return t && t.dataset.tab !== w; }, was, { timeout: 5000 }).then(() => true, () => false); await quiet();
    out[name] = { there, boxes, had, works: [one, two, sells] };
    if (!sells) { await p.reload(); await p.waitForSelector('#posQ'); await quiet(); }
  };
  await way('sold', async () => { const h = hold('drafts'); await f9(); await h.came; return h; });
  await way('again', async () => { const h = hold('drafts'); await f9(); await h.came; return h; }, again);
  await way('quantity', async () => { await p.fill('#posCart [data-qty]', '2'); const h = hold('open'); await f9(); await h.came; return h; });
  await way('refused', async () => { refuse = { code: 'stale_version', message: 'الفاتورة اتغيرت' }; const h = hold('open'); await f9(); await h.came; return h; });
  await way('approval', async () => { refuse = { code: 'approval_required', message: 'يحتاج إلى موافقة', details: { permission: 'sales.totals', label: 'إجمالي', challenge: 'c' } }; const h = hold('approvers'); await f9(); await h.came; return h; });
""" + TAIL

# he has left, and the next screen is still being read: the invoice stands for a moment more, and the answer comes in it. What needs his eyes is not settled there
STANDS = HEAD + r"""
  await gate('open', /\/api\/sales\/[0-9a-f-]{12,}$/, 'GET'); await gate('home', '**/api/home', 'GET');
  const f9 = () => p.keyboard.press('F9'), state = (id) => p.evaluate(async (x) => { const s = await (await fetch(`/api/sales/${x}`)).json(); return [s.status, s.lines.map((l) => l.qty_base)]; }, id);
  const leave = async (h) => {
    const next = hold('home'); await p.evaluate(() => { location.hash = '#/home'; }); await next.came; h.go();
    await p.waitForFunction(() => !document.querySelector('#toast').hidden, null, { timeout: 5000 }).catch(() => {}); await wait(300); const told = await said();
    next.go(); await p.waitForFunction(() => !document.querySelector('#posQ')); await quiet(); return told;
  };
  // a quantity typed here, another one put on the same line by another screen, and he is gone before the invoice was read again
  { await box(); const sale = await on(); await p.focus('#posCart [data-qty]'); await p.keyboard.press('Control+A'); await p.keyboard.type('5');
    await p.evaluate(async (id) => { const s = await (await fetch(`/api/sales/${id}`)).json(); const r = await fetch(`/api/sales/${id}/lines/${s.lines[0].id}`, { method: 'PATCH', headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: '{"qty_base":3}' }); await r.text(); }, sale);
    const h = hold('open'); await f9(); await h.came; out.typed = { there: await leave(h), left: await state(sale) };
    await go('#/pos'); await quiet();
    if (out.typed.left[0] === 'draft') { out.typed.shown = +await p.inputValue('#posCart [data-qty]'); await p.focus('#posQ'); await f9(); await p.waitForSelector('#saleDone'); await quiet(); out.typed.sold = await state(sale); } }
  // the answer is a warning that he has to read: when he is back and presses again it stands before him
  { await p.focus('#posQ'); await p.keyboard.type('6220000000075', { delay: 4 }); await p.keyboard.press('Enter'); await p.waitForSelector('#posCart [data-rm]'); await quiet(); await p.evaluate(() => { document.querySelector('#toast').hidden = true; });
    const sale = await on(), h = hold('check'); await f9(); await h.came; out.warned = { there: await leave(h), left: await state(sale) };
    await go('#/pos'); await quiet(); await p.focus('#posQ'); await f9(); await p.waitForSelector('#posSafety [data-dec]'); await quiet(); out.warned.again = await state(sale); }
""" + TAIL


@needs_browser
class TestF9AndHeLeaves(APICase):
    def setUp(self):
        super().setUp()
        for name, code in (("Corvanol 5mg 30 tab", "6220000000044"), ("Notarex 5mg 30 tab", "6220000000068"), ("Zentrovex 20mg 20 tab", "6220000000013"), ("Vastorimel 10mg 20 tab", "6220000000075")):
            item = cat.create_item(self.db, self.ctx, {"name_en": name, "pack_size": 1, "public_price": 6000, "rx_required": code.endswith("75")}, barcodes=[code], force=True)
            with self.db.transaction():
                lot = inv.get_or_create_batch(self.db, self.ctx, item, "A", (local_today() + timedelta(days=400)).isoformat())
                inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=60, batch_id=lot, movement_type="purchase", unit_cost=Decimal("5"))
        people.add_user(self.db, self.ctx, username="boss", full_name="Boss", password="Boss-Pass-2026", role_code="manager", pin="9753")      # somebody who may approve
        CashDrawer(self.db).open(self.ctx, 0)

    def test_the_sale_screen_works_when_he_is_back(self):
        out = run_node(self, ALIVE, "owner", OWNER_PW)
        self.assertEqual(out["errors"], [])
        for way, had in (("sold", 0), ("again", 0), ("quantity", 1), ("refused", 1), ("approval", 1)):
            with self.subTest(way):
                self.assertEqual((out[way]["had"], out[way]["works"], out[way]["boxes"]), (had, [True] * 3, 0), "a box, a box with the cursor nowhere, and the sale; and no box of the program over the other screen")
        self.assertRegex(out["sold"]["there"], "^✓ (تم|اتحفظ) البيع — فاتورة")
        self.assertEqual((out["quantity"]["there"], out["refused"]["there"], out["approval"]["there"]), (TOLD, "الفاتورة اتغيرت", "العملية محتاجة موافقة وانت سبت شاشتها، افتحها تاني"))
        self.assertEqual([r["n"] for r in self.db.all("SELECT count(*) n FROM sales s JOIN sale_lines l ON l.sale_id=s.id WHERE s.status='completed' GROUP BY s.id ORDER BY s.completed_at")], [1, 2, 1, 2, 3, 3, 3])

    def test_it_is_sold_or_he_is_told(self):
        out = run_node(self, SCRIPT, "owner", OWNER_PW)
        self.assertEqual(out["errors"], [])
        self.assertEqual((out["check"]["there"], out["check"]["back"], out["change"]["there"], out["box"]["there"]), (TOLD, True, TOLD, TOLD))
        self.assertEqual(self.db.one("SELECT status FROM sales WHERE id=?", (out["box"]["sale"],))["status"], "draft")
        for case in ("sold", "back"):
            self.assertNotIn("لم يتم البيع", out[case]["there"], case)
        self.assertIn("البيع", out["sold"]["there"])
        self.assertEqual([(r["status"], r["total"]) for r in (self.db.one("SELECT status, total FROM sales WHERE id=?", (out[c]["sale"],)) for c in ("check", "sold", "back"))], [("completed", 6000), ("completed", 12000), ("completed", 6000)])
        self.assertEqual(self.db.one("SELECT count(*) c FROM sales WHERE status='completed'")["c"], 3)

    def test_nothing_is_sold_unseen_while_the_next_screen_is_read(self):
        out = run_node(self, STANDS, "owner", OWNER_PW)
        self.assertEqual(out["errors"], [])
        typed, warned = out["typed"], out["warned"]
        with self.subTest("typed"):
            self.assertEqual((typed["left"][0], typed["there"]), ("draft", TOLD), "another screen's change was never compared with what he typed")
            self.assertEqual(typed["sold"], ["completed", [typed["shown"]]], "what is sold is what stands on the invoice he came back to")
        with self.subTest("warned"):
            self.assertEqual((warned["left"][0], warned["there"], warned["again"][0]), ("draft", TOLD, "draft"), "a warning is read before the sale, and never lost with the screen he left")
