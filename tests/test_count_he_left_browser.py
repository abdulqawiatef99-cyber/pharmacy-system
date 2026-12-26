"""A count he left takes nothing more (24/12/2026, found by answers that come late, as they do to a phone on the shop's network). The address was the
second count's and the first one's screen still stood under his hand until the answer came: a code scanned in its box drew the item's fields on the
second count's screen, and the quantity he wrote there was recorded in the first. Synthetic data only."""
from app.catalog import service as catalog
from app.inventory.counting import Counting
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, first, second, code] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = { errors: [] }; p.on('pageerror', (e) => out.errors.push(e.message)); p.on('dialog', (d) => d.accept());
  let page = 0, search = 0; const wait = (ms) => new Promise((ok) => setTimeout(ok, ms));
  await p.route('**/api/**', async (r) => { const u = r.request().url(); if (u.includes(`/counts/${second}/items?offset=0&limit=`) && !u.endsWith('limit=1')) await wait(page); if (u.includes('/api/items?')) await wait(search); await r.continue(); });
  const box = () => p.evaluate(() => { const q = document.querySelector('#cntQ'); return [!!q && !q.disabled, document.querySelectorAll('#app :is(button, input):not(:disabled)').length]; });
  const go = async (id) => { await p.evaluate((h) => { location.hash = h; }, '#/counts/' + id); };
  await p.goto(base + '/#/counts/' + first); await p.reload(); await p.waitForSelector('#cntQ'); await p.waitForLoadState('networkidle'); await p.focus('#cntQ');
  // ---- he goes to the second count, whose page is late, and scans at once; the item's answer is later still
  page = 600; search = 900; await go(second); await p.keyboard.type(code); await p.keyboard.press('Enter'); out.while = await box();
  // the second door behind that one: a box left open by mistake still takes nothing for the count he left
  out.door = await p.evaluate((code) => { const q = document.querySelector('#cntQ'); q.disabled = false; q.value = code; q.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true })); return q.value; }, code);
  await p.waitForFunction(() => document.querySelector('#cntQ') && !document.querySelector('#cntQ').disabled && document.querySelector('#cntQ').value === ''); await p.waitForTimeout(1200);
  out.fields = await p.evaluate(() => !!document.querySelector('#cntSave'));
  if (out.fields) { await p.fill('#cntQty', '4'); await p.keyboard.press('Enter'); await p.waitForTimeout(500); }     // what he would do
  // ---- and on the count that is in front of him he counts as always
  page = 0; search = 0; await p.fill('#cntQ', code); await p.keyboard.press('Enter'); await p.waitForSelector('#cntSave'); await p.fill('#cntQty', '7');
  const [r] = await Promise.all([p.waitForResponse((x) => x.url().endsWith('/entries')), p.keyboard.press('Enter')]); out.saved = [r.status(), r.url().includes(second)];
  await p.waitForFunction(() => !document.querySelector('#cntSave'));
  // ---- the screen is drawn again with its own code: nothing stays closed
  out.after = await box();
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestACountHeLeft(APICase):
    def test_nothing_is_written_in_it(self):
        item = catalog.create_item(self.db, self.ctx, {"name_en": "Shelf Item", "public_price": 1000})
        catalog.add_barcode(self.db, self.ctx, item, "6221043010397")
        first, second = (Counting(self.db).create(self.ctx, title=t, scope="items", item_ids=[item]) for t in ("رف 1", "رف 2"))
        out = run_node(self, SCRIPT, "owner", OWNER_PW, first, second, "6221043010397")
        rows = [(r["session_id"], r["qty"]) for r in self.db.all("SELECT session_id, qty FROM count_entries ORDER BY id")]
        self.assertEqual(rows, [(second, 7)], "a quantity was written in the count he left")
        self.assertEqual(out["errors"], [])
        self.assertEqual(out["while"], [False, 0], "the screen he left still takes what he types")
        self.assertEqual(out["door"], "6221043010397")
        self.assertFalse(out["fields"], "the item of the count he left is drawn on the new one")
        self.assertEqual(out["saved"], [200, True])
        self.assertTrue(out["after"][0])
        self.assertGreater(out["after"][1], 2)
