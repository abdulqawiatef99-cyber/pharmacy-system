"""The owner's first screen (his tester's day, 23/12/2026): what today earned until now, what happened yesterday, what the drawer holds and with whom, and
what waits for his word, the money first. Every figure is the one its own page shows. Invented data only."""
import subprocess
import unittest
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from app.catalog import service as cat
from app.core import notify, people
from app.core.clock import local_day_bounds, local_today, same_time_on
from app.finance.expenses import profit
from app.reports import first_screen, owner, service as reports
from app.reports.day_review import day_review, net_between
from app.sales.cash import CashDrawer
from app.sales.service import Sales
from tests.helpers import OWNER_PW, needs_browser, needs_node
from tests.pos_browser import run_node
from tests.test_api import APICase
from tests.test_cost_layers import Case

ROOT = Path(__file__).resolve().parents[1]
TODAY = local_today()
YESTERDAY = TODAY - timedelta(days=1)
NOON = (datetime.fromisoformat(local_day_bounds(YESTERDAY)[0].replace("Z", "+00:00")) + timedelta(hours=12)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
PW = "Staff-Pass-2026"


class First(Case):
    def yesterday(self, table, row, column):
        with self.db.transaction():
            self.db.execute(f"UPDATE {table} SET {column}=? WHERE id=?", (NOON, row))

    def board(self, ctx=None):
        return first_screen.board(self.db, ctx or self.ctx, TODAY)

    def stage(self):
        """Yesterday: two sales, 400.00. Today: 200.00, of which 100.00 of a sale came back, and a sale that was voided."""
        it = self.item("Zan Glance")
        self.buy(it, 30, 8000)
        for units in (1, 3):
            self.yesterday("sales", self.sell(it, units)["id"], "completed_at")
        sale = self.sell(it, 2)
        line = sale["lines"][0]["id"]
        self.s.return_items(self.ctx, sale["id"], {line: 1}, refund_method="cash", reason="رجعه العميل")
        self.s.void(self.ctx, self.sell(it, 5)["id"], "غلط في الصنف")
        return it


class TestTheFigures(First):
    def test_each_is_the_one_its_own_page_shows(self):
        self.stage()
        f = self.board()
        for key, day in (("today", TODAY), ("yesterday", YESTERDAY)):
            iso = day.isoformat()
            self.assertEqual((f[key]["day"], f[key]["net"], f[key]["profit"]),
                             (iso, day_review(self.db, self.ctx, iso)["net_sales"], profit(self.db, self.ctx, iso, iso)["gross_profit"]))
        self.assertEqual([(f[k]["net"], f[k]["n"], f[k]["profit"], f[k]["no_cost"]) for k in ("today", "yesterday")], [(10000, 1, 2000, 0), (40000, 2, 8000, 0)])

    def test_last_week_beside_today_is_the_net_too(self):
        """Codex on 976: a day of 200 with 100 of it returned stood at 100 beside «▲ 100%» of a week-old 100."""
        self.stage()
        for day in (TODAY, YESTERDAY):
            self.assertEqual(net_between(self.db, self.ctx.org_id, self.ctx.branch_id, *local_day_bounds(day)), day_review(self.db, self.ctx, day.isoformat())["net_sales"])
        week = datetime.fromisoformat(same_time_on(TODAY - timedelta(days=7)).replace("Z", "+00:00"))
        stamp = lambda minutes: (week + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%S.%f")[:23] + "Z"      # noqa: E731
        with self.db.transaction():                                  # the whole of today moved to last week: the sale and its return before this hour, the void after it
            self.db.execute("UPDATE sales SET completed_at=? WHERE completed_at>=?", (stamp(-2), local_day_bounds(TODAY)[0]))
            self.db.execute("UPDATE sales SET voided_at=? WHERE voided_at IS NOT NULL", (stamp(2),))
            self.db.execute("UPDATE sale_returns SET created_at=?", (stamp(-1),))
        with patch("app.reports.first_screen.local_day_bounds", return_value=("2000-01-01T00:00:00.000Z", "2999-01-01T00:00:00.000Z")):      # whatever hour the test runs at
            got = first_screen._week_ago(self.db, self.ctx, TODAY)
        self.assertEqual(got, 20000 - 10000 + 50000)                 # the 200 less the 100 that came back, and the sale that was voided after this hour

    def test_the_drawer_now_and_with_whom(self):
        self.stage()
        [d] = self.board()["drawers"]
        self.assertEqual((d["cash"], d["who"], bool(d["register"])), (CashDrawer(self.db).summary(self.ctx)["expected_cash"], self.name(self.ctx), True))
        CashDrawer(self.db).close(self.ctx, d["cash"], "تمام")
        self.assertEqual(self.board()["drawers"], [])

    def name(self, ctx):
        return self.db.one("SELECT full_name FROM users WHERE id=?", (ctx.user_id,))["full_name"]

    def test_yesterdays_closing_with_who_closed_it(self):
        shift = self.open_shift_id()
        held = CashDrawer(self.db).summary(self.ctx)["expected_cash"]
        CashDrawer(self.db).close(self.ctx, held - 8500, "ناقص ومش عارف فين")
        self.assertEqual(self.board()["yesterday"]["closings"], [])
        self.yesterday("cash_shifts", shift, "opened_at")
        [c] = self.board()["yesterday"]["closings"]                 # a shift belongs to the day it was opened, as in the day's review
        self.assertEqual((c["difference"], c["by"]), (-8500, self.name(self.ctx)))

    def test_only_for_whoever_may_see_the_day_and_the_drawer(self):
        self.stage()
        people.add_user(self.db, self.ctx, username="asst1", full_name="مساعد تجربة", password=PW, role_code="assistant")
        self.assertIsNone(reports.home(self.db, self.login("asst1", PW))["first"])
        for right in ("sales.totals", "cash.see_expected"):
            self.assertIsNone(self.board(replace(self.ctx, permissions=self.ctx.permissions - {right})))
        f = self.board(replace(self.ctx, permissions=self.ctx.permissions - {"costs.read"}))
        self.assertEqual(("profit" in f["today"], "no_cost" in f["yesterday"], f["yesterday"]["net"]), (False, False, 40000))
        self.assertEqual(self.board(replace(self.ctx, permissions=self.ctx.permissions - {"notifications.read"}))["money"], [])

    def test_the_prices_that_changed_today(self):
        a, b = self.item("Zan Price A"), self.item("Zan Price B")
        for it, price in ((a, 11000), (a, 12000), (b, 9000)):
            cat.update_item(self.db, self.ctx, it, {"public_price": price})
        self.assertEqual((self.board()["prices"], owner.price_changes(self.db, self.ctx, TODAY.isoformat(), TODAY.isoformat())["totals"]["items"]), (2, 2))


class TestWhatWaits(First):
    def setUp(self):
        super().setUp()
        people.add_user(self.db, self.ctx, username="asst1", full_name="مساعد تجربة", password=PW, role_code="assistant")
        self.asst = self.login("asst1", PW)

    def tell(self, kind, title, *, ctx=None, level="warning", entity=(None, None), ago=0):
        with self.db.transaction():
            n = notify.emit(self.db, ctx or self.asst, kind, level, title, "تفاصيل", *entity)
        return n

    def money(self):
        return [(m["kind"], m["text"], m["more"]) for m in self.board()["money"]]

    def test_one_line_for_each_kind_and_the_gravest_first(self):
        it = self.item("Zan Notice")
        self.buy(it, 30, 8000)
        small, large = self.discounted(it, 500), self.discounted(it, 1500)           # their own notices are his own doing: not told back to him
        self.tell("discount", "خصم كبير", entity=("sale", large["id"]))
        self.tell("discount", "خصم صغير", entity=("sale", small["id"]))
        self.tell("return", "مرتجع قديم")
        self.tell("return", "مرتجع جديد")
        self.tell("cash_difference", "عجز تجربة", level="error", entity=("cash_shift", self.open_shift_id()))
        self.tell("price_change", "ليس فلوسًا في الخزينة")
        self.assertEqual(self.money(), [("cash_difference", "عجز تجربة", 0), ("discount", "خصم كبير", 1), ("return", "مرتجع جديد", 1)])
        [first, *_] = self.board()["money"]
        self.assertEqual((first["who"], first["level"], first["entity_type"], "discount_total" in first), ("مساعد تجربة", "error", "cash_shift", False))

    def discounted(self, it, amount):
        sid = self.s.create(self.ctx)
        self.s.add_line(self.ctx, sid, it, units=1)
        self.s.set_invoice_discount(self.ctx, sid, amount=amount)
        return self.finish(sid, 10000 - amount)

    def test_not_what_he_did_himself_nor_read_nor_older_than_three_days(self):
        self.tell("void", "إلغاء عمله المالك", ctx=self.ctx)
        self.assertEqual(self.money(), [])
        old = self.tell("void", "إلغاء قديم")
        self.assertEqual(self.money(), [("void", "إلغاء قديم", 0)])
        notify.mark_read(self.db, self.ctx, [old])
        self.assertEqual(self.money(), [])
        self.tell("void", "إلغاء اليوم")
        self.assertEqual(self.money(), [("void", "إلغاء اليوم", 0)])
        self.assertEqual(first_screen.board(self.db, self.ctx, TODAY + timedelta(days=2))["money"][0]["text"], "إلغاء اليوم")
        self.assertEqual(first_screen.board(self.db, self.ctx, TODAY + timedelta(days=3))["money"], [])

    def test_another_branch_and_another_pharmacy_say_nothing_here(self):
        self.tell("void", "إلغاء هنا")
        self.assertEqual(first_screen.board(self.db, replace(self.ctx, branch_id="other"), TODAY)["money"], [])
        self.assertEqual(first_screen.board(self.db, replace(self.ctx, org_id="other"), TODAY)["money"], [])

    def test_what_is_only_good_to_know_is_marked(self):
        it = self.item("Zan Old")
        self.buy(it, 2, 8000)
        with self.db.transaction():
            self.db.execute("UPDATE batches SET expiry_date=?, expiry_precision='day' WHERE item_id=?", ((TODAY - timedelta(days=3)).isoformat(), it))
        CashDrawer(self.db).close(self.ctx, CashDrawer(self.db).summary(self.ctx)["expected_cash"], "تمام")
        got = {a["text"].split(" — ")[0]: bool(a.get("know")) for a in reports.home(self.db, self.ctx)["alerts"]}
        self.assertEqual(got, {"لا يوجد شيفت مفتوح": False, "1 تشغيلة انتهت صلاحيتها وبها رصيد": True})


@needs_node
class TestTheNameOfYesterday(unittest.TestCase):
    def test_every_day_of_the_week_has_its_english(self):
        """The dictionary may arrive after the screen is drawn: what stands on it is translated then, the day's name with it."""
        names = subprocess.run(["node", "-e", 'console.log([..."0123456"].map((i) => new Intl.DateTimeFormat("ar-EG-u-nu-latn", { timeZone: "UTC", weekday: "long" })'
                                '.format(new Date(Date.UTC(2026, 11, 20 + +i)))).join(","))'], capture_output=True, text=True, encoding="utf-8", check=True).stdout.strip().split(",")
        words = (ROOT / "app" / "web" / "i18n-en.js").read_text(encoding="utf-8")
        self.assertEqual([n for n in names if f'"{n}": "' not in words], [])
        self.assertEqual(len(set(names)), 7)


SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1), b = await chromium.launch(), out = {};
  for (const [name, size, more] of [['pc', { width: 1366, height: 768 }, {}], ['phone', { width: 390, height: 844 }, { hasTouch: true, isMobile: true }]]) {
    const ctx = await b.newContext({ viewport: size, ...more }), p = await ctx.newPage(), o = out[name] = {}, errs = o.errors = []; p.on('pageerror', (e) => errs.push(e.message));
    await p.goto(base + '/'); await p.waitForSelector('#loginForm');
    await p.evaluate(async ([u, w]) => { await fetch('/api/auth/login', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' },
      body: JSON.stringify({ username: u, password: w }) }); const { organization, user } = await (await fetch('/api/me')).json();
      localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); }, [user, pw]);
    const home = async () => { await p.goto(base + '/#/home'); await p.waitForSelector('.glance b'); await p.waitForTimeout(150); };
    await home(); await p.reload(); await home();
    const box = (n) => p.evaluate((k) => document.querySelectorAll('.glance > div')[k].innerText.replace(/\s+/g, ' ').trim(), n);
    o.boxes = [await box(0), await box(1), await box(2)];
    o.seen = await p.evaluate(() => [...document.querySelectorAll('.glance > div')].slice(0, 3).every((d) => d.getBoundingClientRect().bottom < innerHeight - 40)
      && document.documentElement.scrollWidth <= innerWidth);
    o.sale = await p.evaluate(() => { const r = document.querySelector('#app .quick a[href="#/pos"]').getBoundingClientRect(); return r.bottom < innerHeight - 40; });
    if (name === 'pc') { await p.click('.glance > div:nth-child(1) .peek'); await p.click('.glance > div:nth-child(2) .peek'); o.pressed = [await box(0), await box(1), await p.evaluate(() => location.hash)]; }
    o.waits = await p.evaluate(() => [...document.querySelectorAll('#app .notes li')].map((l) => l.innerText.replace(/\s+/g, ' ').trim()));
    o.know = await p.evaluate(() => document.querySelector('#app .know').innerText.replace(/\s+/g, ' ').trim());
    if (name === 'pc') {                    // last week's net was 50; one drawer of yesterday was closed right and another is still open
      await p.route('**/api/home', async (r) => { const a = await r.fetch(), h = await a.json(); h.first.week_ago = 5000; h.first.yesterday.closings = [{ difference: 0, by: 'مي', register: 'خزينة 2' }];
        h.first.drawers[0].opened_at = `${h.first.yesterday.day}T10:00:00.000Z`; return r.fulfill({ response: a, json: h }); });
      await p.reload(); await home(); o.odd = [await box(0), await box(2)]; await p.unroute('**/api/home'); await p.reload(); await home();
    }
    o.order = await p.evaluate(() => [...document.querySelectorAll('#app > section')].map((s) => s.querySelector('h1') ? 'doors' : s.matches('.glance') ? 'figures' : 'waits'));
    // the box is the door of its page, and the page says the same figure
    await p.mouse.click(...await p.evaluate(() => { const r = document.querySelectorAll('.glance > div')[2].querySelector('b').getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }));
    await p.waitForSelector('#drOut .totals b'); o.day = await p.evaluate(() => [location.hash, document.querySelector('#drOut .totals b').innerText, document.querySelector('#drDay').value]);
    await home(); await p.click('#app .know a[href="#/owner-reports/prices"]'); await p.waitForSelector('#orBox tbody tr');
    o.prices = await p.evaluate(() => [document.querySelector('[data-or].on').dataset.or, document.querySelector('#orRange [data-rp].on').dataset.rp, document.querySelectorAll('#orBox tbody tr').length]);
    await ctx.close();
  }
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestHisScreen(APICase, First):
    def test_the_money_on_the_first_look_and_hidden_at_the_counter_until_a_press(self):
        settings, self.s = self.s, Sales(self.db)           # the two cases this one stands on give that name to two things
        cat.update_item(self.db, self.ctx, self.stage(), {"public_price": 12000})
        self.s = settings
        people.add_user(self.db, self.ctx, username="asst1", full_name="مساعد تجربة", password=PW, role_code="assistant")
        by = replace(self.ctx, user_id=self.db.one("SELECT id FROM users WHERE username='asst1'")["id"])
        with self.db.transaction():
            for title in ("إلغاء أول", "إلغاء تاني"):
                notify.emit(self.db, by, "void", "error", title, "تفاصيل")
        held = f"{CashDrawer(self.db).summary(self.ctx)['expected_cash'] / 100:,.2f}"
        o = run_node(self, SCRIPT, "owner", OWNER_PW)
        pc, phone = o["pc"], o["phone"]
        self.assertEqual((pc["errors"], phone["errors"]), ([], []))
        self.assertRegex(pc["boxes"][0], r"^اليوم لحد .+ 100\.00 1 فاتورة مجمل الربح اضغط$")
        self.assertRegex(pc["boxes"][1], r"^الخزينة الآن اضغط .+ من .+$")
        self.assertNotIn(held, pc["boxes"][1])
        self.assertIn("20.00", pc["pressed"][0])
        self.assertIn(held, pc["pressed"][1])
        self.assertEqual(pc["pressed"][2], "#/home")                          # the press shows the figure and opens nothing
        self.assertTrue(pc["sale"], "at the counter the door to the sale is in sight")
        self.assertIn("▲ 100% عن نفس الوقت", pc["odd"][0])                    # 100.00 net beside 50.00 net, though 200.00 was sold (Codex on 976)
        self.assertRegex(pc["odd"][1], r"⚠ الشيفت لم يُغلق بعد · .+$")
        self.assertNotIn("مطابقة", pc["odd"][1])
        self.assertRegex(phone["boxes"][0], r"100\.00 1 فاتورة مجمل الربح 20\.00$")
        self.assertIn(held, phone["boxes"][1])
        for s in (pc, phone):
            self.assertRegex(s["boxes"][2], r"^أمس \(.+\) 400\.00 2 فاتورة مجمل الربح (اضغط|80\.00)$")
            self.assertTrue(s["seen"])
            self.assertEqual(s["order"], ["figures", "waits", "doors"])
            self.assertRegex(s["waits"][0], r"^. إلغاء تاني · مساعد تجربة · .+ · 1 من النوع نفسه افتح$")
            self.assertIn("1 صنف تغيّر سعره اليوم", s["know"])
            self.assertEqual(s["day"], [f"#/day-review/{YESTERDAY.isoformat()}", "400.00", f"{YESTERDAY:%d/%m/%Y}"])
            self.assertEqual(s["prices"], ["prices", "today", 1])
