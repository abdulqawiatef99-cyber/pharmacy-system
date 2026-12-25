"""What the owner is not shown (the tester's day as the owner, 23/12/2026): who sold an odd invoice, the same hour of last week, a purchase that waits, one
line of the bell for forty, the last day to ask a supplier; and a new screen that opened at the foot of the one before it. Invented data only."""
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

from app.core import accounts, clock, daily, notify
from app.core.clock import local_today
from app.procurement import expired_returns as er
from app.reports import service as reports
from app.sales.service import Sales
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import run_node
from tests.test_api import APICase
from tests.test_cost_layers import Case

TODAY = local_today()
SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, sale] = process.argv.slice(1);
  const b = await chromium.launch(), out = {}, ctx = await b.newContext({ viewport: { width: 1366, height: 700 } }), p = await ctx.newPage();
  await p.goto(base + '/'); await p.waitForSelector('#loginForm');
  await p.evaluate(async ([u, w]) => { await fetch('/api/auth/login', { method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ username: u, password: w }) });
    const { organization, user } = await (await fetch('/api/me')).json(); localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); }, [user, pw]);
  const y = () => p.evaluate(() => Math.round(scrollY));
  // from the foot of the bell to an invoice: at its top, with who sold it; and back where he was
  await p.goto(base + '/#/notifications'); await p.reload(); await p.waitForSelector(`.notes a[href="#/sales/${sale}"]`);
  await p.evaluate((s) => document.querySelector(`.notes a[href="#/sales/${s}"]`).scrollIntoView({ block: 'center' }), sale); out.bell = await y();
  await p.click(`.notes a[href="#/sales/${sale}"]`); await p.waitForSelector('[data-sold]'); await p.waitForTimeout(250); out.sale = await y();
  out.sold = await p.evaluate(() => document.querySelector('[data-sold]').innerText);
  out.unit = await p.evaluate(() => document.querySelector('[data-ret]').closest('td').innerText.trim());      // a return is counted in a unit that is named
  // (the pointer stands on that very link again, and a link under the pointer shows no address: the row is looked for by its words)
  await p.goBack(); await p.waitForFunction(() => /خصم تجربة/.test(document.querySelector('#app .notes')?.innerText || '')); await p.waitForTimeout(500); out.back = await y();
  // a line of the first screen that speaks of the expiry stands on its heading, under the bar and not behind it
  await p.goto(base + '/#/home'); await p.waitForSelector('[data-to-expiry]'); await p.click('[data-to-expiry]'); await p.waitForSelector('#rExpBox h2'); await p.waitForTimeout(700);
  out.expiry = await p.evaluate(() => { const h = document.querySelector('#rExpBox h2').getBoundingClientRect(), at = document.elementFromPoint(h.right - 20, h.top + h.height / 2); return [h.top > 0 && h.bottom < innerHeight, !!at?.closest('#rExpBox')]; });
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


class Owner(Case):
    def lines(self, ctx=None):
        return [a["text"] for a in reports.home(self.db, ctx or self.ctx)["alerts"]]


