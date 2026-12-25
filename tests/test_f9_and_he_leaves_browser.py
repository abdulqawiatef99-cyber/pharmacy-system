"""«إتمام البيع» is pressed, and he goes to another screen before the program has answered: it is sold, or he is told that it is not (25/12/2026).

Nothing was sold and nothing said so: the money was in the drawer, the boxes had left with the customer, and the invoice stood open for the next customer's. The server's
answer is held here until he stands on the other screen: nothing counts a time. Every name here is invented."""
from datetime import timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.core.clock import local_today
from app.inventory import service as inv
from app.sales.cash import CashDrawer
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

TOLD = "لم يتم البيع — خرجت من شاشة البيع قبل إتمامه. ارجع إلى الفاتورة واضغط «إتمام البيع» مرة أخرى"

SCRIPT = r"""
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
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestF9AndHeLeaves(APICase):
    def test_it_is_sold_or_he_is_told(self):
        item = cat.create_item(self.db, self.ctx, {"name_en": "Corvanol 5mg 30 tab", "pack_size": 1, "public_price": 6000}, barcodes=["6220000000044"], force=True)
        with self.db.transaction():
            lot = inv.get_or_create_batch(self.db, self.ctx, item, "A", (local_today() + timedelta(days=400)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=60, batch_id=lot, movement_type="purchase", unit_cost=Decimal("5"))
        CashDrawer(self.db).open(self.ctx, 0)
        out = run_node(self, SCRIPT, "owner", OWNER_PW)
        self.assertEqual(out["errors"], [])
        self.assertEqual((out["check"]["there"], out["check"]["back"], out["change"]["there"], out["box"]["there"]), (TOLD, True, TOLD, TOLD))
        self.assertEqual(self.db.one("SELECT status FROM sales WHERE id=?", (out["box"]["sale"],))["status"], "draft")
        for case in ("sold", "back"):
            self.assertNotIn("لم يتم البيع", out[case]["there"], case)
        self.assertIn("البيع", out["sold"]["there"])
        self.assertEqual([(r["status"], r["total"]) for r in (self.db.one("SELECT status, total FROM sales WHERE id=?", (out[c]["sale"],)) for c in ("check", "sold", "back"))], [("completed", 6000), ("completed", 12000), ("completed", 6000)])
        self.assertEqual(self.db.one("SELECT count(*) c FROM sales WHERE status='completed'")["c"], 3)
