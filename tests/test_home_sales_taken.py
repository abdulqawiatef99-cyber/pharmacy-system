"""Track 10 (2026-12-06) money finding 5: the first screen summed sales.total, which is the invoice before its
cash rounding, while the drawer holds total + rounding. One 18.90 sale rounded up reads as 18.90 on the first
screen and 19.00 in the drawer - up to 0.50 a sale, every day, and the day review already ties. The first screen
now reports what the drawer took, and keeps the pre-rounding figure beside it.

Synthetic data only."""
from app.reports import service as reports
from tests.test_u2_14_invoice_rounding import Rounded


class TestTheFirstScreenShowsWhatTheDrawerTook(Rounded):
    def test_a_rounded_sale_reads_the_same_on_the_first_screen_and_in_the_drawer(self):
        start = self.cd.summary(self.ctx)["expected_cash"]
        sid, d = self.sale()                        # 18.90 with a 0.10 discount: cash rounding +0.10
        self.assertEqual(d["cash_rounding"], 10)
        self.pay(sid, paid_cash=1900)
        h = reports.home(self.db, self.ctx)["sales"]
        self.assertEqual(h["total"], 1890)          # the invoice, unchanged
        self.assertEqual(h["rounding"], 10)
        self.assertEqual(h["taken"], 1900)          # what the drawer holds
        self.assertEqual(h["taken"], self.cd.summary(self.ctx)["expected_cash"] - start)   # what the sale added

    def test_a_day_without_rounding_is_exactly_as_before(self):
        sid, d = self.sale(units=1, disc=0)         # 19.00, nothing to round
        self.pay(sid, paid_cash=1900)
        h = reports.home(self.db, self.ctx)["sales"]
        self.assertEqual((h["total"], h["rounding"], h["taken"]), (1900, 0, 1900))

    def test_a_sale_that_rounds_down_reads_the_same_on_both(self):
        start = self.cd.summary(self.ctx)["expected_cash"]
        sid, d = self.sale(units=1, disc=40)        # 18.60: cash rounding -0.10
        self.assertEqual((d["total"], d["cash_rounding"]), (1860, -10))
        self.pay(sid, paid_cash=1850)
        h = reports.home(self.db, self.ctx)["sales"]
        self.assertEqual((h["total"], h["rounding"], h["taken"]), (1860, -10, 1850))
        self.assertEqual(h["taken"], self.cd.summary(self.ctx)["expected_cash"] - start)

    def test_a_day_whose_roundings_cancel_shows_one_figure(self):
        start = self.cd.summary(self.ctx)["expected_cash"]
        up, _ = self.sale()                          # 18.90 -> +0.10, paid 19.00
        self.pay(up, paid_cash=1900)
        down, _ = self.sale(units=1, disc=40)        # 18.60 -> -0.10, paid 18.50
        self.pay(down, paid_cash=1850)
        h = reports.home(self.db, self.ctx)["sales"]
        self.assertEqual((h["total"], h["rounding"]), (3750, 0))
        self.assertEqual(h["taken"], 3750)           # equal to the invoice total: the screen shows one figure
        self.assertEqual(h["taken"], self.cd.summary(self.ctx)["expected_cash"] - start)