class TestTheFirstScreen(Owner):
    def test_last_week_is_counted_to_the_same_hour(self):
        it = self.item("Zan Hours")
        self.buy(it, 9, 8000)
        week = datetime.now(timezone.utc) - timedelta(days=7)
        before, after = self.sell(it, 1)["id"], self.sell(it, 2)["id"]
        with self.db.transaction():
            for sid, at in ((before, week - timedelta(seconds=30)), (after, week + timedelta(seconds=30))):
                self.db.execute("UPDATE sales SET completed_at=? WHERE id=?", (at.strftime("%Y-%m-%dT%H:%M:%S.%f")[:23] + "Z", sid))
        with patch.object(reports, "local_day_bounds", return_value=("2000-01-01T00:00:00.000Z", "2999-01-01T00:00:00.000Z")):      # whatever hour the test runs at
            self.assertEqual(reports.home(self.db, self.ctx)["sales_week_ago"], 10000)

    def test_the_same_hour_over_a_change_of_the_hour(self):
        """Codex on 975: seven days taken off in UTC are an hour off the pharmacy's clock in the week after the clocks change."""
        class Evening(datetime):
            at = None

            @classmethod
            def now(cls, tz=None):
                return cls.at.astimezone(tz)
        if clock.pharmacy_tz() is None:
            self.skipTest("no time zone by name on this machine")
        for at, day, same in ((datetime(2026, 4, 26, 15, tzinfo=timezone.utc), date(2026, 4, 19), "2026-04-19T16:00:00.000Z"),          # 18:00 on both
                              (datetime(2026, 11, 1, 16, tzinfo=timezone.utc), date(2026, 10, 25), "2026-10-25T15:00:00.000Z"),
                              (datetime(2026, 12, 20, 16, tzinfo=timezone.utc), date(2026, 12, 13), "2026-12-13T16:00:00.000Z")):
            Evening.at = at
            with patch.object(clock, "datetime", Evening):
                self.assertEqual(clock.same_time_on(day), same)

    def test_a_purchase_that_waits_for_his_word_is_said(self):
        it = self.item("Zan Waits")
        said = "فاتورة شراء لم تُعتمد بعد"
        def draft(lines=1):
            i = self.p.create_manual(self.ctx, supplier_id=self.sup)
            if lines:
                self.p.add_line(self.ctx, i, {"item_id": it, "qty": 1, "public_price": 10000, "unit_net_price": 8000, "line_total": 8000}, self.p.get(self.ctx, i)["invoice"]["version"])
            return i
        mine, empty, old, his = draft(), draft(0), draft(), draft()
        self.assertFalse([t for t in self.lines() if said in t], "what he is typing today is not a news")
        with self.db.transaction():
            self.db.execute("UPDATE purchase_invoices SET created_at='2020-01-01T08:00:00.000Z' WHERE id IN (?,?)", (old, empty))
            self.db.execute("UPDATE purchase_invoices SET created_by='helper' WHERE id=?", (his,))
        self.assertEqual([t for t in self.lines() if said in t], ["2 فاتورة شراء لم تُعتمد بعد: أصنافها لا تُباع"])
        self.assertFalse([t for t in self.lines(replace(self.ctx, permissions=self.ctx.permissions - {"purchases.approve"})) if said in t])
        self.assertTrue(mine)

    def test_an_invoice_says_who_sold_it_and_at_which_drawer(self):
        it = self.item("Zan Who")
        self.buy(it, 2, 8000)
        accounts.add_user(self.db, self.ctx, username="helper", full_name="سارة تجربة", password="Helper-Pass-2026", role_code="pharmacist")
        low = accounts.resolve_session(self.db, accounts.login(self.db, "helper", "Helper-Pass-2026")["token"])
        sid = self.s.create(low)
        self.assertNotIn("sold_by", self.s.get(low, sid))
        self.s.add_line(low, sid, it, packs=1)
        self.s.complete(low, sid, paid_cash=10000)
        got = self.s.get(self.ctx, sid)
        self.assertEqual(got["sold_by"], "سارة تجربة")
        self.assertEqual(got["sold_at"], self.db.one("SELECT name FROM registers WHERE org_id=? AND id=1", (self.ctx.org_id,))["name"])


