"""The bell's number is there on every screen (the owner's tester, 24/12/2026): he signed in and read «99+», opened any screen and it was gone, and came
back by the clock up to a minute later, while the first screen said «785 إشعار جديد» under it. The number that was read was drawn and never kept: the
next screen drew the nought of the sign-in. Synthetic data only."""
from app.core import notify, people
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import run_node
from tests.test_api import APICase

STAFF_PW = "Staff-Pass-2026"
SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, pw, otherPw] = process.argv.slice(1), b = await chromium.launch(), p = await b.newPage(), out = {};
  const enter = async (u, w) => { await p.waitForSelector('#loginForm'); await p.fill('#loginForm [name=username]', u); await p.fill('#loginForm [name=password]', w); await p.click('#loginForm button'); await p.waitForSelector('#topbar:not([hidden])'); };
  const bell = () => p.evaluate(() => { const n = document.querySelector('#bellN'); return n.hidden ? '' : n.textContent; });
  const at = async (hash) => { await p.evaluate((h) => { location.hash = h; }, hash); await p.waitForLoadState('networkidle').catch(() => {}); await p.waitForTimeout(200); return bell(); };
  p.on('dialog', (d) => d.accept());
  await p.goto(base + '/'); await enter('owner', pw); await p.waitForFunction(() => !document.querySelector('#bellN').hidden);
  out.first = await bell(); out.screens = [await at('#/items'), await at('#/sales'), await at('#/home')];
  // ---- it was asked for on a screen he left at once: the number still comes
  const waits = [500]; await p.route('**/api/notifications?unread=1*', async (r) => { const a = await r.fetch(); await new Promise((ok) => setTimeout(ok, waits.shift() || 0)); await r.fulfill({ response: a }); });
  // out so soon after he came in that the form he signed in with still stands: it is the new one that takes the next name
  const leave = async () => { await p.evaluate(() => { document.querySelector('#loginForm')?.setAttribute('data-old', ''); document.querySelector('#logout').click(); }); await p.waitForSelector('#loginForm:not([data-old])'); };
  await leave(); await enter('owner', pw); await p.evaluate(() => { location.hash = '#/items'; }); await p.waitForTimeout(1200); out.late = await bell();
  // ---- all read: nothing on the next screen either
  await at('#/notifications'); await p.click('#nRead'); await p.waitForFunction(() => document.querySelector('#bellN').hidden); out.read = await at('#/items');
  // ---- an answer on its way for the one who left is not drawn over the number of the one who came
  waits.push(3000, 0); await leave(); await enter('owner', pw); await leave(); await enter('second', otherPw); await p.waitForFunction(() => !document.querySelector('#bellN').hidden); await p.waitForTimeout(3200);
  out.second = [await bell(), await at('#/items')];
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestTheBellsNumber(APICase):
    def test_it_stays_on_every_screen(self):
        people.add_user(self.db, self.ctx, username="second", full_name="Second Manager", password=STAFF_PW, role_code="manager")
        people.add_user(self.db, self.ctx, username="helper", full_name="Helper", password=STAFF_PW, role_code="assistant")
        ctx = self.login("helper", STAFF_PW)
        with self.db.transaction():
            for i in range(4):
                notify.emit(self.db, ctx, "synthetic", "warning", f"Synthetic {i}")
        out = run_node(self, SCRIPT, OWNER_PW, STAFF_PW)
        self.assertEqual(out, {"first": "4", "screens": ["4", "4", "4"], "late": "4", "read": "", "second": ["4", "4"]})
