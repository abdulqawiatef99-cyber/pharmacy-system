"""What comes back of the old program's invoices, in the reports of the day it came back.

The shift counted it, for the money left the drawer. The day's review, the sale screen, the sales report, «الربح»,
«المرتجعات», the staff's report, the check before the close and the owner's summary of the shift read `sale_returns` only,
where such a return is not written, and said that nothing came back. Every name and figure here is invented."""
from dataclasses import replace
from datetime import date, timedelta
from unittest import mock

from app.core import audit
from app.finance import expenses
from app.reports import dayhealth, owner, owner_summary
from app.reports.day_review import day_review
from app.reports.service import sales_report
from app.sales.cash import CashDrawer
from app.sales.service import Sales
from tests.helpers import today
from tests.test_estock_returns import _Base


class TestTheDayItCameBack(_Base):
    """The old invoice: 65.00, of it 30.00 on his account, 20.00 in cash, 15.00 by card. Its second line is a strip of seven
    sold for 35.00 that cost 70.00; all of it back is 30.00 off the account and 5.00 from the drawer."""

    def back(self, lines=None, key="k1", on=None):
        with mock.patch.object(audit, "_now", (lambda: f"{on}T10:00:00.000000Z") if on else audit._now):
            return self.ret(lines or {"2": 7}, key=key)

    def read(self, day=None, ctx=None):
        """(what came back, its cost) as each place of the day says them."""
        d, c = day or today(), ctx or self.ctx
        review, sale, report = day_review(self.db, c, d), Sales(self.db).day_summary(c, d), sales_report(self.db, c, d, d)
        profit, returns = expenses.profit(self.db, c, d, d), owner.returns_report(self.db, c, d, d)
        staff = owner.staff_performance(self.db, c, d, d)["rows"]
        return {"day review": review["returns"]["total"], "its net sales": -review["net_sales"],
                "sale screen": sale["returns"], "its refunds": sale["refund_total"], "its cost": -int(float(sale["cost_egp"]) * 100),
                "sales report": report["totals"]["returns"], "its days": sum(x["refund_total"] for x in report["daily"] if x["day"] == d),
                "profit": profit["returns"], "profit's cost": -profit["cost"], "returns": returns["totals"]["total"],
                "its rows": sum(x["total"] for x in returns["rows"]), "staff": sum(x["returns"] for x in staff)}

    def says(self, value, cost):
        return {k: cost if "cost" in k else value for k in self.read()}

    def test_every_report_of_the_day_counts_it(self):
        self.assertEqual(self.read(), self.says(0, 0))
        self.assertEqual(self.back()["parts"], {"account": 3000, "cash": 500, "card": 0})
        self.assertEqual(self.read(), self.says(3500, 7000))
        self.assertEqual(expenses.profit(self.db, self.ctx, today(), today())["gross_profit"], 3500)     # 70.00 came back for 35.00

    def test_the_day_reviews_cash_is_what_the_drawer_paid(self):
        self.back()
        r = day_review(self.db, self.ctx, today())
        self.assertEqual(r["returns"]["by_method"], {"cash": {"count": 1, "total": 500, "rounding": 0},
                                                     "credit": {"count": 1, "total": 3000, "rounding": 0}})
        self.assertEqual((r["by_method"]["cash"], r["by_method"]["credit"], r["by_method"]["card"]), (-500, -3000, 0))
        self.assertEqual(CashDrawer(self.db).summary(self.ctx)["expected_cash"], 2000 + r["by_method"]["cash"])

    def test_it_counts_on_its_own_day_and_each_return_with_its_own_goods(self):
        """Two returns of one line on two days: 2 units of 7 yesterday (10.00, cost 20.00), the other 5 today (25.00, 50.00)."""
        yesterday = (date.fromisoformat(today()) - timedelta(days=1)).isoformat()
        self.back({"2": 2}, "a", on=yesterday)
        self.back({"2": 5}, "b")
        self.assertEqual(self.read(yesterday), self.says(1000, 2000))
        self.assertEqual(self.read(), self.says(2500, 5000))

    def test_the_returns_report_says_which_old_invoice(self):
        self.back()
        r = owner.returns_report(self.db, self.ctx, today(), today())
        age = (date.fromisoformat(today()) - date(2026, 10, 1)).days              # the old invoice's own day
        late = age > r["window_days"]
        self.assertEqual((r["totals"]["n"], r["totals"]["by_method"], r["totals"]["late_n"], r["totals"]["other_n"]),
                         (1, {"credit": 3000, "cash": 500}, int(late), 0))
        row = r["rows"][0]
        self.assertEqual((row["old_invoice"], row["sale_id"], row["customer"], row["reason"], row["total"], row["age_days"], row["late"]),
                         ("1", None, "أحمد تجربة", "مرتجع عميل", 3500, age, late))
        self.assertEqual([i["qty"] for i in row["items"]], [7])
        self.assertTrue(row["by_name"])
        self.assertIn("نقدي", row["method_label"])

    def test_the_owners_summary_of_the_shift_names_it(self):
        """UX-28: each cash refund of the shift is listed, and counted in the day's."""
        self.back()
        text = [c["text"] for c in dayhealth.day_checks(self.db, self.ctx) if c["key"] == "returns"][0]
        self.assertIn("1 مرتجع بـ 35.00 ج", text)
        cd = CashDrawer(self.db)
        sid = cd.summary(self.ctx)["id"]
        cd.close(self.ctx, 1500, note="آخر اليوم", float_ack=True)
        s = owner_summary.shift_summary(self.db, self.ctx, sid)
        self.assertEqual([(x["sale_no"], x["amount"]) for x in s["cash_refunds"]], [("إي ستوك 1", 500)])
        self.assertIn("• مرتجع نقدي فاتورة إي ستوك 1 — 5.00 ج", s["text"])
        self.assertIn("مرتجع نقدي 1 بـ 5.00 ج", s["text"])                                # the day's line, over every shift

    def test_another_branch_and_another_pharmacy_do_not_count_it(self):
        self.back()
        _, other = self.second_tenant()
        self.assertEqual(self.read(ctx=other), self.says(0, 0))

    def test_a_return_with_no_branch_on_its_record_counts_in_one_branch(self):
        """The branch is on a return's record since these reports read it. An older one says it by its goods; a service has
        none, so the drawer that paid says it, and with no cash either the branch the old program's data was moved into."""
        with self.db.transaction():
            self.db.execute("INSERT INTO branches (id, org_id, name) VALUES ('br-second', ?, 'الفرع التاني')", (self.ctx.org_id,))
        here, there = self.ctx, replace(self.ctx, branch_id="br-second")
        CashDrawer(self.db).open(there, 2000)
        written = audit.record

        def as_before(db, ctx, action, *a, after=None, **k):
            written(db, ctx, action, *a, after={x: v for x, v in after.items() if x not in ("branch_id", "age_days")}, **k)

        def says(ctx):
            return day_review(self.db, ctx, today())["returns"]["total"]
        with mock.patch.object(audit, "record", as_before):
            self.ret({"1": 3}, key="goods", ctx=there)                       # a box of 30.00: its goods went back to that shelf
            self.assertEqual((says(here), says(there)), (0, 3000))
            with self.db.transaction():
                self.db.execute("UPDATE items SET is_service=1 WHERE code='102'")
            self.ret({"2": 6}, key="cash", ctx=there)                         # 30.00 of a service, its cash from that drawer
            self.assertEqual((says(here), says(there)), (0, 6000))
            self.ret({"2": 1}, key="card", ctx=there)                         # the last 5.00 by card: nothing says where
        self.assertEqual((says(here), says(there)), (500, 6000))
