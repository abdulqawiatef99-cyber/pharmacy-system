"""The Excel file of «الفلوس راحت فين»: its two columns add up to what the screen says came in and went out. The close of a
shift, which only moves the drawer's cash to the treasury, stood among the sales as one more income. Real Chromium;
invented figures."""
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_money_wiring import WiringCase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.setViewportSize({width: 1366, height: 768});
  await p.route('**/api/export/xlsx', (r) => r.fulfill({status: 200, contentType: 'application/octet-stream', body: 'x'}));
  await p.goto(base + '/#/money');
  await p.locator('#mSumBox table').first().waitFor();
  const [req] = await Promise.all([p.waitForRequest(r => r.url().endsWith('/api/export/xlsx')), p.locator('[data-xl=msum]').click()]);
  console.log(JSON.stringify({ screen: await p.locator('#mSumBox > p').first().innerText(), sheets: req.postDataJSON().sheets }));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestTheFileAddsUp(WiringCase):
    def test_its_columns_are_the_screens_totals(self):
        self.sell(self.pan, packs=1)                                                      # 40.00 into the open drawer
        now = self.call("GET", "/api/cash/current")
        self.call("POST", "/api/cash/close", json={
            "shift_id": now["id"], "counted_cash": now["expected_cash"] - 500, "float_left": now["opening_cash"], "float_ack": True,
            "handover": False, "note": "ناقص خمسة"})
        out = run_node(self, SCRIPT, "owner", OWNER_PW)
        first, moved = out["sheets"]
        self.assertEqual([sum(r[i] for r in first["rows"]) for i in (2, 3)], first["total"][2:])
        self.assertEqual(first["total"][2:], [4000, 500])
        self.assertIn("40.00", out["screen"])
        self.assertEqual([r[1:] for r in moved["rows"]], [["تقفيل شيفت", 3500, 0]])
