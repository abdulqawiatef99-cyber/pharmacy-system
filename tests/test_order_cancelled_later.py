"""An order the courier brings back the next day («العميل لغى الأوردر», owner 04/12) is the one invoice cancelled after its own day.

«مراجعة اليوم», the first screen's net and the closed shift keep it on its day and take it off the day it was cancelled. «الربح», the sales report, the
sale screen's day and the staff's report took it off its own day: yesterday lost money after it had been read, and the first screen set a net of one
rule beside a profit of the other. Invented data only."""
from datetime import timedelta

from app.finance.expenses import profit
from app.reports import first_screen, owner, service as reports
from app.reports.day_review import day_review
from app.reports.owner_summary import day_totals
from app.sales.service import Sales, cancelled_later
from app.core.clock import local_day_bounds
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase
from tests.test_cost_layers import Case
from tests.test_first_screen import NOON, TODAY, YESTERDAY

BEFORE = YESTERDAY - timedelta(days=1)


class Order(Case):
    def order(self, item, units, fee=0, off=0):
        """A delivery order that is still out: `units` at 100.00, less `off`, and the fee."""
        sid = self.s.create(self.ctx)
        self.s.add_line(self.ctx, sid, item, units=units)
        if off:
            self.s.set_invoice_discount(self.ctx, sid, amount=off)
        total = self.s.set_details(self.ctx, sid, {"kind": "delivery", "delivery": {"address": "شارع تجربة", "phone": "0100", "fee": fee}})["total"]
        self.finish(sid, total)
        return sid

    def yesterday(self, *sales):
        with self.db.transaction():
            for sid in sales:
                self.db.execute("UPDATE sales SET completed_at=? WHERE id=?", (NOON, sid))

    def stage(self):
        """Yesterday: 100.00 at the counter and an order of 210.00, its fee and its discount in it. Today: 100.00, and the order comes back. A box costs 80.00."""
        it = self.item("Zan Order")
        self.buy(it, 30, 8000)
        sid = self.order(it, 2, fee=1500, off=500)
        self.yesterday(sid, self.sell(it, 1)["id"])
        self.sell(it, 1)
        return sid

    def read(self, first, last=None):
        """(net, invoices, gross profit) of the days, where each place says them."""
        a, z = first.isoformat(), (last or first).isoformat()
        r, p = reports.sales_report(self.db, self.ctx, a, z), profit(self.db, self.ctx, a, z)
        t, staff = r["totals"], owner.staff_performance(self.db, self.ctx, a, z)["rows"]
        out = {"sales report": (t["total"] - t["returns"], t["n"]), "its days": (sum(d["total"] - d["returns"] for d in r["daily"]), sum(d["n"] for d in r["daily"])),
               "its people": (sum(u["total"] for u in r["by_user"]), sum(u["n"] for u in r["by_user"])), "its hours": (sum(h["total"] for h in r["by_hour"]), sum(h["n"] for h in r["by_hour"])),
               "staff": (sum(x["total"] for x in staff), sum(x["n"] for x in staff)), "profit": (p["revenue"] + p["delivery_fees"], p["invoices"], p["gross_profit"], p["discount"])}
        if last is None:
            s, d = self.s.day_summary(self.ctx, a), day_review(self.db, self.ctx, a)
            out["sale screen"] = (s["total"] - s["returns"], s["n"], int(round(float(s["gross_profit_egp"]) * 100)))
            out["day review"] = (d["net_sales"], d["sales"]["standing"])
        return out


