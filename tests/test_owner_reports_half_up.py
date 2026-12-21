"""Audit 10/12/2026 (F3): the owner's staff and customer reports cut averages down instead of rounding half up.

Three sales of 40.00, 40.00 and 36.00 (116.00) give 38.666…: the average and the per-hour figure must show 38.67,
the way the sales split does (#763). Synthetic data only."""
from app.finance import payroll as pay
from app.reports import owner as owner_reports
from tests.test_cashier_acceptance import Base
from tests.test_owner_reports import D
from tests.clockpin import pinned_day

load_tests = pinned_day(D)


class OwnerReportAveragesRoundHalfUp(Base):
    def setUp(self):
        super().setUp()
        self.cd.open(self.ctx, 10000)
        self.sell(units=2)                                                    # 40.00
        self.sell(units=2)                                                    # 40.00
        sid = self.s.create(self.ctx)
        self.s.add_line(self.ctx, sid, self.pan, units=2, discount_bp=1000)   # 36.00
        f = self.s.safety_check(self.ctx, sid)
        self.s.complete(self.ctx, sid, paid_cash=3600, safety_decisions={i: "ok" for i in range(len(f))})

    def test_staff_average_and_per_hour(self):
        pay.fix_attendance(self.db, self.ctx, self.ctx.user_id, D, "10:00", "13:00", "ثلاث ساعات")
        me = owner_reports.staff_performance(self.db, self.ctx, D, D)["rows"][0]
        self.assertEqual((me["n"], me["total"]), (3, 11600))
        self.assertEqual(me["avg"], 3867)          # 11600 / 3 = 3866.67
        self.assertEqual(me["per_hour"], 3867)     # 11600 / 3.0 h

    def test_customer_average(self):
        w = owner_reports.customer_sales(self.db, self.ctx, D, D)["walk_in"]
        self.assertEqual((w["n"], w["total"]), (3, 11600))
        self.assertEqual(w["avg"], 3867)

    def test_helper(self):
        self.assertEqual(owner_reports._per(11600, 3), 3867)
        self.assertEqual(owner_reports._per(5, 2), 3)                        # .5 goes up
        self.assertEqual(owner_reports._per(100, 0), 0)