class TestTheBell(Owner):
    def told(self, kind):
        return [n for n in notify.listing(self.db, self.ctx)["items"] if n["kind"] == kind]

    def fast(self, *names):
        old = (TODAY - timedelta(days=35)).isoformat() + "T10:00:00.000Z"
        for n, name in enumerate(names):
            it = self.item(name)
            self.buy(it, 40 - 5 * n, 8000)
            first = self.sell(it, 1)["id"]
            with self.db.transaction():
                self.db.execute("UPDATE sales SET completed_at=? WHERE id=?", (old, first))
            self.sell(it, 6)

    def test_three_stand_apart_and_four_are_one_line_with_every_name(self):
        self.fast("Zan Alpha", "Vex Beta", "Qor Gamma")
        self.assertEqual(daily.run(self.db, TODAY), 3)
        self.assertEqual({n["entity_type"] for n in self.told("sales_spike")}, {"item"})
        self.assertEqual(daily.run(self.db, TODAY + timedelta(days=1)), 0)

    def test_four_are_one_line(self):
        self.fast("Zan Alpha", "Vex Beta", "Qor Gamma", "Lum Delta")
        self.assertEqual(daily.run(self.db, TODAY), 1)
        [n] = self.told("sales_spike")
        self.assertEqual(n["title"], "4 صنف زاد بيعهم كثيرًا عن المعتاد")
        self.assertEqual([w.split(" (")[0] for w in n["body"].split(": ", 1)[1].split("، ")], ["Lum Delta", "Qor Gamma", "Vex Beta", "Zan Alpha"], "the one that runs out first is first")
        self.assertEqual(daily.run(self.db, TODAY + timedelta(days=1)), 0, "told once a week, as one by one")

    def test_more_names_than_a_notice_holds_go_on_a_second_one(self):
        """Codex on 975: what was over 500 letters was cut, and every item of it was kept silent for a week."""
        names = [f"Zan {w} Forte 500mg 30 film coated tablets" for w in ("Alpha", "Beta", "Gamma", "Delta", "Sigma")]
        self.fast(*names)
        with patch.object(notify, "BODY", 190):
            self.assertEqual(daily.run(self.db, TODAY), 2)
        got = sorted(self.told("sales_spike"), key=lambda n: n["title"])
        self.assertEqual([n["title"] for n in got], ["5 صنف زاد بيعهم كثيرًا عن المعتاد (1 من 2)", "5 صنف زاد بيعهم كثيرًا عن المعتاد (2 من 2)"])
        self.assertEqual([len([w for w in names if w in n["body"]]) for n in got], [3, 2])
        self.assertTrue(got[0]["body"].startswith("الأقرب للنفاد أولًا: ") and names[-1] in got[0]["body"], got[0]["body"])

    def test_the_last_day_to_ask_the_supplier(self):
        it = self.item("Zan Ended")
        self.buy(it, 2, 8000)
        day = TODAY - timedelta(days=3)
        with self.db.transaction():
            self.db.execute("UPDATE batches SET expiry_date=?, expiry_precision='day' WHERE item_id=?", (day.isoformat(), it))
        with patch.dict(er.RULES, starts="2020-01-01"):
            self.assertEqual(er.to_ask(self.db, self.ctx.org_id, TODAY), (1, (day + timedelta(days=15)).isoformat()))
            self.assertEqual(er.to_ask(self.db, self.ctx.org_id, day + timedelta(days=16)), (0, None))
            self.assertEqual(er.to_ask(self.db, "other", TODAY), (0, None))
            daily.run(self.db, TODAY)
            [closed] = self.told("expired_stock")
            self.assertEqual((closed["entity_type"], closed["entity_id"]), ("report", "expiry"), "closed: as it was")
            er.set_enabled(self.db, self.ctx, True)
            daily.run(self.db, TODAY + timedelta(days=7))
            [n] = [n for n in self.told("expired_stock") if n["id"] != closed["id"]]      # not the greatest id: two of one millisecond stand in any order
            self.assertEqual((n["entity_type"], n["entity_id"]), ("screen", "expired-returns"))
            due = day + timedelta(days=15)
            self.assertIn(f"1 منها لم تُطلب من المورد بعد، وآخر يوم لأقربها {due:%d/%m/%Y}", n["body"])
            [w] = er.board(self.db, self.ctx)["waiting"]
            put = lambda n: er.set_aside(self.db, self.ctx, [{"batch_id": w["batch_id"], "qty_base": n, "line_id": w["line_id"], "box_batch": "MK1"}])      # noqa: E731
            put(1)
            self.assertEqual(er.to_ask(self.db, self.ctx.org_id, TODAY), (1, due.isoformat()), "the other one still waits (Codex on 975)")
            put(1)
            self.assertEqual(er.to_ask(self.db, self.ctx.org_id, TODAY), (0, None), "it is in the register: nothing to remind of")
        with patch.dict(er.RULES, starts=(day + timedelta(days=16)).isoformat()):
            self.assertEqual(er.to_ask(self.db, self.ctx.org_id, TODAY)[0], 0, "older than the decision")


@needs_browser
class TestANewScreenOpensAtItsTop(APICase, Case):
    def test_from_the_foot_of_the_bell_and_back(self):
        it = self.item("Zan Bell")
        self.buy(it, 5, 8000)
        sales = Sales(self.db)
        sale = sales.create(self.ctx)
        sales.add_line(self.ctx, sale, it, packs=1)
        sales.complete(self.ctx, sale, paid_cash=10000)
        with self.db.transaction():
            notify.emit(self.db, self.ctx, "discount", "warning", "خصم تجربة", "سطر", "sale", sale)
            for n in range(60):
                notify.emit(self.db, self.ctx, "price_change", "info", f"سطر تجربة {n}", "كلام", "item", it)
            self.db.execute("UPDATE batches SET expiry_date=?, expiry_precision='day' WHERE item_id=?", ((TODAY - timedelta(days=3)).isoformat(), it))
        o = run_node(self, SCRIPT, "owner", OWNER_PW, sale)
        self.assertGreater(o["bell"], 1000)
        self.assertEqual(o["sale"], 0)
        self.assertAlmostEqual(o["back"], o["bell"], delta=60, msg=o)
        self.assertRegex(o["sold"], r"\d\d/\d\d/\d{4}.* · .+ · .+")
        self.assertEqual((o["expiry"], o["unit"]), ([True, True], "من 1 وحدة"))
