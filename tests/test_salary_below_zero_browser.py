"""The refusals of 26/12/2026 as they are met on the screens: a salary below zero says its way in words that stay long enough to be read, and the way is
there on the same screen, two months of it; the same advance within seconds; an expense of tomorrow; an invoice whose discount takes all. Invented
people and figures only."""
from datetime import timedelta
from unittest import mock

from app.catalog import service as cat
from app.core import people
from app.finance import expenses as fin, payroll as pay
from app.purchasing.service import Purchasing
from app.sales.cash import CashDrawer
from app.sales.service import local_today
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, last, month, next, tomorrow, invoice, shot] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {}; p.on('pageerror', (e) => { out.error = e.message; });
  await p.setViewportSize({ width: 1366, height: 768 });
  await p.evaluate(() => { const real = window.setTimeout; window.waits = []; window.setTimeout = (f, ms, ...a) => { window.waits.push(ms); return real(f, ms, ...a); }; });
  const toast = async () => { await p.waitForFunction(() => !document.querySelector('#toast').hidden); return (await p.locator('#toast').innerText()).trim(); };
  const quiet = () => p.evaluate(() => { document.querySelector('#toast').hidden = true; window.waits = []; });
  const card = p.locator('.staff'), field = (f) => card.locator(`[data-f="${f}"]`), press = (a) => card.locator(`[data-a="${a}"]`).click();
  const drawn = async (run) => { const old = await card.elementHandle(); await run(); await p.waitForFunction((el) => !el.isConnected, old); await card.waitFor(); };
  const badge = async () => ((await card.locator('h2 + .badge').count()) ? (await card.locator('h2 + .badge').innerText()).trim() : '');
  const open = (m) => drawn(() => p.fill('#stM', m));

  await p.goto(base + '/#/staff'); await card.waitFor();
  await open(last);
  const suggested = async () => (await card.locator('.totals > div', { hasText: 'المقترح' }).getAttribute('class'));
  out.suggested = [await suggested()];
  await quiet(); await press('approve'); out.refused = await toast();
  out.stays = await p.evaluate(() => window.waits.includes(20000)); out.after = await badge();
  if (shot) await p.screenshot({ path: shot + '-salary.png' });
  await field('bonus').fill('300'); await drawn(() => press('approve')); out.approved = await badge();
  const paid = async () => { await field('from').selectOption('drawer'); await press('pay'); await drawn(() => press('pay')); return badge(); };
  out.first = await paid();
  await open(month); out.suggested.push(await suggested()); await field('ded').fill('300'); await drawn(() => press('approve')); out.second = await paid();

  await open(next);
  const give = async (egp = '50') => { await card.locator('summary').click(); await field('adv').fill(egp); await field('advfrom').selectOption('drawer'); await quiet(); await press('advance'); };
  await drawn(() => give());
  await p.evaluate(() => { const now = Date.now; Date.now = () => now() + 5000; });          // past the four seconds in which the screen itself sends one press once
  await drawn(async () => { await give(); out.twice = await toast(); });
  // and one that another device wrote a moment ago: the card is drawn again, so that the sum he is sent to look at holds it
  await p.evaluate(async ([user_id, month]) => fetch('/api/staff', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm', 'Idempotency-Key': 'other-device' },
    body: JSON.stringify({ action: 'advance', user_id, month, amount: 7000, paid_from: 'drawer' }) }), [await card.getAttribute('data-u'), next]);
  const sum = async () => (await card.locator('.totals > div', { hasText: 'سلف الشهر' }).locator('b').innerText());
  out.sums = [await sum()];
  await drawn(() => give('70')); out.sums.push(await sum());

  await p.goto(base + '/#/expenses'); await p.locator('#exNew').waitFor();
  await p.fill('#exNew [name=a]', '20'); await p.fill('#exNew [name=d]', tomorrow); await p.locator('#exNew [name=n]').fill('تجربة'); await quiet();
  await p.click('#exNew button.btn.mt'); out.tomorrow = await toast(); out.typed = await p.inputValue('#exNew [name=a]');
  if (shot) await p.screenshot({ path: shot + '-expense.png' });

  await p.goto(base + '/#/purchases/' + invoice); await p.locator('.issues li').first().waitFor();
  out.invoice = (await p.locator('.issues li.err').allInnerTexts()).map((x) => x.replace(/\s+/g, ' ').trim()); out.approve = await p.locator('#approve').isDisabled();
  if (shot) await p.screenshot({ path: shot + '-invoice.png' });
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestWhatCannotBeOnTheScreens(APICase):
    def setUp(self):
        super().setUp()
        fin.ensure_defaults(self.db)
        self.uid = people.add_user(self.db, self.ctx, username="asst", full_name="Synthetic", password="Staff-Pass-2026", role_code="assistant")
        now = local_today()
        self.month, self.last = now.isoformat()[:7], (now.replace(day=1) - timedelta(days=1)).isoformat()[:7]
        self.next = (now.replace(day=1) + timedelta(days=32)).isoformat()[:7]
        self.tomorrow = f"{now + timedelta(days=1):%d/%m/%Y}"
        pay.set_pay(self.db, self.ctx, self.uid, 100000, 1)                         # 1,000.00, whole for one day of work
        for m in (self.last, self.month):
            pay.fix_attendance(self.db, self.ctx, self.uid, f"{m}-01", "10:00", "18:00", "بيانات تجربة")
        CashDrawer(self.db).open(self.ctx, 500000)
        pay.add_advance(self.db, self.ctx, self.uid, 130000, self.last, "سلفة", "drawer")      # 1,300.00
        p = Purchasing(self.db)
        self.invoice = p.create_manual(self.ctx, supplier_id=cat.create_supplier(self.db, self.ctx, name="مورد تجربة"))
        v = p.add_line(self.ctx, self.invoice, {"item_id": self.pan, "qty": 10, "public_price": 4000, "unit_net_price": 3000, "batch_no": "X1",
                                                "expiry_date": "12/2029"}, None)["invoice"]["version"]
        p.update_header(self.ctx, self.invoice, {"invoice_no": "77", "invoice_date": now.isoformat(), "extra_discount": 30000}, v)

    def test_each_is_said_and_the_way_that_the_words_name_is_there(self):
        with mock.patch.object(pay, "AUTO_KEY_SECONDS", 600):                      # «within seconds», however slow the machine that runs this
            out = run_node(self, SCRIPT, "owner", OWNER_PW, self.last, self.month, self.next, self.tomorrow, self.invoice)
        self.assertNotIn("error", out)
        self.assertEqual(out["suggested"], ["t-err", "t-ok"])                      # -300.00 is not suggested in green
        self.assertIn("أقل من صفر بمبلغ 300.00 ج", out["refused"])
        self.assertIn("زِد «مكافأة» هذا الشهر بهذا المبلغ", out["refused"])
        self.assertEqual((out["stays"], out["after"]), (True, ""))                 # two sentences to read and to do, not the seven seconds of a short one
        self.assertEqual((out["approved"], out["first"], out["second"]), ("✓ معتمد — لم يُصرف بعد: 0.00 ج", "✓ صُرف: 0.00 ج", "✓ صُرف: 700.00 ج"))
        self.assertEqual(sorted(e["amount"] for e in fin.listing(self.db, self.ctx)), [70000, 130000])       # two salaries of 1,000.00, and nothing of tomorrow's
        self.assertIn("سُجّلت لهذا الموظف سلفة بالمبلغ نفسه (50.00 ج) قبل ثوانٍ", out["twice"])
        self.assertEqual(out["sums"], ["50.00", "120.00"])
        self.assertEqual([r["amount"] for r in self.db.all("SELECT amount FROM staff_advances WHERE month=? ORDER BY amount", (self.next,))], [5000, 7000])
        self.assertIn("تاريخ المصروف بعد اليوم", out["tomorrow"])
        self.assertEqual(out["typed"], "20")                                       # what he typed waits for the right day
        self.assertEqual(CashDrawer(self.db).summary(self.ctx)["expected_cash"], 500000 - 130000 - 70000 - 5000 - 7000)
        self.assertEqual((len(out["invoice"]), out["approve"]), (1, True))
        self.assertIn("الخصم الإضافي أخذ ثمن الأصناف كله", out["invoice"][0])
