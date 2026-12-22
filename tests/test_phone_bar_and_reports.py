"""A phone's screen (independent review of 919): the time of the last backup has no row of its own in the bar, the red
strip still shows when the backup failed, and the reports page is as wide as the screen with a full month in it.
The month and the state of the backup are written into the server's answers in the browser. Synthetic data only."""
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async () => { const m = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${m.organization.id}:${m.user.id}`, JSON.stringify({ all: 1 })); });
  let failed = false;
  await p.route('**/api/backup/health', (r) => r.fulfill({ json: { ok: !failed, warn: failed, late: false, failed, last_good_at: '2026-12-22T09:30:00' } }));
  await p.route('**/api/reports/sales?*', async (route) => {
    const r = await route.fetch(), j = await r.json(), big = 98765432;
    j.daily = Array.from({ length: 31 }, (_, d) => ({ day: `2026-12-${String(d + 1).padStart(2, '0')}`, n: 312, total: big, cash: big, card: big, transfer: big, credit: big, returns: big, rounding: 55 }));
    j.by_user = ['موظف اسمه طويل جدا جدا جدا', 'Synthetic Very Long Employee Name'].map((name) => ({ name, n: 1234, total: big, discount: big }));
    j.by_hour = Array.from({ length: 24 }, (_, hour) => ({ hour, n: hour * 3, total: hour * 100000 }));
    await route.fulfill({ response: r, json: j }); });
  const out = {};
  for (const w of [360, 390, 1366]) {
    await p.setViewportSize({ width: w, height: 800 });
    await p.goto(base + '/#/reports'); await p.reload(); await p.waitForSelector('.hbars'); await p.waitForTimeout(400);
    out[w] = await p.evaluate(() => {
      const named = [...document.querySelectorAll('.hbars small')].filter((s) => getComputedStyle(s).visibility !== 'hidden');
      const boxes = named.map((s) => { const r = document.createRange(); r.selectNodeContents(s); return r.getBoundingClientRect(); });
      return { wider: document.documentElement.scrollWidth - document.documentElement.clientWidth, hours: named.length,
        touching: boxes.filter((a, i) => boxes.some((b, j) => j > i && a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom)).length,
        time: document.querySelector('#backupWhen').getClientRects().length > 0, strip: document.querySelector('#backupAlert').getClientRects().length > 0 }; });
  }
  failed = true;
  await p.setViewportSize({ width: 390, height: 800 }); await p.reload(); await p.waitForSelector('#backupAlert:not([hidden])');
  out.failed = await p.evaluate(() => { const r = document.querySelector('#backupAlert').getBoundingClientRect(); return [r.top >= 0 && r.bottom <= innerHeight && r.height > 0, document.querySelector('#backupAlert').textContent.includes('فشلت')]; });
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestAPhonesScreen(APICase):
    def test_the_bar_and_the_reports_fit_a_phone(self):
        out = run_node(self, SCRIPT, "owner", OWNER_PW)
        for width in ("360", "390"):
            with self.subTest(width=width):
                self.assertEqual(out[width]["wider"], 0, "the reports page is wider than the phone")
                self.assertTrue(4 <= out[width]["hours"] <= 8, out[width])
                self.assertEqual(out[width]["touching"], 0, "two hours are written over each other")
                self.assertEqual((out[width]["time"], out[width]["strip"]), (False, False))
        self.assertEqual((out["1366"]["wider"], out["1366"]["hours"], out["1366"]["time"]), (0, 24, True), out["1366"])
        self.assertEqual(out["failed"], [True, True], "a failed backup is not said on a phone")
