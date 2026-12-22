"""Two of the owner's settings had no way in (full review 22/12/2026).

«فحص الخصم غير المنطقي» (N1, review 15/12/2026) shipped off, for the owner to turn on, and no screen and no address could turn
it on: only the tests could. «قواعد رد المدفوعات» (27/11/2026) has its panel, but the panel asked for a name the page does
not have, so it was never drawn for anybody. Both are on the settings screen now, for the owner alone. Synthetic data only."""
from app.core import people
from app.procurement import purchase_plan as pp
from app.sales.refunds import METHODS, rule_settings
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase, H

URL = "/api/settings/discount-ceiling"

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async () => { const m = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${m.organization.id}:${m.user.id}`, JSON.stringify({ all: 1 })); });
  const open = async () => { await p.goto(base + '/#/users'); await p.reload(); await p.waitForFunction(() => document.querySelector('#dcForm')?.pct.value); };
  const form = () => p.evaluate(() => { const f = document.querySelector('#dcForm'); return [f.on.checked, f.pct.value]; });
  const out = {}, errors = []; p.on('pageerror', (e) => errors.push(e.message));
  await open(); out.first = await form();
  await p.check('#dcForm [name=on]'); await p.fill('#dcForm [name=pct]', '55.5');
  await Promise.all([p.waitForResponse((r) => r.url().endsWith('/api/settings/discount-ceiling') && r.request().method() === 'PUT'), p.click('#dcForm button')]);
  await open(); out.saved = await form();
  // how a return is paid back: the order of the ways, changed here for the first time from the screen
  const rules = () => p.evaluate(() => { const f = document.querySelector('#refundRules').elements; return [f.allocation.value, [...f.tender].map((t) => t.value), f.unreviewed.checked, f.capCredit.checked]; });
  out.rules = await rules();
  await p.selectOption('#refundRules [name=allocation]', 'proportional');
  await p.locator('#refundRules [name=tender]').first().selectOption(out.rules[1][3]);
  await Promise.all([p.waitForResponse((r) => r.url().endsWith('/api/settings/sales') && r.request().method() === 'PUT'), p.click('#refundRules button')]);
  await open(); out.changed = await rules();
  out.errors = errors;
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


MANAGER = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.goto(base + '/#/users'); await p.reload(); await p.waitForSelector('#retWin');
  console.log(JSON.stringify(await p.evaluate(() => ({ window: !!document.querySelector('#retWin'), ceiling: !!document.querySelector('#dcForm'), refund: !!document.querySelector('#refundRules') }))));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


class TestTheOwnersSwitch(APICase):
    def test_the_owner_turns_it_on_and_the_plan_reads_it(self):
        self.http_login()
        self.assertEqual(self.c.get(URL, headers=H).json(), {"enabled": False, "bp": 6000})
        self.assertIsNone(pp.discount_ceiling(self.db, self.ctx.org_id))
        r = self.c.put(URL, json={"enabled": True, "bp": 5500}, headers=H)
        self.assertEqual((r.status_code, r.json()), (200, {"enabled": True, "bp": 5500}))
        self.assertEqual(self.c.get("/api/procurement/plan", headers=H).json()["discount_ceiling_bp"], 5500)
        for wrong in ({"enabled": "yes"}, {"enabled": True, "bp": 0}, {"enabled": True, "bp": 10001}, {"enabled": True, "bp": "x"}, {}):
            self.assertEqual(self.c.put(URL, json=wrong, headers=H).status_code, 422, wrong)
        self.assertEqual(pp.discount_ceiling(self.db, self.ctx.org_id), 5500)

    def test_nobody_else_turns_it(self):
        people.add_user(self.db, self.ctx, username="manager1", full_name="M", password="Staff-Pass-2026", role_code="manager")
        people.add_user(self.db, self.ctx, username="assistant1", full_name="A", password="Staff-Pass-2026", role_code="assistant")
        for who in ("manager1", "assistant1"):
            self.http_login(who, "Staff-Pass-2026")
            self.assertEqual(self.c.put(URL, json={"enabled": True}, headers=H).status_code, 403, who)
        self.assertEqual(self.c.get(URL, headers=H).status_code, 403)
        self.assertIsNone(pp.discount_ceiling(self.db, self.ctx.org_id))


@needs_browser
class TestItsPlaceOnTheScreen(APICase):
    def test_turned_on_from_the_settings_screen(self):
        out = run_node(self, SCRIPT, "owner", OWNER_PW)
        self.assertEqual((out["first"], out["saved"], out["errors"]), ([False, "60"], [True, "55.5"], []))
        self.assertEqual(pp.ceiling_setting(self.db, self.ctx.org_id), {"enabled": True, "bp": 5550})
        ways = list(METHODS)
        self.assertEqual(out["rules"], ["original_order", ways, False, True])
        ways[0], ways[3] = ways[3], ways[0]
        self.assertEqual(out["changed"], ["proportional", ways, False, True])
        self.assertEqual(rule_settings(self.db, self.ctx.org_id)["refund_order"], ways)

    def test_a_manager_does_not_see_them(self):
        people.add_user(self.db, self.ctx, username="manager1", full_name="M", password="Staff-Pass-2026", role_code="manager")
        out = run_node(self, MANAGER, "manager1", "Staff-Pass-2026")
        self.assertEqual(out, {"window": True, "ceiling": False, "refund": False})
