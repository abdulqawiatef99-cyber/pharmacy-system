"""#146: a return counts on the day it was made, in «الربح» too.

The sales page, the sales report and the day's review have counted it so since #498; the profit report still took it off
the day of its invoice. The same day had two gross profits, and a month the owner had read lost money when something of
it came back after it ended. Invented figures."""
from datetime import date, timedelta

from app.sales import rounding
from app.sales.service import local_day_bounds
from tests.test_owner_plan_priority_1_2 import PlanCase

ADDS_UP = ("invoices", "sales", "discount", "returns", "revenue", "delivery_fees", "cost", "gross_profit", "cash_rounding",
           "net_profit", "unknown_cost_lines")


class TestTheProfitOfADayWithAReturn(PlanCase):
    def setUp(self):
        super().setUp()
        self.before = (date.fromisoformat(self.today) - timedelta(days=1)).isoformat()
        rounding.set_step(self.db, self.ctx, 50)
        self.call("POST", "/api/cash/open", 201, json={"opening_cash": 50000})

    def profit(self, since, until=None):
        return self.call("GET", f"/api/reports/profit?from={since}&to={until or since}")

    def yesterdays(self, **line):
        """An invoice of yesterday: 20.00 less 10 piasters, taken as 20.00, that cost 15.00."""
        sid = self.draft()
        d = self.line(sid, self.pan, units=1)
        self.call("PATCH", f"/api/sales/{sid}/lines/{d['lines'][0]['id']}", json={"discount_amount": 10})
        sale = self.complete(sid, [{"method": "cash", "amount": 2000}])
        with self.db.transaction():
            self.db.execute("UPDATE sales SET completed_at=? WHERE id=?", (local_day_bounds(date.fromisoformat(self.before))[0], sid))
        return sale

    def give_back(self, sale):
        self.call("POST", f"/api/sales/{sale['id']}/return",
                  json={"lines": {sale["lines"][0]["id"]: 1}, "refund_method": "cash", "reason": "اختبار"})

    def test_yesterday_stays_as_it_was_read_and_today_agrees_with_the_sales_page(self):
        sale = self.yesterdays()
        read = self.profit(self.before)
        self.assertEqual((read["revenue"], read["cost"], read["gross_profit"], read["cash_rounding"]), (1990, 1500, 490, 10))
        self.sell(self.box, packs=1)                                                      # 100.00 that cost 75.00
        self.give_back(sale)
        self.assertEqual(self.profit(self.before), read)
        now, page = self.profit(self.today), self.call("GET", "/api/sales/summary")
        self.assertEqual((now["returns"], now["revenue"], now["cost"], now["gross_profit"], now["cash_rounding"]),
                         (1990, 8010, 6000, 2010, -10))
        self.assertEqual((page["returns"], page["cost_egp"], page["gross_profit_egp"]), (1990, "60.00", "20.10"))
        both = self.profit(self.before, self.today)
        self.assertEqual({k: both[k] for k in ADDS_UP}, {k: read[k] + now[k] for k in ADDS_UP})

    def test_a_day_with_only_a_return_is_below_zero_and_has_no_percentage(self):
        self.give_back(self.yesterdays())
        now = self.profit(self.today)
        self.assertEqual((now["revenue"], now["cost"], now["gross_profit"], now["net_profit"]), (-1990, -1500, -490, -490))
        self.assertIsNone(now["gross_margin_pct"])

    def test_the_part_that_came_back_the_same_day_and_the_part_after_it(self):
        """Three strips of 33.33 that cost 25.00 each, one back the same day and one the day after."""
        sale = self.sell(self.box, packs=1)
        line = sale["lines"][0]["id"]
        back = lambda: self.call("POST", f"/api/sales/{sale['id']}/return",      # noqa: E731
                                 json={"lines": {line: 1}, "refund_method": "cash", "reason": "اختبار"})
        back()
        with self.db.transaction():
            at = local_day_bounds(date.fromisoformat(self.before))[0]
            self.db.execute("UPDATE sales SET completed_at=? WHERE id=?", (at, sale["id"]))
            self.db.execute("UPDATE sale_returns SET created_at=?", (at,))
        read = self.profit(self.before)
        self.assertEqual((read["sales"], read["cost"]), (10000, 5000))
        back()
        self.assertEqual(self.profit(self.before), read)
        self.assertEqual(self.profit(self.today)["cost"], -2500)

    def test_goods_with_no_cost_that_came_back_are_still_said(self):
        sale = self.yesterdays()
        with self.db.transaction():
            self.db.execute("UPDATE sale_allocations SET unit_cost=NULL")
        self.assertEqual(self.profit(self.before)["unknown_cost_lines"], 1)
        self.give_back(sale)
        self.assertEqual((self.profit(self.before)["unknown_cost_lines"], self.profit(self.today)["unknown_cost_lines"]), (1, 1))
