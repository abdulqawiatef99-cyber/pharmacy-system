"""On a phone the money stands first: a customer's debt and what he pays, and the count of the drawer (a day walked with a thumb, 24/12/2026).

The box of what a customer pays stood 1,560 px down, under nine boxes of his names, phones and addresses, and his account at 6,600; the count of
the drawer 2,143 px down, under a thousand of checks that were all well. A wide screen stays as it was. Synthetic data only."""
from datetime import date, timedelta
from decimal import Decimal

from app.inventory import service as inventory
from app.sales.cash import CashDrawer
from app.sales.service import Sales
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import run_node
from tests.test_api import APICase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, cust] = process.argv.slice(1), b = await chromium.launch(), out = { errors: [] };
  const enter = async (o) => { const p = await (await b.newContext(o)).newPage(); p.on('pageerror', (e) => out.errors.push(e.message)); await p.goto(base + '/'); await p.waitForSelector('#loginForm');
    await p.evaluate(async ([u, w]) => { await fetch('/api/auth/login', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ username: u, password: w }) });
      const { organization, user } = await (await fetch('/api/me')).json(); localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); }, [user, pw]); return p; };
  const go = async (p, hash, ready) => { await p.goto(base + '/' + hash); await p.reload(); await p.waitForSelector(ready); await p.waitForLoadState('networkidle').catch(() => {}); await p.waitForTimeout(150); };
  // under the thumb: on the glass before anything is moved, and nothing lies over it
  const within = (p, ...sel) => p.evaluate((all) => all.map((s) => { const el = document.querySelector(s); if (!el?.checkVisibility()) return false; const r = el.getBoundingClientRect(), at = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2); return r.bottom <= innerHeight && (at === el || el.contains(at)); }), sel);
  const seen = (p, ...sel) => p.evaluate((all) => all.map((s) => !!document.querySelector(s)?.checkVisibility()), sel);
  const top = (p, sel) => p.evaluate((s) => document.querySelector(s).getBoundingClientRect().top, sel);
  const checks = (p) => p.evaluate(async () => { const r = await (await fetch('/api/health/day')).json(), all = [...r.day, ...r.pc], rows = [...document.querySelectorAll('#shHealth tr')].filter((x) => x.checkVisibility());
    return { all: all.length, look: all.filter((c) => c.status !== 'ok').length, rows: rows.length, well: rows.filter((x) => x.querySelector('.b-ok')).length }; });

  const p = await enter({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });
  // ---- a customer pays from what he owes
  await go(p, '#/customers/' + cust, '#cPay');
  out.pay = await within(p, '#cPay [name=a]', '#cPay button'); out.data = await seen(p, '#cPhone', '#cSave'); out.account = await top(p, '#cAccount') < await top(p, '#cUsual');
  await p.tap('.cu-data > summary'); await p.fill('#cPhone', '01000000222'); await p.tap('#cSave'); await p.waitForFunction(() => document.querySelector('.totals')?.innerText.includes('01000000222'));
  await p.fill('#cPay [name=a]', '10'); await p.tap('#cPay button'); await p.waitForFunction(() => document.querySelector('.totals')?.innerText.includes('20.00')); out.paid = true;
  const small = await enter({ viewport: { width: 360, height: 740 }, hasTouch: true, isMobile: true });
  await go(small, '#/customers/' + cust, '#cPay'); out.small = await within(small, '#cPay [name=a]', '#cuSale'); await small.close();
  // ---- the count of the drawer
  await go(p, '#/shift', '#shHealth .badge'); out.door = await within(p, '#shToCount'); out.phone = await checks(p);
  await p.tap('#shWell > summary'); out.opened = await checks(p);
  await p.evaluate(() => scrollTo(0, 0)); await p.tap('#shToCount'); await p.waitForTimeout(150);
  out.count = await p.evaluate(() => { const f = document.activeElement, r = f.getBoundingClientRect(), h = document.querySelector('#shClose h2').getBoundingClientRect(), bar = document.querySelector('.topbar').getBoundingClientRect();
    return { box: f.dataset.d, high: Math.round(r.height), heading: h.top >= (bar.top < 5 ? bar.bottom : 0) && h.bottom <= innerHeight, seen: r.bottom <= innerHeight }; });

  const pc = await enter({ viewport: { width: 1366, height: 768 } });
  await go(pc, '#/customers/' + cust, '#cPay'); out.wide = await seen(pc, '#cPhone', '#cSave', '.cu-data > summary'); out.wideFirst = await pc.evaluate(() => [...document.querySelectorAll('.grid2 > section')].map((x) => [x.id, x.getBoundingClientRect()]).sort(([, a], [, b]) => a.top - b.top || b.right - a.right)[0][0]);
  await go(pc, '#/shift', '#shHealth .badge'); out.wideDoor = await seen(pc, '#shToCount', '#shWell'); out.wideChecks = await checks(pc);
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestMoneyStandsFirstOnAPhone(APICase):
    def test_a_debt_is_paid_and_the_drawer_counted_without_searching(self):
        sales = Sales(self.db)
        CashDrawer(self.db).open(self.ctx, 0)
        with self.db.transaction():
            lot = inventory.get_or_create_batch(self.db, self.ctx, self.pan, "B1", (date.today() + timedelta(days=400)).isoformat())
            inventory.post_movement(self.db, self.ctx, item_id=self.pan, qty_delta=20, batch_id=lot, movement_type="purchase", unit_cost=Decimal("15"))
        cust = sales.create_customer(self.ctx, name="عميل تجربة باسم ثلاثي", phone="01000000111", credit_limit=100000)
        sid = sales.create(self.ctx, cust)
        total = sales.add_line(self.ctx, sid, self.pan, units=2)["total"]
        sales.complete(self.ctx, sid, payments=[{"method": "credit", "amount": total}],
                       safety_decisions={i: "ok" for i in range(len(sales.safety_check(self.ctx, sid)))})
        sales.customer_payment(self.ctx, cust, total - 3000)      # he owes 30.00
        out = run_node(self, SCRIPT, "owner", OWNER_PW, cust)
        self.assertEqual(out["errors"], [])
        self.assertEqual(out["pay"], [True, True], "what he pays is not on the first look")
        self.assertEqual(out["data"], [False, False], "the boxes of his data stand before the money")
        self.assertTrue(out["account"], "his account stands under all that he ever bought")
        self.assertTrue(out["paid"])
        self.assertEqual(out["small"], [True, True], "what he pays is under the glass at 360 px")
        self.assertEqual(out["door"], [True], "the way to the count is not on the first look")
        look = out["phone"]["look"]
        self.assertGreater(look, 0)
        self.assertEqual((out["phone"]["rows"], out["phone"]["well"]), (look, 0), "what needs a look, and only that, stands open")
        self.assertEqual(out["opened"]["rows"], out["opened"]["all"], "a check is nowhere on the phone")
        self.assertEqual(out["count"], {"box": "20000", "high": 44, "heading": True, "seen": True})
        self.assertEqual(out["wide"], [True, True, False], "the wide screen of a customer changed")
        self.assertEqual(out["wideFirst"], "cUsual")
        self.assertEqual(out["wideDoor"], [False, False])
        self.assertEqual(out["wideChecks"]["rows"], out["wideChecks"]["all"])
