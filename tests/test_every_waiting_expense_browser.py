"""What waits for approval on the expenses' screen (the owner's day, 23/12/2026): the first screen counted every waiting expense and this one showed those of the report's month only, so last month's
stood nowhere. All of them stand there, whatever the period of the report under them, the oldest first, with their count and their sum. Invented expenses only."""
from datetime import timedelta

from app.core import people
from app.core.clock import local_today
from app.finance import expenses as fin
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

PW = "Staff-Pass-2026"
SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, decide] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {}, asked = []; p.on('pageerror', (e) => { out.error = e.message; });
  p.on('request', (r) => { if (r.url().includes('/api/expenses?')) asked.push(r.url().split('?')[1]); });
  await p.setViewportSize({ width: 1366, height: 768 });
  if (decide) {
    await p.goto(base + '/#/home'); await p.locator('ul.notes li', { hasText: 'مصروف بانتظار موافقتك' }).waitFor();
    out.home = (await p.locator('ul.notes li', { hasText: 'مصروف بانتظار موافقتك' }).innerText()).match(/\d+/)[0];
  }
  await p.goto(base + '/#/expenses'); await p.locator('#exRep table').waitFor();
  const text = (el) => el.innerText.replace(/\s+/g, ' ').trim();
  const list = async (sel) => (await p.locator(sel + ' tbody tr td:nth-child(3)').allInnerTexts());
  const state = async () => ({ head: await p.locator('#app h2', { hasText: 'بانتظار موافقتك' }).evaluateAll((l, f) => l.map((el) => el.innerText.replace(/\s+/g, ' ').trim())),
    waits: await list('#app section:has(> h2:has-text("بانتظار موافقتك"))'), report: await list('#exRep'), days: await p.locator('#exRep h2').evaluate(text) });
  out.first = await state();
  if (!decide) { out.asked = asked; console.log(JSON.stringify(out)); await b.close(); return; }
  const drawn = async (run) => { const old = await p.locator('#exRep').elementHandle(); await run(); await p.waitForFunction((el) => !el.isConnected, old); await p.locator('#exRep table').waitFor(); };
  await drawn(() => p.click('#exRange [data-rp="last"]')); out.lastMonth = await state();
  await drawn(() => p.locator('[data-exok]').first().click()); out.approved = await state();        // the oldest: the report stays on the month he was reading
  p.once('dialog', (d) => d.accept('مكرر'));
  await drawn(() => p.locator('[data-exno]').last().click()); out.rejected = await state();
  while (await p.locator('[data-exok]').count()) await drawn(() => p.locator('[data-exok]').first().click());
  out.none = await state();
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestEveryWaitingExpense(APICase):
    def setUp(self):
        super().setUp()
        fin.ensure_defaults(self.db)
        people.add_user(self.db, self.ctx, username="asst", full_name="Synthetic", password=PW, role_code="assistant")
        who, cat, now = self.login("asst", PW), fin.categories(self.db, self.ctx)[0]["id"], local_today()
        last = now.replace(day=1) - timedelta(days=1)
        self.month, self.last = f"{now.replace(day=1):%d/%m/%Y}", f"{last.replace(day=1):%d/%m/%Y}"

        def one(amount, day, ctx=who):
            return fin.record(self.db, ctx, category_id=cat, amount=amount, paid_from="outside", spent_on=day.isoformat())["id"]
        one(1100, now)
        one(2200, last)
        one(3300, last.replace(day=1) - timedelta(days=1))                  # two months back
        one(4400, last, self.ctx)                                           # the owner's own waits for nobody
        fin.decide(self.db, self.ctx, one(5500, last), False, "مكرر")

    def test_all_of_them_whatever_the_period(self):
        out = run_node(self, SCRIPT, "owner", OWNER_PW, "decide")
        self.assertNotIn("error", out)
        self.assertEqual(out["home"], "3")
        for at in ("first", "lastMonth"):                                   # the same three under both periods, the oldest first
            self.assertEqual((out[at]["head"], out[at]["waits"]), (["⚠ بانتظار موافقتك (3) — 66.00 ج"], ["33.00", "22.00", "11.00"]), at)
        self.assertEqual(out["first"]["report"], ["11.00"])
        self.assertIn(self.month, out["first"]["days"])
        self.assertCountEqual(out["lastMonth"]["report"], ["22.00", "44.00", "55.00"])
        self.assertEqual((out["approved"]["head"], out["approved"]["waits"]), (["⚠ بانتظار موافقتك (2) — 33.00 ج"], ["22.00", "11.00"]))
        self.assertEqual((out["rejected"]["head"], out["rejected"]["waits"]), (["⚠ بانتظار موافقتك (1) — 22.00 ج"], ["22.00"]))
        for at in ("lastMonth", "approved", "rejected", "none"):
            self.assertIn(self.last, out[at]["days"], at)
        self.assertEqual((out["none"]["head"], out["none"]["waits"]), ([], []))

    def test_who_approves_nothing_sees_his_own_month_as_before(self):
        out = run_node(self, SCRIPT, "asst", PW)
        self.assertNotIn("error", out)
        self.assertEqual((out["first"]["head"], out["first"]["waits"], out["first"]["report"]), ([], [], ["11.00"]))
        self.assertFalse([q for q in out["asked"] if "status" in q])
