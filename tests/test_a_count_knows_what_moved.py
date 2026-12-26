"""An account is counted, or its balance corrected, while something else moves it (26/12/2026): the shift is closed at the counter and its cash goes into the
main treasury while the owner is counting it. The difference written was that cash, on the name of whoever counted. Invented figures."""
from app.core.errors import Conflict, ValidationFailed
from app.finance import money
from app.sales.cash import CashDrawer
from tests.helpers import DBTestCase, OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase


class TestACountKnowsWhatMoved(DBTestCase):
    def setUp(self):
        super().setUp()
        self.t = money.treasury_id(self.db, self.ctx)
        money.owner_movement(self.db, self.ctx, self.t, 1_000_000, "owner_deposit", "رصيد تجربة")

    def written(self):
        one = lambda q: self.db.one(q)["n"]                                              # noqa: E731
        return (one("SELECT count(*) n FROM money_counts"), one("SELECT count(*) n FROM money_movements WHERE kind IN ('count_difference','opening_adjustment')"),
                one("SELECT count(*) n FROM notifications WHERE kind='money_count_difference'"),
                one("SELECT count(*) n FROM audit_log WHERE action IN ('money.count','money.opening_adjustment')"))

    def test_the_shift_that_was_closed_meanwhile_is_nobodys_shortage(self):
        drawer = CashDrawer(self.db)
        drawer.open(self.ctx, 50_000, note="أول اليوم")
        drawer.movement(self.ctx, 350_000, "deposit", "نقدية اليوم تجربة")
        seen = money.balance(self.db, self.ctx.org_id, self.t)                            # the page is drawn, and he begins to count: 9,950.00
        drawer.close(self.ctx, 400_000, note="تقفيل تجربة", float_left=50_000, float_ack=True)
        for write in (lambda: money.count(self.db, self.ctx, "treasury", 995_000, "ناقص خمسين", seen=seen),
                      lambda: money.count(self.db, self.ctx, self.t, 1_000_000, seen=seen),                      # equal to what he saw: no reason was typed
                      lambda: money.adjust_opening(self.db, self.ctx, self.t, 995_000, "تصحيح تجربة", seen=seen)):
            with self.assertRaises(Conflict) as e:
                write()
            self.assertEqual((e.exception.code, e.exception.details), ("balance_changed", {"balance": 1_350_000}))
            self.assertIn("كان 10,000.00 ج وهو الآن 13,500.00 ج", e.exception.message)
        self.assertEqual(self.written(), (0, 0, 0, 0))
        # he had counted the shift's cash with it, and nothing is short: the page was old, his figure is right
        self.assertEqual(money.count(self.db, self.ctx, self.t, 1_350_000, seen=seen)["difference"], 0)
        self.assertEqual(money.adjust_opening(self.db, self.ctx, self.t, 1_350_000, "تصحيح تجربة", seen=seen)["difference"], 0)
        self.assertEqual(self.written(), (1, 0, 0, 2))
        # he counts what the shift brought too
        out = money.count(self.db, self.ctx, self.t, 1_345_000, "ناقص خمسين", seen=1_350_000)
        self.assertEqual((out["expected"], out["difference"], out["balance"]), (1_350_000, -5_000, 1_345_000))
        self.assertEqual(self.written(), (2, 1, 1, 3))

    def test_what_he_saw_is_whole_piasters_and_an_older_screen_sends_none(self):
        for bad in (1.5, True, "ten"):
            with self.subTest(bad), self.assertRaises(ValidationFailed):
                money.count(self.db, self.ctx, self.t, 995_000, "ناقص خمسين", seen=bad)
        self.assertEqual(self.written(), (0, 0, 0, 0))
        self.assertEqual(money.count(self.db, self.ctx, self.t, 995_000, "ناقص خمسين")["difference"], -5_000)
        self.assertEqual(money.adjust_opening(self.db, self.ctx, self.t, 1_000_000, "تصحيح تجربة")["difference"], 5_000)

    def test_an_account_that_stands_at_nothing(self):
        """nothing on the page is a figure too: a wallet that was empty when he looked, and is not now"""
        wallet = money.create_account(self.db, self.ctx, "محفظة تجربة", "wallet")["id"]
        money.transfer(self.db, self.ctx, self.t, wallet, 20_000)
        with self.assertRaises(Conflict) as e:
            money.count(self.db, self.ctx, wallet, 0, seen=0)
        self.assertEqual(e.exception.details, {"balance": 20_000})

    def test_an_account_below_zero_is_said_as_it_is(self):
        """a bank account that may stand below nothing"""
        bank = money.create_account(self.db, self.ctx, "بنك تجربة", "bank", allow_negative=True)["id"]
        money.transfer(self.db, self.ctx, bank, self.t, 105)
        with self.assertRaises(Conflict) as e:
            money.count(self.db, self.ctx, bank, 0, seen=-5)
        self.assertIn("كان -0.05 ج وهو الآن -1.05 ج", e.exception.message)


SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, account] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {}; p.on('pageerror', (e) => { out.error = e.message; });
  const send = (path, body, key) => p.evaluate(async ([path, body, key]) => (await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm', 'Idempotency-Key': key },
    body: JSON.stringify(body) })).status, [path, body, key]);
  const toast = async () => { await p.waitForFunction(() => !document.querySelector('#toast').hidden); return (await p.locator('#toast').innerText()).trim(); };
  const quiet = () => p.evaluate(() => { document.querySelector('#toast').hidden = true; });

  await p.goto(base + '/#/money');
  const row = p.locator('tr', { has: p.locator(`[data-count="${account}"]`) }), form = p.locator('#mCountF');
  await row.locator('[data-count]').click();
  await form.locator('[name=c]').fill('9950'); await form.locator('[name=r]').fill('ناقص خمسين');
  out.before = await form.locator('[data-now]').innerText();
  out.other = await send('/api/money/owner', { account, amount: 350000, kind: 'owner_deposit', note: 'من جهاز تاني' }, 'other-1');
  await quiet(); await form.locator('button').click(); out.refused = await toast();
  await p.waitForFunction(() => document.querySelector('#mCountF [data-now]').textContent.startsWith('13'));
  out.now = [await form.locator('[data-now]').innerText(), await row.locator('b').allInnerTexts()];
  out.typed = [await form.locator('[name=c]').inputValue(), await form.locator('[name=r]').inputValue()];
  await form.locator('[name=c]').fill('13450'); await quiet(); await form.locator('button').click(); out.written = await toast();
  await form.waitFor({ state: 'detached' });

  // his own correction of the balance, on the account's page
  await p.goto(base + '/#/money/' + account); const adj = p.locator('#maAdj'); await adj.locator('[name=v]').fill('13500'); await adj.locator('[name=r]').fill('تصحيح تجربة');
  await send('/api/money/owner', { account, amount: 100000, kind: 'owner_withdrawal', note: 'من جهاز تاني' }, 'other-2');
  const save = async () => { await quiet(); await adj.locator('button').click(); await adj.locator('button').click(); return toast(); };
  out.adjust = await save(); out.kept = await adj.locator('[name=v]').inputValue();
  await adj.locator('[name=v]').fill('12500'); out.adjusted = await save();
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestItOnTheScreens(APICase):
    def test_he_is_told_and_what_he_typed_stays(self):
        t = money.treasury_id(self.db, self.ctx)
        money.owner_movement(self.db, self.ctx, t, 1_000_000, "owner_deposit", "رصيد تجربة")
        out = run_node(self, SCRIPT, "owner", OWNER_PW, t)
        self.assertNotIn("error", out)
        self.assertEqual((out["other"], out["before"], out["now"]), (201, "10,000.00", ["13,500.00", ["الخزينة الرئيسية", "13,500.00"]]))
        self.assertIn("كان 10,000.00 ج وهو الآن 13,500.00 ج", out["refused"])
        self.assertEqual(out["typed"], ["9950", "ناقص خمسين"])
        self.assertIn("-50.00", out["written"].replace("−", "-"))
        self.assertIn("كان 13,450.00 ج وهو الآن 12,450.00 ج", out["adjust"])
        self.assertEqual(out["kept"], "13500")
        self.assertIn("50.00", out["adjusted"])
        self.assertEqual([r["amount"] for r in self.db.all("SELECT amount FROM money_movements WHERE kind IN ('count_difference','opening_adjustment') ORDER BY rowid")], [-5_000, 5_000])
