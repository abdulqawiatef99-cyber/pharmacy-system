"""The claim's screen with the other branch chosen (the owner's day at the counter, 23/12/2026): the first branch's figures stood there until «اعرض» was pressed, and «Excel للمستشفى» gave the first
branch's file, with the second one's name in the box above it. The two files and the recording follow the claim that is drawn. Invented branches, one invoice each."""
from datetime import timedelta

from app.core.clock import local_day_bounds, local_today
from app.reports import hikma_claim as hk
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_money_wiring import WiringCase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, from, to] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {}; p.on('pageerror', (e) => { out.error = e.message; });
  let answer = async (r) => r.continue();
  await p.route('**/api/reports/hikma-claim?*', (r) => answer(r));
  await p.setViewportSize({ width: 1366, height: 768 });
  await p.goto(base + '/#/hikma-claim'); await p.locator('#hkOut .totals').waitFor();
  const state = () => p.evaluate(() => ({ closed: ['hkXH', 'hkXI', 'hkSave'].map((i) => document.getElementById(i).disabled), said: !document.querySelector('#hkOld')?.hidden,
    title: document.querySelector('#hkOut h2').innerText.split('—')[0].trim(), grey: +getComputedStyle(document.querySelector('#hkOut')).opacity < 1 }));
  const file = async () => { const [d] = await Promise.all([p.waitForEvent('download', { timeout: 5000 }), p.click('#hkXH')]); return d.suggestedFilename(); };
  const settled = async (name) => { await p.locator('#hkOut h2', { hasText: name }).first().waitFor(); await p.locator('#hkGo:not([disabled])').waitFor(); };
  await p.fill('#hkF', from); await p.fill('#hkT', to);
  out.dates = await state();                                                   // other days are written, and nothing was read yet
  await p.click('#hkGo'); await p.waitForFunction((f) => document.querySelector('#hkOut h2').innerText.includes(f), from); await p.locator('#hkGo:not([disabled])').waitFor();
  out.first = [await state(), await file()];
  await p.fill('#hkT', '01/01/2020'); out.typo = (await state()).closed; await p.fill('#hkT', to); out.back = await state();
  answer = async (r) => { await new Promise((ok) => setTimeout(ok, 700)); return r.continue(); };
  await p.selectOption('#hkB', 'mitkhalaf'); out.asked = await state();        // the second branch, and «اعرض» not pressed: closed while its claim is read
  await settled('ميت خلف'); out.second = [await state(), await file()];
  answer = async (r) => r.abort();
  await p.selectOption('#hkB', 'shibin'); await p.locator('#hkGo:not([disabled])').waitFor(); await p.waitForTimeout(200);
  out.noNetwork = await state();                                               // it could not be read: the other branch's figures stay closed
  answer = async (r) => r.continue();
  await p.click('#hkGo'); await settled('شبين'); out.again = await state();
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestTheClaimFollowsTheChoice(WiringCase):
    def test_the_files_are_of_the_branch_and_the_days_that_are_chosen(self):
        end = local_today().replace(day=1) - timedelta(days=1)
        start = end.replace(day=1)
        for branch, units in (("shibin", 2), ("mitkhalaf", 1)):
            who = self.call("POST", "/api/customers", 201, json={"name": f"Synthetic {branch}", "credit_limit": 10_000_000})["id"]
            hk.save_settings(self.db, self.ctx, branch, who)
            d = self.sell(self.pan, payments=[{"method": "credit", "amount": 2000 * units}], customer=who, units=units)
            with self.db.transaction():
                self.db.execute("UPDATE sales SET completed_at=? WHERE id=?", (local_day_bounds(start)[0], d["id"]))
        out = run_node(self, SCRIPT, "owner", OWNER_PW, f"{start:%d/%m/%Y}", f"{end:%d/%m/%Y}")
        self.assertNotIn("error", out)
        one, two = "مستشفى نور الحكمة – فرع شبين", "مستشفى نور الحكمة – فرع ميت خلف"
        opened, closed = [False] * 3, [True] * 3
        self.assertEqual((out["dates"]["closed"], out["dates"]["said"], out["dates"]["grey"]), (closed, True, True))
        self.assertEqual(out["first"][0], {"closed": opened, "said": False, "title": one, "grey": False})
        self.assertIn("فرع شبين", out["first"][1])
        self.assertEqual((out["typo"], out["back"]["closed"]), (closed, opened))
        self.assertEqual(out["asked"], {"closed": closed, "said": True, "title": one, "grey": True})
        self.assertEqual(out["second"][0], {"closed": opened, "said": False, "title": two, "grey": False})
        self.assertIn("فرع ميت خلف", out["second"][1])
        self.assertEqual(out["noNetwork"], {"closed": closed, "said": True, "title": two, "grey": True})
        self.assertEqual(out["again"], {"closed": opened, "said": False, "title": one, "grey": False})
