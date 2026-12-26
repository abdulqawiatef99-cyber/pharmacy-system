"""The customer's page, «تحصيل من الحساب»: the owner puts the cash straight into the main treasury (his request, 25/12/2026). With no shift open the
treasury stands chosen; with one open the drawer does, as before. Whoever does not keep the treasury's money sees the list he always saw.
Synthetic data only."""
from app.core import people
from app.finance import money
from app.sales.cash import CashDrawer
from app.sales.service import Sales
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import run_node
from tests.r3_debt import owe
from tests.test_api import APICase

PW = "Staff-Pass-2026"
DRAWER, TREASURY, CARD, WALLET = "نقدًا في خزينة الشيفت", "نقدًا في الخزينة الرئيسية", "فيزا", "محفظة إلكترونية"
SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, ownerPw, staffPw, cid] = process.argv.slice(1), H = { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, out = { sent: [] };
  const b = await chromium.launch();
  const post = (p, path, body, method = 'POST') => p.evaluate(([path, body, method, H]) => fetch(path, { method, headers: H, body: JSON.stringify(body) }).then((r) => r.status), [path, body, method, H]);
  const page = async (username, password, { lang = 'ar', ...view } = {}) => {
    const p = await (await b.newContext(view)).newPage();
    p.on('pageerror', (e) => (out.errors ||= []).push(e.message));
    p.on('request', (r) => { if (r.url().endsWith('/payments')) out.sent.push(r.postDataJSON()); if (r.url().endsWith('/api/money/accounts')) p.places = true; });
    await p.goto(base + '/'); await p.waitForSelector('#loginForm');
    await post(p, '/api/auth/login', { username, password }); await post(p, '/api/me/prefs', { lang }, 'PUT');
    return p;
  };
  const customer = async (p) => {                     // his page, and the list as it stands: what it offers and what is chosen
    await p.goto(base + '/#/home'); await p.goto(base + '/#/customers/' + cid); await p.reload(); await p.waitForSelector('#cPay');
    return p.$eval('#cPay [name=m]', (s) => [[...s.options].map((o) => o.text), s.selectedOptions[0].text]);
  };
  const pay = async (p, amount, way, press = (p) => p.click('#cPay button')) => {
    if (way) await p.selectOption('#cPay [name=m]', { label: way });
    await p.fill('#cPay [name=a]', amount);
    await p.evaluate(() => { document.querySelector('#toast').hidden = true; });                 // what the one before it said
    const channel = await p.isVisible('#cPayCh'), [r] = await Promise.all([p.waitForResponse((r) => r.url().endsWith('/payments')), press(p)]);
    return [r.status(), channel, await p.locator('#toast:not([hidden])').innerText()];
  };
  const account = (p, text) => p.waitForFunction((text) => [...document.querySelectorAll('#app table tr')].some((tr) => tr.innerText.replace(/\s+/g, ' ').includes(text)), text, { timeout: 8000 }).then(() => true).catch(() => false);

  let p = await page('owner', ownerPw);
  out.closed = await customer(p);
  out.first = await pay(p, '19714.23', null, (p) => p.press('#cPay [name=a]', 'Enter'));          // typed, and Enter: nothing else is asked
  out.told = await account(p, '%(treasury)s − 19,714.23');
  out.over = await pay(p, '9999999');
  await post(p, '/api/cash/open', { opening_cash: 10000 });
  out.open = await customer(p);
  out.chosen = await pay(p, '100', '%(treasury)s');
  await customer(p);
  out.drawer = await pay(p, '50', '%(drawer)s');
  out.drawerTold = await account(p, '%(drawer_said)s − 50.00');

  const staff = await page('hany', staffPw);
  out.staff = await customer(staff);
  out.staffPaid = await pay(staff, '7');
  out.staffAsked = !!staff.places;
  await staff.waitForTimeout(300);
  out.box = await staff.locator('dialog[open]').count();

  const en = await page('owner', ownerPw, { lang: 'en', viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });
  out.english = await customer(en);
  out.wide = await en.evaluate(() => { const f = document.querySelector('#cPay'); return [document.documentElement.scrollWidth - innerWidth, ...[...f.querySelectorAll('input, select:not([name=ch]), button')].map((x) => { const r = x.getBoundingClientRect(); return r.left >= 0 && r.right <= innerWidth && r.height >= 40; })]; });
  out.phone = await pay(en, '3', 'Cash in the main safe', (p) => p.tap('#cPay button'));
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
""" % {"treasury": TREASURY, "drawer": DRAWER, "drawer_said": "نقدًا"}


@needs_browser
class TestCollectionIntoTheTreasury(APICase):
    def test_the_list_what_is_chosen_and_where_the_money_goes(self):
        sales = Sales(self.db)
        cid = sales.create_customer(self.ctx, name="شركة تجربة للتوريدات", credit_limit=5_000_000)
        owe(self.db, self.ctx, cid, 2_000_000)
        people.add_user(self.db, self.ctx, username="hany", full_name="هاني", password=PW, role_code="pharmacist")
        out = run_node(self, SCRIPT, OWNER_PW, PW, cid)
        self.assertNotIn("errors", out)
        everything = [DRAWER, TREASURY, CARD, WALLET]
        self.assertEqual((out["closed"], out["open"]), ([everything, TREASURY], [everything, DRAWER]))
        self.assertEqual(out["first"], [200, False, "✓ سُجّل في الخزينة الرئيسية"])
        self.assertTrue(out["told"], out)
        self.assertEqual((out["over"][0], out["chosen"], out["drawer"]), (422, [200, False, "✓ سُجّل في الخزينة الرئيسية"], [200, False, "✓ تم التسجيل"]))
        self.assertIn("أكبر", out["over"][2])
        self.assertTrue(out["drawerTold"], out)
        # an employee: the list he always had, the open drawer, and no box that asks for a PIN
        self.assertEqual((out["staff"], out["staffPaid"], out["staffAsked"], out["box"]), ([[DRAWER, CARD, WALLET], DRAWER], [200, False, "✓ تم التسجيل"], False, 0))
        # the owner's phone, in English
        self.assertEqual(out["english"], [["Cash in the shift drawer", "Cash in the main safe", "Card", "E-wallet"], "Cash in the shift drawer"])
        self.assertEqual((out["wide"], out["phone"]), ([0, True, True, True], [200, False, "✓ Recorded in the main safe"]))
        into = {"method": "cash", "place": "treasury", "channel_id": None}
        self.assertEqual(out["sent"], [{"amount": 1_971_423, **into}, {"amount": 999_999_900, **into}, {"amount": 10_000, **into},
                                       {"amount": 5_000, "method": "cash", "channel_id": None}, {"amount": 700, "method": "cash", "channel_id": None}, {"amount": 300, **into}])
        t = money.find_treasury(self.db, self.ctx.org_id)
        self.assertEqual(money.balance(self.db, self.ctx.org_id, t), 1_971_423 + 10_000 + 300)
        self.assertEqual(CashDrawer(self.db).summary(self.ctx)["cash_by_kind"], {"customer_payment": 5_700})
        self.assertEqual(sales.balance(self.ctx, cid), 2_000_000 - 1_971_423 - 10_000 - 5_000 - 700 - 300)
