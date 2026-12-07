"""A sale the program has already recorded, whose stamp sits a few seconds ahead of the device clock, stayed in the
day's reports and on the home screen while «فواتير البيع» left it out and could not find it by its number either.

The list was taken at `now` while the day's reports read to the end of the day, so a stamp ahead of the clock fell
outside its own window. The window's own newest invoice is now the ceiling, so a sale the program has recorded can
never be hidden until the clock catches up; `as_of` still keeps one export's later pages on the moment its totals
were counted. Every figure in this file is an invented example (a test sale, a stamp twenty minutes ahead, an
example invoice number); no pharmacy's own data is here. Synthetic data only."""
from datetime import datetime, timedelta, timezone

from app.sales.service import local_day_bounds, local_today
from tests.test_owner_plan_priority_1_2 import PlanCase

F = "%Y-%m-%dT%H:%M:%S.%fZ"


class TestAheadOfClock(PlanCase):
    def setUp(self):
        super().setUp()
        self.call("POST", "/api/cash/open", 201, json={"opening_cash": 10000})

    def ahead_sale(self):
        """A completed sale whose stamp is later than the device clock, still inside today."""
        sale = self.sell(self.pan, units=2)
        _lo, hi = local_day_bounds(local_today())
        stamp = (datetime.now(timezone.utc) + timedelta(minutes=20)).strftime(F)
        if stamp >= hi:                                   # the suite running in the last minutes of the day
            stamp = (datetime.strptime(hi, F) - timedelta(microseconds=1)).strftime(F)
        with self.db.transaction():
            self.db.execute("UPDATE sales SET completed_at=? WHERE id=?", (stamp, sale["id"]))
        return sale, stamp

    def report(self, q=""):
        return self.call("GET", f"/api/reports/invoices?from={self.today}&to={self.today}&lines=1"
                                f"{f'&q={q}' if q else ''}")

    def test_a_sale_ahead_of_the_clock_is_listed_and_counted(self):
        sale, stamp = self.ahead_sale()
        rep = self.report()
        self.assertIn(sale["sale_no"], [r["sale_no"] for r in rep["rows"]])
        self.assertEqual(rep["totals"]["n"], 1)
        self.assertEqual(rep["totals"]["paid_cash"], 4000)
        self.assertGreaterEqual(rep["as_of"], stamp)      # the ceiling is the invoice, not the clock

    def test_it_is_found_by_its_number(self):
        sale, _stamp = self.ahead_sale()
        rep = self.report(str(sale["sale_no"]))
        self.assertEqual([r["sale_no"] for r in rep["rows"]], [sale["sale_no"]])

    def test_a_sale_after_the_first_answer_stays_out_of_the_later_pages(self):
        """`as_of` is still what the rest of one export is read at: a sale recorded after the first answer was
        counted never joins a page of that answer."""
        first, stamp = self.ahead_sale()
        rep = self.report()
        later = self.sell(self.pan, units=1)
        with self.db.transaction():
            self.db.execute("UPDATE sales SET completed_at=? WHERE id=?",
                            ((datetime.strptime(stamp, F) + timedelta(seconds=1)).strftime(F), later["id"]))
        page = self.call("GET", f"/api/reports/invoices?from={self.today}&to={self.today}&lines=1&totals=0"
                                f"&until={rep['as_of']}")
        self.assertEqual([r["sale_no"] for r in page["rows"]], [first["sale_no"]])

    def test_yesterday_is_unaffected(self):
        self.ahead_sale()
        y = (local_today() - timedelta(days=1)).isoformat()
        rep = self.call("GET", f"/api/reports/invoices?from={y}&to={y}&lines=1")
        self.assertEqual(rep["totals"]["n"], 0)
