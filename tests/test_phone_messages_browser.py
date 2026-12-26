"""What stands over a phone's bar goes away, and what must be read is read whole (the testers' day, 24/12/2026).

After every sale a yellow message about the drawer covered the menu and the bell for fifteen seconds; the red «لم يتأكد حفظ العملية» of a sale whose
answer was lost stood behind the strip that says the PC does not answer; and with an invoice open at the counter his own was out of the phone's sight.
Synthetic data only."""
from datetime import date, timedelta
from decimal import Decimal

from app.catalog import service as catalog
from app.inventory import service as inventory
from app.sales.cash import CashDrawer
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import run_node
from tests.test_api import APICase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1), b = await chromium.launch(), out = { errors: [] };
  const enter = async (o) => { const p = await (await b.newContext(o)).newPage(); p.on('pageerror', (e) => out.errors.push(e.message)); await p.goto(base + '/'); await p.waitForSelector('#loginForm');
    await p.evaluate(async ([u, w]) => { await fetch('/api/auth/login', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ username: u, password: w }) });
      const { organization, user } = await (await fetch('/api/me')).json(); localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); }, [user, pw]);
    await p.goto(base + '/#/pos'); await p.reload(); await p.waitForSelector('#posQ'); await p.waitForLoadState('networkidle').catch(() => {}); return p; };
  const scan = async (p) => { await p.click('#posQ'); await p.keyboard.type('6221043010397'); await p.keyboard.press('Enter'); await p.waitForSelector('#posCart [data-rm]'); await p.waitForTimeout(250); };
  // the same person's invoice stands open at the counter
  const pc = await enter({ viewport: { width: 1366, height: 768 } }); await scan(pc);
  const p = await enter({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });
  out.tabs = await p.evaluate(() => { const r = document.querySelector('.tabs .tab.on').getBoundingClientRect(); return [document.querySelectorAll('.tabs .tab:not(.add, .pos-book)').length, r.left >= 0 && r.right <= innerWidth]; });
  const toast = () => p.evaluate(() => { const t = document.querySelector('#toast'); return t.hidden ? '' : t.innerText; });
  const free = () => p.evaluate(() => ['#bell', '#navMore summary'].map((s) => { const el = document.querySelector(s), r = el.getBoundingClientRect(), at = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2); return el.contains(at) || at === el; }));
  const sell = async () => { await scan(p); await p.tap('#posDone'); await p.waitForSelector('#saleDone:not([hidden])'); await p.waitForFunction(() => !document.querySelector('#saleDoneRcpt').textContent.startsWith('…')); await p.waitForTimeout(150); };
  // ---- the first sale of the day says it, and a touch takes it away
  await sell(); out.first = await toast(); out.covered = await free(); await p.tap('#toast'); out.touched = [await toast(), ...await free()];
  // ---- after that the card of the sale says it, and nothing stands over the bar
  await p.tap('#saleDoneNew'); await sell(); out.second = await toast(); out.card = await p.evaluate(() => document.querySelector('#saleDoneRcpt').textContent); await p.waitForTimeout(3300); out.later = [await toast(), ...await free()];
  // ---- the finish whose answer never came: the red words stand under the strip, whole
  await p.tap('#saleDoneNew'); await scan(p); await p.route('**/api/**', (r) => r.abort('internetdisconnected')); await p.tap('#posDone');
  await p.waitForFunction(() => { const t = document.querySelector('#toast'); return !document.querySelector('#linkBar').hidden && !t.hidden && t.className === 'error'; }, null, { timeout: 15000 });
  out.lost = await p.evaluate(() => { const t = document.querySelector('#toast'), a = t.getBoundingClientRect(), s = document.querySelector('#linkBar').getBoundingClientRect(); return [t.innerText, a.top >= s.bottom, a.left >= 0 && a.right <= innerWidth && a.bottom <= innerHeight]; });
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestWhatStandsOverThePhonesBar(APICase):
    def test_it_is_said_once_and_read_whole(self):
        item = catalog.create_item(self.db, self.ctx, {"name_en": "Phone Item", "pack_size": 1, "public_price": 1000})
        catalog.add_barcode(self.db, self.ctx, item, "6221043010397")
        with self.db.transaction():
            lot = inventory.get_or_create_batch(self.db, self.ctx, item, "B1", (date.today() + timedelta(days=700)).isoformat())
            inventory.post_movement(self.db, self.ctx, item_id=item, qty_delta=50, batch_id=lot, movement_type="purchase", unit_cost=Decimal("5"))
        CashDrawer(self.db).open(self.ctx, 0)
        out = run_node(self, SCRIPT, "owner", OWNER_PW)
        self.assertEqual(out["errors"], [])
        self.assertEqual(out["tabs"], [2, True], "his own invoice is out of sight behind the counter's")
        self.assertIn("الطباعة من المتصفح لا تفتح الدرج", out["first"])
        self.assertFalse(all(out["covered"]))
        self.assertEqual(out["touched"], ["", True, True], "a touch does not take the message away")
        self.assertNotIn("الدرج", out["second"])
        self.assertIn("افتح الدرج يدويًا", out["card"])
        self.assertEqual(out["later"], ["", True, True], "something still stands over the menu and the bell")
        self.assertIn("لم يتأكد حفظ العملية", out["lost"][0])
        self.assertEqual(out["lost"][1:], [True, True], "the red words stand behind the strip")
