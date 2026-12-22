"""The sale screen came back over the screen opened after it (review before release 40): its first empty invoice is a POST, which the
page waits for wherever he has gone meanwhile, and then the sale was drawn over the items, the drawer or a message. Synthetic data only."""
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {}; let asked = 0;
  const errors = []; p.on('pageerror', (e) => errors.push(e.message));
  await p.route('**/api/sales', async (r) => { if (r.request().method() !== 'POST') return r.fallback(); asked++; await new Promise((d) => setTimeout(d, 900)); await r.fallback(); });
  const waits = async (n) => { for (let i = 0; i < 200 && asked < n; i++) await p.waitForTimeout(20); };
  const go = (h) => p.evaluate((h) => { location.hash = h; }, h);
  const here = async () => ({ at: await p.evaluate(() => location.hash), sale: await p.locator('#posQ').count(), title: (await p.locator('#app h1').first().innerText().catch(() => '')).trim() });
  await go('#/pos'); await waits(1); await go('#/items'); await p.waitForSelector('#app h1');
  await p.waitForTimeout(1600); out.items = await here();
  await go('#/pos'); await p.waitForSelector('#posQ'); await p.waitForTimeout(300);
  out.back = [await p.locator('.pos-tab, [data-tab]').count(), asked];                  // the invoice asked for then, and no other
  await p.keyboard.press('Insert'); await waits(asked + 1); await go('#/shift'); await p.waitForTimeout(1600); out.shift = await here();
  out.errors = errors; console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestTheScreenHeIsOn(APICase):
    def test_the_sale_never_draws_over_the_screen_opened_after_it(self):
        out = run_node(self, SCRIPT, "owner", OWNER_PW)
        self.assertEqual((out["items"]["at"], out["items"]["sale"]), ("#/items", 0), out)
        self.assertIn("الأصناف", out["items"]["title"])
        self.assertEqual(out["back"], [1, 1], out)
        self.assertEqual((out["shift"]["at"], out["shift"]["sale"]), ("#/shift", 0), out)
        self.assertEqual(out["errors"], [])
