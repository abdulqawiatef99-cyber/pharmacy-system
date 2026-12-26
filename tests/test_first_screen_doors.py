"""The owner's first screen, his tester's second day (24/12/2026): a shortage opened the shift that is open now and not its own closing; a line he
had opened stayed, and «تعليم الكل كمقروء» took the shortage off the screen of whoever never opened it, with no word; and one day had 150
invoices there and 152 on the page behind it. Invented data only."""
from dataclasses import replace
from datetime import timedelta

from app.core import notify, people
from app.reports import first_screen
from app.reports.day_review import day_review
from app.sales.cash import CashDrawer
from app.sales.service import Sales
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import H, APICase
from tests.test_first_screen import PW, TODAY, YESTERDAY, First


class Told(First):
    def setUp(self):
        super().setUp()
        people.add_user(self.db, self.ctx, username="mgr1", full_name="مدير تجربة", password=PW, role_code="manager")
        self.mgr = self.login("mgr1", PW)

    def short(self, by=12_000):
        """A closing of the manager's, short by this much; its shift's id."""
        shift, drawer = self.open_shift_id(), CashDrawer(self.db)
        drawer.close(self.mgr, drawer.summary(self.mgr)["expected_cash"] - by, "عدّيت الدرج مرتين وناقص")
        return shift

    def order(self, it):
        """A delivery order of the day before, still out; its id."""
        sid = self.s.create(self.ctx)
        self.s.add_line(self.ctx, sid, it, units=1)
        self.finish(sid, self.s.set_details(self.ctx, sid, {"kind": "delivery", "delivery": {"address": "شارع تجربة", "phone": "0100", "fee": 0}})["total"])
        self.yesterday("sales", sid, "completed_at")
        return sid


class TestOneNumberOfInvoices(Told):
    def test_the_first_screen_and_the_page_behind_it_count_the_same(self):
        it = self.item("Zan Count")
        self.buy(it, 30, 8000)
        order = self.order(it)
        for s in (self.sell(it, 1)["id"], self.sell(it, 1)["id"]):
            self.yesterday("sales", s, "completed_at")
        new = [self.sell(it, 1)["id"] for _ in range(4)]
        self.s.void(self.ctx, new[0], "غلط في الصنف")
        self.s.void(self.ctx, order, "العميل لغى الأوردر")          # yesterday's order that was still out: it leaves today's money, and yesterday stays as it was
        board = self.board()
        for key, day, n, voided in (("today", TODAY, 3, 2), ("yesterday", YESTERDAY, 3, 0)):               # three of today's four stand; the order is of yesterday's three
            r = day_review(self.db, self.ctx, day.isoformat())
            self.assertEqual((board[key]["n"], r["sales"]["standing"], r["sales"]["voided_count"], board[key]["net"]), (n, n, voided, r["net_sales"]))
        self.assertEqual((board["today"]["net"], board["yesterday"]["net"]), (20_000, 30_000))


class TestWhatWouldLeaveUnopened(Told):
    def red(self, ctx=None):
        return first_screen.red_unread(self.db, ctx or self.ctx, TODAY)

    def test_the_red_ones_of_the_first_screen_until_he_opens_them(self):
        self.assertEqual(self.red(), [])
        self.short()
        with self.db.transaction():
            for ctx, kind, level, title in ((self.mgr, "discount", "warning", "خصم تجربة"), (self.mgr, "price_change", "error", "ليس من الفلوس"), (self.ctx, "void", "error", "عمله هو")):
                notify.emit(self.db, ctx, kind, level, title)
        self.assertEqual(self.red(), ["عجز في الخزينة 120.00 ج"])
        self.assertEqual(self.red(self.mgr), ["عمله هو"])              # whoever closed it is not told of it, and is told what the owner did
        [line] = [m for m in self.board()["money"] if m["kind"] == "cash_difference"]
        notify.mark_read(self.db, self.ctx, [line["id"]])
        self.assertEqual((self.red(), [m["kind"] for m in self.board()["money"]]), ([], ["discount"]))

    def test_nobody_without_that_screen_is_asked(self):
        self.short()
        for right in ("sales.totals", "cash.see_expected", "notifications.read"):
            self.assertEqual(self.red(replace(self.ctx, permissions=self.ctx.permissions - {right})), [], right)
        self.assertEqual(first_screen.red_unread(self.db, self.ctx, TODAY + timedelta(days=3)), [])          # it left the first screen by itself


SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, shift, shots] = process.argv.slice(1);
""" + LOGIN + r"""
  const errs = []; p.on('pageerror', (e) => errs.push(e.message));
  const go = async (hash, wait) => { await p.goto(base + '/' + hash); await p.reload(); await p.locator(wait).first().waitFor(); };
  const lines = () => p.evaluate(() => [...document.querySelectorAll('#app .notes li a[data-told]')].map((a) => [a.closest('li').innerText.replace(/\s+/g, ' ').trim(), a.getAttribute('href')]));
  const unread = async () => (await (await p.request.get(base + '/api/notifications?unread=1&limit=1')).json()).unread;
  const out = {};
  for (const [name, size] of [['pc', { width: 1366, height: 768 }], ['phone', { width: 390, height: 844 }]]) {
    const o = out[name] = {}; await p.setViewportSize(size);
    await go('#/home', '.glance b'); if (name === 'phone') { await go('#/shift/' + shift, '#shHist tr.sel'); } else {
      o.lines = await lines(); o.unread = await unread();
      const answered = p.waitForResponse((r) => r.url().endsWith('/api/notifications/read'));
      await p.locator('#app .notes li', { hasText: 'عجز' }).locator('a', { hasText: 'افتح' }).click(); await answered; await p.locator('#shHist tr.sel').waitFor();
    }
    await p.waitForTimeout(700);                                        // the parts above the list come after it
    o.hash = await p.evaluate(() => location.hash);
    o.row = await p.evaluate(() => { const r = document.querySelector('#shHist tr.sel'), b = r.getBoundingClientRect(); return [b.top >= 0 && b.bottom <= innerHeight, r.innerText.replace(/\s+/g, ' ')]; });
    o.one = await p.locator('#shHist tr.sel').count();
    if (shots) await p.screenshot({ path: `${shots}/closing-${name}.png` });
    await p.locator('#shHist tr.sel .shHunt').click(); await p.locator('#shHuntOut h3').waitFor(); o.hunt = await p.locator('#shHuntOut h3').innerText();
  }
  await p.setViewportSize({ width: 1366, height: 768 });
  await go('#/home', '.glance b'); out.afterOpening = [(await lines()).map((x) => x[0]), await unread()];
  await go('#/notifications', '#nRead'); const all = p.locator('#nRead');
  await all.click(); out.asked = [await all.innerText(), await p.locator('#toast').innerText(), await unread()];
  if (shots) await p.screenshot({ path: shots + '/asked.png' });
  await all.click(); await p.waitForFunction(() => document.querySelector('#nRead')?.disabled); out.pressedAgain = await unread();
  await go('#/home', '.glance b'); out.afterAll = await lines();
  out.first = (await p.locator('.glance > div').nth(0).innerText()).replace(/\s+/g, ' ');
  await go('#/day-review', '#drOut .totals b'); out.day = (await p.locator('#drOut .totals > div').nth(1).innerText()).replace(/\s+/g, ' ');
  if (shots) await p.screenshot({ path: shots + '/day.png' });
  out.errors = errs; console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestHisDoors(APICase, Told):
    def test_the_shortage_opens_its_closing_and_what_he_opened_is_read(self):
        self.s = Sales(self.db)                                          # the two cases this one stands on give that name to two things
        shift = self.short()
        for _ in range(31):                                              # the shifts after it, all closed right, more than the list shows by itself; and one open now
            CashDrawer(self.db).open(self.mgr, 4_988_000)                # what the closing before it left
            CashDrawer(self.db).close(self.mgr, 4_988_000)
        CashDrawer(self.db).open(self.mgr, 4_988_000)
        it = self.item("Zan Door")
        self.buy(it, 30, 8000)
        self.s.void(replace(self.mgr, permissions=self.mgr.permissions | {"sales.void"}), self.sell(it, 1)["id"], "غلط في الصنف")
        self.sell(it, 1)
        self.s.void(self.ctx, self.order(it), "العميل لغى الأوردر")        # and yesterday's order, cancelled today: in what is cancelled today, and in no number of today's
        o = run_node(self, SCRIPT, "owner", OWNER_PW, shift, "")
        self.assertEqual(o["errors"], [])
        pc, phone = o["pc"], o["phone"]
        self.assertEqual([href for text, href in pc["lines"] if "عجز في الخزينة 120.00" in text], [f"#/shift/{shift}"])
        self.assertEqual(len(pc["lines"]), 2)
        for s in (pc, phone):
            self.assertEqual((s["hash"], s["one"], s["row"][0]), (f"#/shift/{shift}", 1, True), s)
            self.assertRegex(s["row"][1], r"مدير تجربة.*عجز 120\.00")
            self.assertIn("دوّر على الفرق", s["hunt"])
        self.assertEqual((len(o["afterOpening"][0]), o["afterOpening"][1]), (1, pc["unread"] - 1))
        self.assertIn("إلغاء فاتورة", o["afterOpening"][0][0])
        self.assertEqual((o["asked"][0], o["asked"][2]), ("متأكد؟ اضغط مرة أخرى", pc["unread"] - 1))       # asked, and nothing marked yet
        self.assertRegex(o["asked"][1], r"إشعارات عن الفلوس لم تُفتح بعد \(1\): إلغاء فاتورة")
        self.assertEqual((o["pressedAgain"], o["afterAll"]), (0, []))
        self.assertRegex(o["first"], r" 1 فاتورة")
        self.assertRegex(o["day"], r"^عدد الفواتير 1 وملغاة 2$")

    def test_the_closing_that_is_asked_for_is_in_the_list_however_old(self):
        drawer, shift = CashDrawer(self.db), self.short()
        for _ in range(3):
            drawer.open(self.mgr, 4_988_000)
            drawer.close(self.mgr, 4_988_000)
        listed = lambda **more: [r["id"] for r in drawer.recent(self.ctx, 3, **more)]      # noqa: E731
        last = listed()
        self.assertNotIn(shift, last)
        self.assertEqual((listed(closing=shift), listed(closing=last[1]), listed(closing="nothing")), ([*last, shift], last, last))
        _, stranger = self.second_tenant()
        self.assertEqual(CashDrawer(self.db).recent(stranger, closing=shift), [])                                # another pharmacy's is nobody's here

    def test_the_answer_names_them_for_the_owner_only_when_the_list_is_opened(self):
        self.short()
        self.http_login()
        said = self.c.get("/api/notifications?limit=100", headers=H).json()
        self.assertEqual(said["money_red"], ["عجز في الخزينة 120.00 ج"])
        self.assertNotIn("money_red", self.c.get("/api/notifications?unread=1&limit=1", headers=H).json())       # the bell's question of every minute