class TestEveryPlaceSaysTheSame(Order):
    def test_yesterday_stays_as_it_was_read_and_today_loses_it(self):
        sid = self.stage()
        was = self.read(YESTERDAY)
        self.s.void(self.ctx, sid, "العميل لغى الأوردر")
        now = self.read(YESTERDAY)
        self.assertEqual(now, was)
        for day, net, n, gross, off in ((YESTERDAY, 31_000, 2, 7_000, 500), (TODAY, -11_000, 1, -3_000, -500)):       # today's own invoice stands: the order takes its money, not its number
            for where, got in self.read(day).items():
                self.assertEqual(got[:2], (net, n), (day, where))
            self.assertEqual(self.read(day)["profit"][2:], (gross, off))
            self.assertEqual(self.read(day)["sale screen"][2], gross)

    def test_the_number_of_a_day_is_never_below_none_nor_less_than_what_stands(self):
        """Yesterday's order comes back before today's first sale: every place said «-1» invoices, and 2 when three stood (the reader of the first screen)."""
        it = self.item("Zan Early")
        self.buy(it, 30, 8000)
        sid = self.order(it, 1)
        self.yesterday(sid, self.sell(it, 1)["id"])
        self.s.void(self.ctx, sid, "العميل لغى الأوردر")
        staff = lambda: [(x["n"], x["lines"]) for x in owner.staff_performance(self.db, self.ctx, TODAY.isoformat(), TODAY.isoformat())["rows"]]         # noqa: E731
        first = lambda: {k: board[k]["n"] for board in [first_screen.board(self.db, self.ctx, TODAY)] for k in ("today", "yesterday")}                 # noqa: E731
        self.assertEqual(({got[:2] for got in self.read(TODAY).values()}, staff(), first()), ({(-10_000, 0)}, [(0, 0)], {"today": 0, "yesterday": 2}))
        rows = reports.sales_report(self.db, self.ctx, YESTERDAY.isoformat(), TODAY.isoformat())["daily"]
        self.assertEqual([(d["n"], d["total"]) for d in rows], [(1, 20_000), (0, -10_000)])
        for _ in range(3):
            self.sell(it, 1)
        self.s.void(self.ctx, self.sell(it, 1)["id"], "غلط في الصنف")                                    # one of today's own, cancelled today
        self.assertEqual(({got[:2] for got in self.read(TODAY).values()}, staff(), first()), ({(20_000, 3)}, [(3, 3)], {"today": 3, "yesterday": 2}))
        self.assertEqual({got[:2] for got in self.read(YESTERDAY, TODAY).values()}, {(40_000, 4)})      # the two days together: four stand
        rows = reports.sales_report(self.db, self.ctx, YESTERDAY.isoformat(), TODAY.isoformat())["daily"]
        self.assertEqual([(d["n"], d["total"]) for d in rows], [(1, 20_000), (3, 20_000)])               # each day's money as it moved, and its own invoices that stand

    def test_a_page_that_was_read_yesterday_says_the_same_to_the_letter(self):
        """Every figure, every person, hour and item of it, not its totals alone."""
        sid, y = self.stage(), YESTERDAY.isoformat()
        pages = lambda: [reports.sales_report(self.db, self.ctx, y, y), profit(self.db, self.ctx, y, y), self.s.day_summary(self.ctx, y),        # noqa: E731
                         owner.staff_performance(self.db, self.ctx, y, y), day_review(self.db, self.ctx, y), day_totals(self.db, self.ctx, YESTERDAY)]
        was = pages()
        self.assertEqual([(i["qty"], i["revenue"], i["profit"]) for i in was[0]["top_items"]], [(3, 29_500, 5_500)])                             # 100.00, and the order without its fee
        self.s.void(self.ctx, sid, "العميل لغى الأوردر")
        self.assertEqual(pages(), was)
        z = TODAY.isoformat()
        self.assertEqual([(i["qty"], i["revenue"]) for i in reports.sales_report(self.db, self.ctx, y, z)["top_items"]], [(2, 20_000)])          # both days read together: it was not sold

    def test_a_line_with_no_recorded_total_keeps_its_money_on_its_day(self):
        """Lines of before the total was recorded: the order's item stood at a loss of its whole cost once the order was cancelled."""
        sid, y = self.stage(), YESTERDAY.isoformat()
        with self.db.transaction():
            self.db.execute("UPDATE sale_lines SET line_total=NULL WHERE sale_id=?", (sid,))
        top = lambda: [(i["qty"], i["revenue"], i["profit"]) for i in reports.sales_report(self.db, self.ctx, y, y)["top_items"]]      # noqa: E731
        was = top()
        self.s.void(self.ctx, sid, "العميل لغى الأوردر")
        self.assertEqual(top(), was)
        self.assertGreater(was[0][1], 0)

    def test_the_day_counts_it_among_what_was_cancelled(self):
        """The owner follows what is cancelled: his bell's line of today and the shift's summary left out an order of yesterday."""
        sid = self.stage()
        self.s.void(self.ctx, sid, "العميل لغى الأوردر")
        for day, n, total in ((YESTERDAY, 0, 0), (TODAY, 1, 21_000)):
            t, s = day_totals(self.db, self.ctx, day), day_review(self.db, self.ctx, day.isoformat())["sales"]
            self.assertEqual((t["voids"], t["voids_total"]), (n, total))
            self.assertEqual((s["voided_count"], s["voided_total"]), (n, total))
        plan = " ".join(r["detail"] for r in self.db.all("EXPLAIN QUERY PLAN SELECT count(*) n, coalesce(sum(total),0) t FROM sales WHERE org_id=? AND branch_id=?"
                                                         " AND status='voided' AND sale_no IS NOT NULL AND voided_at>=? AND voided_at<?", ("o", "b", "x", "y")))
        self.assertIn("ix_sales_voided", plan)

    def test_the_days_add_up_to_the_two_with_no_order_in_them(self):
        sid = self.stage()
        self.s.void(self.ctx, sid, "العميل لغى الأوردر")
        for where, got in self.read(YESTERDAY, TODAY).items():
            self.assertEqual(got[:2], (20_000, 2), where)                         # one sale at the counter each day, and nothing of the order
        self.assertEqual(self.read(YESTERDAY, TODAY)["profit"][2:], (4_000, 0))

    def test_the_page_says_it_only_where_the_order_is_of_an_earlier_day(self):
        sid = self.stage()
        self.s.void(self.ctx, sid, "العميل لغى الأوردر")
        for first, last, said in ((TODAY, TODAY, {"n": 1, "total": 21_000}), (YESTERDAY, YESTERDAY, {"n": 0, "total": 0}), (YESTERDAY, TODAY, {"n": 0, "total": 0})):
            a, z = first.isoformat(), last.isoformat()
            self.assertEqual((profit(self.db, self.ctx, a, z)["cancelled_later"], reports.sales_report(self.db, self.ctx, a, z)["cancelled_later"]), (said, said))
        self.assertEqual(self.s.day_summary(self.ctx, TODAY.isoformat())["cancelled_later"], {"n": 1, "total": 21_000})

    def test_what_is_cancelled_on_its_own_day_is_no_sale_at_all(self):
        it = self.item("Zan Same Day")
        self.buy(it, 30, 8000)
        self.s.void(self.ctx, self.sell(it, 3)["id"], "غلط في الصنف")
        self.s.void(self.ctx, self.order(it, 2), "العميل لغى الأوردر")
        self.sell(it, 1)
        self.assertEqual(cancelled_later(self.db, self.ctx.org_id, self.ctx.branch_id, *local_day_bounds(TODAY)), [])
        for where, got in self.read(TODAY).items():
            self.assertEqual(got[:2], (10_000, 1), where)

    def test_a_box_with_no_cost_is_said_on_the_day_it_was_sold_only(self):
        sid = self.stage()
        with self.db.transaction():
            self.db.execute("UPDATE sale_allocations SET unit_cost=NULL WHERE sale_line_id IN (SELECT id FROM sale_lines WHERE sale_id=?)", (sid,))
        self.s.void(self.ctx, sid, "العميل لغى الأوردر")
        lines = lambda day: (profit(self.db, self.ctx, day.isoformat(), day.isoformat())["unknown_cost_lines"], self.s.day_summary(self.ctx, day.isoformat())["unknown_cost_lines"])    # noqa: E731
        self.assertEqual((lines(YESTERDAY), lines(TODAY)), ((1, 1), (0, 0)))

    def test_another_pharmacy_and_another_branch_have_none_of_it(self):
        sid = self.stage()
        self.s.void(self.ctx, sid, "العميل لغى الأوردر")
        for org, branch in ((self.ctx.org_id, "other"), ("other", self.ctx.branch_id)):
            self.assertEqual(cancelled_later(self.db, org, branch, local_day_bounds(BEFORE)[0], local_day_bounds(TODAY)[1]), [])


SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, shots] = process.argv.slice(1);
""" + LOGIN + r"""
  const errs = [], out = {}; p.on('pageerror', (e) => errs.push(e.message)); await p.setViewportSize({ width: 1366, height: 768 });
  const line = () => p.locator('.late-note').first().innerText(), clean = (s) => s.replace(/\s+/g, ' ').trim();
  await p.goto(base + '/#/profit'); await p.click('#prRange [data-rp="today"]'); await p.locator('#prRep .late-note').waitFor(); out.profit = clean(await line());
  if (shots) await p.screenshot({ path: shots + '/profit.png' });
  await p.goto(base + '/#/reports'); await p.click('#rRange [data-rp="today"]'); await p.locator('#rSalesBox .late-note').waitFor(); out.report = clean(await line());
  if (shots) await p.screenshot({ path: shots + '/report.png' });
  await p.goto(base + '/#/pos'); await p.locator('#posSummary').waitFor({ state: 'attached' }); await p.evaluate(() => document.querySelector('#posSummary').click());
  await p.locator('#posSum .late-note').waitFor(); out.sale = clean(await p.locator('#posSum .late-note').innerText());
  out.errors = errs; console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestOnHisPages(APICase, Order):
    def test_the_three_pages_say_why_today_is_less(self):
        self.s = Sales(self.db)                                          # the two cases this one stands on give that name to two things
        self.s.void(self.ctx, self.stage(), "العميل لغى الأوردر")
        o = run_node(self, SCRIPT, "owner", OWNER_PW, "")
        said = "فواتير توصيل من يوم سابق اتلغت (1): −210.00 ج"
        self.assertEqual((o["errors"], o["profit"], o["report"], o["sale"]), ([], said, said, said))
