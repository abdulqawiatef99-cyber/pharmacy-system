"""A person's first click on Export did nothing: on a first run the guided tour's bubble (its button row is the part
that takes the click) sat over the screen's own Export buttons, and a real click landed on the tour instead (a
Playwright click timed out until the tour was skipped). The bubble now picks a place that covers no control of the
screen when there is one. Checked in a real browser on the first-run tour of the screens that have an Excel button,
at the window sizes a pharmacy PC has. Synthetic data."""
import json

from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  const EXPORT = /Excel|تصدير|استخراج/i;
  const covered = () => p.evaluate((src) => {
    const re = new RegExp(src, 'i'), bub = document.querySelector('#tourBub');
    if (!bub) return null;
    const hit = [];
    for (const el of document.querySelectorAll('#app button, #app a[href], #app [data-xl]')) {
      if (!re.test(el.textContent || '') && !el.hasAttribute('data-xl')) continue;
      const b = el.getBoundingClientRect();
      if (!b.width || !b.height || b.bottom < 0 || b.top > innerHeight) continue;
      const top = document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2);
      if (top && bub.contains(top)) hit.push({ id: el.id || '', text: (el.textContent || '').trim().slice(0, 30) });
    }
    return { title: document.querySelector('#tourT')?.textContent, hit };
  }, EXPORT.source);
  const out = { covered: [], clicks: [] };
  for (const vp of [[1366, 768], [1280, 720], [1024, 700]]) {
    await p.setViewportSize({ width: vp[0], height: vp[1] });
    for (const scr of ['hikma-claim', 'owner-reports', 'reports', 'customers']) {
      await p.evaluate(() => localStorage.clear());               // a first run: the whole tour is still to come
      await p.goto(base + '/#/' + scr); await p.reload();
      try { await p.waitForSelector('#tourBub', { timeout: 5000 }); } catch { out.covered.push({ vp: vp.join('x'), scr, noTour: true }); continue; }
      for (let i = 0; i < 20; i++) {
        const r = await covered();
        if (!r) break;
        if (r.hit.length) out.covered.push({ vp: vp.join('x'), scr, ...r });
        // the real thing: the click lands on the button, it does not time out on the tour
        for (const sel of ['#hkXH', '#hkXI', '#app [data-xl]', '#app button:has-text("استخراج ملف Excel")']) {
          const loc = p.locator(sel).first();
          if (!(await loc.count()) || !(await loc.isVisible()) || !(await loc.isEnabled())) continue;
          try { await loc.click({ trial: true, timeout: 1500 }); } catch (e) {
            out.clicks.push({ vp: vp.join('x'), scr, sel, title: r.title, err: String(e).split('\n')[0].slice(0, 160) });
          }
        }
        const more = await p.evaluate(() => { const n = document.querySelector('#tourBub [data-tour-go="1"]'); if (!n) return false; n.click(); return true; });
        if (!more) break;
      }
    }
  }
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestTourDoesNotSitOnExport(APICase):
    def test_no_export_button_is_under_the_tour_on_a_first_run(self):
        out = run_node(self, SCRIPT, "owner", OWNER_PW)
        dump = json.dumps(out, ensure_ascii=False)
        shown = [c for c in out["covered"] if not c.get("noTour")]
        self.assertEqual(shown, [], "the tour covers an Export button, so a click on it lands on the tour: " + dump)
        self.assertEqual(out["clicks"], [], "a click on Export does not land while the tour is up: " + dump)
