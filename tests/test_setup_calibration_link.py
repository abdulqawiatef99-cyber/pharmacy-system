"""First setup after a clean start: a carry file that found no place for a till's label calibration sends him to the
screen that has the calibration fields, by its name and by a link (Codex on 888 and 891). Before, the warning said
«من الشاشة دي» on a screen that has no such field."""
import json

from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async () => {
    const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 }));
  });
  // the answer the server gives when the file names a till this machine does not have
  await p.route('**/api/print/printers', async (route) => {
    const res = await route.fetch();
    const body = await res.json();
    await route.fulfill({ response: res, json: { ...body, calibration_skipped: [{ id: 7, name: 'درج تجربة' }] } });
  });
  // a first run whose setup carried the old device settings: the program under test is already set up, so the two
  // answers of the setup form are given here and everything after them is the real program
  const me = await p.evaluate(async () => (await fetch('/api/me')).json());
  await p.route('**/api/setup', (route) => route.fulfill({ json: route.request().method() === 'POST'
    ? { me, carried: { applied: true } } : { needed: true } }));
  await p.goto(base + '/#/setup');
  await p.reload();
  await p.waitForSelector('#setupForm');
  await p.fill('#setupForm [name="pharmacy"]', 'صيدلية تجربة');
  await p.fill('#setupForm [name="full_name"]', 'مالك تجربة');
  await p.fill('#setupForm [name="username"]', user);
  await p.fill('#setupForm [name="password"]', pw);
  await p.fill('#setupForm [name="password2"]', pw);
  await p.selectOption('#setupForm [name="rounding"]', '0');
  await p.click('#setupForm button[type="submit"]');
  await p.waitForSelector('#spForm');
  const out = await p.evaluate(() => ({
    warnings: [...document.querySelectorAll('.badge.b-warn')].map((n) => n.textContent),
    fieldHere: !!document.querySelector('[name="label_gap"]'),
    links: [...document.querySelectorAll('section a.btn')].map((a) => a.getAttribute('href')),
  }));
  await p.locator('section a.btn[href="#/system"]').click();
  out.field = await p.waitForSelector('[name="label_gap"]', { state: 'attached', timeout: 15000 }).then(() => true).catch(() => false);
  out.title = await p.evaluate(() => document.querySelector('h1')?.textContent || '');
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestTheCalibrationWarningLeadsToTheCalibration(APICase):
    def test_it_names_the_screen_and_the_link_opens_the_fields(self):
        out = run_node(self, SCRIPT, "owner", OWNER_PW)
        shown = json.dumps(out, ensure_ascii=False)
        self.assertTrue(any("درج تجربة" in w for w in out["warnings"]), shown)
        self.assertTrue(any("«البرنامج والنسخ الاحتياطي»" in w for w in out["warnings"]), shown)
        self.assertFalse(any("من الشاشة دي" in w for w in out["warnings"]), shown)
        self.assertFalse(out["fieldHere"], "this screen has no calibration field, which is why it must point elsewhere")
        self.assertIn("#/system", out["links"], shown)
        self.assertTrue(out["field"], shown)
