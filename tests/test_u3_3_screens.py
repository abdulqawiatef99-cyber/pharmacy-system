"""Update 3 new screens open in the browser with no script error (signed in as the owner, English and Arabic)."""
import json

from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, routes] = process.argv.slice(1);
""" + LOGIN + r"""
  const errors = [];
  p.on('pageerror', (e) => errors.push(String(e)));
  const out = {};
  for (const [hash, sel] of JSON.parse(routes)) {
    await p.goto(base + '/' + hash);
    try { await p.waitForSelector(sel, { timeout: 8000 }); out[hash] = true; } catch { out[hash] = false; }
  }
  out.errors = errors;
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


SCRIPT_CLICK = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  const errors = [];
  p.on('pageerror', (e) => errors.push(String(e)));
  const out = { steps: [] };
  await p.goto(base + '/#/reports');
  await p.waitForSelector("#app a[href='#/hikma-claim']", { timeout: 8000 });
  out.steps.push('reports');
  await p.locator("#app a[href='#/hikma-claim']").click();        // the screen's own link, clicked
  await p.waitForSelector('#hkGo', { timeout: 8000 });
  out.steps.push('claim');
  await p.waitForTimeout(800);                                     // its automatic read has answered by now
  const back = p.locator('#topbar a[data-nav="reports"]');          // and back to the reports screen, clicked too
  if (!(await back.isVisible())) await p.locator('#navMore > summary').click();
  await back.click();
  await p.waitForSelector("#app a[href='#/hikma-claim']", { timeout: 8000 });
  out.steps.push('reports-again');
  out.hash = await p.evaluate(() => location.hash);
  out.errors = errors;
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestUpdate3Screens(APICase):
    # Codex P2 on #694 (v3): the selector of the reports screen is scoped to #app. The claim has its own entry in the
    # bar now, and that entry sits inside the collapsed «المزيد», so an unscoped `a[href='#/hikma-claim']` matches the
    # bar's copy first — a link Playwright (and a person) cannot see until the menu is opened — and the screen looked
    # like it never opened while it was drawn all along. The screen's own link is the one this test is about.
    ROUTES = [["#/hikma-claim", "#hkGo"], ["#/reports", "#app a[href='#/hikma-claim']"]]

    def test_screens_open(self):
        out = run_node(self, SCRIPT, "owner", OWNER_PW, json.dumps(self.routes()))
        self.assertEqual(out.pop("errors"), [])
        self.assertTrue(all(out.values()), out)

    def test_the_claim_opens_from_the_reports_screen_and_the_reports_screen_opens_again(self):
        # the reviewer's scenario, driven by clicks and not by p.goto: the reports screen's own link opens the claim
        # (which reads its period by itself), and the reports screen then opens again from its own entry in the bar.
        # It is its own script, so it fails on its own and says what it measured in `steps`.
        out = run_node(self, SCRIPT_CLICK, "owner", OWNER_PW)
        self.assertEqual(out.pop("errors"), [])
        self.assertEqual(out["steps"], ["reports", "claim", "reports-again"], out)
        self.assertEqual(out["hash"], "#/reports")

    def routes(self):
        return self.ROUTES
