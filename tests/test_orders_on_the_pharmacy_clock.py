"""The day and the month of a sale, an order or an invoice are the pharmacy's (Africa/Cairo), whatever the PC is set to,
and never the day in UTC: from midnight to two or three in the morning that is still the day before. The pharmacy is
open past midnight. Invented data only."""
import os
import time
import unittest
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from unittest import mock

from app.core import clock
from app.db import new_id
from app.procurement import purchase_plan as pp
from app.procurement import returns, suppliers
from app.procurement.service import Procurement
from app.reports import service as reports
from app.sales import customers
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase
from tests.test_u4_purchase_plan import PlanBase

DAY = date(2026, 12, 22)


@contextmanager
def pc_set_to(zone):
    old = os.environ.get("TZ")
    os.environ["TZ"] = zone
    time.tzset()
    try:
        yield
    finally:
        if old is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old
        time.tzset()


def utc(wall: str) -> str:
    """A moment on the pharmacy's wall, as the program stores it."""
    at = datetime.fromisoformat(wall).replace(tzinfo=clock.pharmacy_tz()).astimezone(timezone.utc)
    return at.strftime("%Y-%m-%dT%H:%M:%S.000Z")


@unittest.skipUnless(clock.pharmacy_tz() is not None, "needs Cairo's rules")
class ClockCase(PlanBase):
    def move(self, item, qty, wall, kind="sale"):
        with self.db.transaction():
            self.db.execute("INSERT INTO stock_movements (id, org_id, branch_id, item_id, qty_delta, movement_type, ref_type,"
                            " ref_id, created_at) VALUES (?,?,?,?,?,?,'test',?,?)",
                            (new_id(), self.ctx.org_id, self.ctx.branch_id, item, -qty if kind == "sale" else qty, kind,
                             new_id(), utc(wall)))

    def undated(self, item, supplier, wall, **kw):
        """An invoice whose paper had no date, approved at that moment."""
        inv = self.buy(item, supplier, **kw)
        with self.db.transaction():
            self.db.execute("UPDATE purchase_invoices SET invoice_date=NULL, approved_at=?, created_at=? WHERE id=?",
                            (utc(wall), utc(wall), inv))
        return inv


class TestTheMonthOfASale(ClockCase):
    @unittest.skipUnless(hasattr(time, "tzset"), "needs a settable time zone")
    def test_the_plans_months_begin_at_the_pharmacys_midnight_on_any_pc(self):
        it = self.item("Edge Tab")
        for qty, wall in ((16, "2026-04-30T23:30"), (32, "2026-05-01T00:30"),          # summer time has begun
                          (1, "2026-06-30T23:30"), (2, "2026-07-01T00:30"),
                          (4, "2026-10-31T23:30"), (8, "2026-11-01T00:30")):           # and is over
            self.move(it, qty, wall)
        want = {"2026-04": 16, "2026-05": 32, "2026-06": 1, "2026-07": 2, "2026-10": 4, "2026-11": 8}
        for zone in ("Africa/Cairo", "UTC", "America/New_York", "Asia/Tokyo"):
            with self.subTest(zone), pc_set_to(zone):
                plan = pp.plan(self.db, self.ctx, today=DAY, scope="all")
                row = next(r for r in plan["rows"] if r["item_id"] == it)
                self.assertEqual({m: u for m, u in zip(plan["months"], row["units"]) if u}, want)


class TestTheFirstDayOfAPeriod(ClockCase):
    def test_a_sale_after_midnight_is_in_the_periods_first_day(self):
        """90 days back is 23 September, 60 days back 23 October: both days began at 21:00 in UTC, the evening before."""
        it = self.item("Window Tab", min_stock=5)
        self.move(it, 1, "2026-09-22T23:30")                   # the day before the ninety: out
        self.move(it, 2, "2026-09-23T00:30")
        self.move(it, 4, "2026-10-22T23:30")                   # the day before the sixty
        self.move(it, 8, "2026-10-23T00:30")
        p = Procurement(self.db, today=DAY)
        self.assertEqual(p._usage(self.ctx, it, 90)["sold_in_system"], 2 + 4 + 8)
        self.assertEqual(p._usage_many(self.ctx, [it], 90)[it]["sold_in_system"], 2 + 4 + 8)
        s = next(x for x in p.suggest(self.ctx, window_days=90, only_needed=False) if x["item_id"] == it)
        self.assertEqual(s["data"]["usage"]["sold_in_system"], 2 + 4 + 8)
        short = next(x for x in suppliers.shortages(self.db, self.ctx, today=DAY) if x["id"] == it)
        self.assertEqual(short["sold_60d"], 8)


class TestTheDayOfAnOrderAndAnInvoice(ClockCase):
    def test_an_old_order_is_asked_about_by_its_own_day(self):
        it = self.item("Asked Tab")
        pp.create_order(self.db, self.ctx, supplier_id=self.s1, lines=[{"item_id": it, "packs": 3}],
                        now=datetime.fromisoformat(utc("2026-12-05T00:30").replace("Z", "+00:00")))
        ask = [a for a in pp.plan(self.db, self.ctx, today=DAY)["ask_about"] if a["why"] == "old_sent"]
        self.assertEqual([(a["item_id"], a["since"]) for a in ask], [(it, "2026-12-05")])

    def test_an_invoice_without_a_date_counts_on_the_day_it_was_approved(self):
        """Approved half an hour into 5 December, it is later than a paper of 4 December that was entered on the 6th."""
        it = self.item("Undated Tab", min_stock=5)
        late = self.undated(it, self.s2, "2026-12-05T00:30", net=3000)
        paper = self.buy(it, self.s1, net=4000)
        with self.db.transaction():
            self.db.execute("UPDATE purchase_invoices SET invoice_date='2026-12-04', approved_at=? WHERE id=?",
                            (utc("2026-12-06T12:00"), paper))
        last = pp._purchases(self.db, self.ctx, DAY, {self.s1: {"name": "أ", "is_active": 1}, self.s2: {"name": "ب", "is_active": 1}})[0]
        self.assertEqual((last[it]["inv"], last[it]["date"]), (late, "2026-12-05"))
        short = next(x for x in suppliers.shortages(self.db, self.ctx, today=DAY) if x["id"] == it)
        self.assertEqual((short["last_supplier"], short["last_date"]), ("مورد ب", "2026-12-05"))

    def test_the_invoices_to_return_from_are_listed_by_that_day(self):
        it = self.item("Return Tab")
        late, paper = self.undated(it, self.s1, "2026-12-05T00:30"), self.buy(it, self.s1)
        with self.db.transaction():
            self.db.execute("UPDATE purchase_invoices SET invoice_date='2026-12-04', approved_at=? WHERE id=?",
                            (utc("2026-12-06T12:00"), paper))
        rows = returns.invoices_for(self.db, self.ctx, self.s1)
        self.assertEqual([(r["id"], r["day"]) for r in rows], [(late, "2026-12-05"), (paper, "2026-12-04")])


class TestTheDayOfACustomersMonthlyOrder(ClockCase):
    def test_the_home_screen_and_the_customers_card_say_one_day(self):
        """Taken half an hour into 28 November, every 30 days: due on 28 December, six days from the 22nd."""
        it = self.item("Monthly Tab")
        cid = new_id()
        with self.db.transaction():
            self.db.execute("INSERT INTO customers (id, org_id, name) VALUES (?,?,'عميل تجربة')", (cid, self.ctx.org_id))
        customers.save_refill(self.db, self.ctx, cid, it, 1, 30)
        alerts = {}
        for wall in ("2026-11-28T00:30", "2026-11-27T23:30"):
            with self.db.transaction():
                self.db.execute("UPDATE customer_refills SET last_at=?", (utc(wall),))
            with mock.patch.object(reports, "local_today", return_value=DAY):
                near = [a for a in reports.home(self.db, self.ctx)["alerts"] if "موعد طلبهم الشهري" in a["text"]]
            alerts[customers.profile(self.db, self.ctx, cid, today=DAY)["refills"][0]["days_left"]] = len(near)
        self.assertEqual(alerts, {6: 0, 5: 1})                 # said five days before, not six

    def test_a_moment_written_in_another_form_never_breaks_the_home_screen(self):
        it, cid = self.item("Monthly Tab"), new_id()
        with self.db.transaction():
            self.db.execute("INSERT INTO customers (id, org_id, name) VALUES (?,?,'عميل تجربة')", (cid, self.ctx.org_id))
        customers.save_refill(self.db, self.ctx, cid, it, 1, 30)
        for at in ("2026-11-27", "2026-11-27 12:00:00", "2026-11-27T12:00:00Z"):         # due on the last day that is asked about
            with self.subTest(at), self.db.transaction():
                self.db.execute("UPDATE customer_refills SET last_at=?", (at,))
                with mock.patch.object(reports, "local_today", return_value=DAY):
                    texts = [a["text"] for a in reports.home(self.db, self.ctx)["alerts"]]
                self.assertTrue([t for t in texts if "موعد طلبهم الشهري" in t])


SCREENS = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, sup] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.goto(base + '/#/procurement'); await p.reload();
  await p.waitForSelector('#prTrack h3');
  const out = { order: await p.locator('#prTrack h3').innerText() };
  await p.goto(base + '/#/supplier-returns/invoice');
  await p.waitForSelector('#siF [name=sup] option[value="' + sup + '"]', { state: 'attached' });
  await p.evaluate((s) => { const f = document.querySelector('#siF [name=sup]'); f.value = s; f.dispatchEvent(new Event('change', { bubbles: true })); }, sup);
  await p.waitForSelector('#siList tbody tr');
  out.invoice = await p.locator('#siList tbody tr').innerText();
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestTheDaysOnTheScreens(APICase):
    def test_the_order_being_followed_and_the_invoice_to_return_from(self):
        """Both half an hour into yesterday: the screens cut the day out of the moment in UTC, the day before."""
        yesterday = clock.local_today() - timedelta(days=1)
        at = utc(f"{yesterday}T00:30")
        sup = self.db.one("SELECT id FROM suppliers")["id"]
        pp.create_order(self.db, self.ctx, supplier_id=sup, lines=[{"item_id": self.pan, "packs": 3}],
                        now=datetime.fromisoformat(at.replace("Z", "+00:00")))
        with self.db.transaction():
            self.db.execute("INSERT INTO purchase_invoices (id, org_id, branch_id, supplier_id, invoice_no, status, source_type,"
                            " approved_at, created_at) VALUES ('pi',?,?,?,'77','approved','manual',?,?)",
                            (self.ctx.org_id, self.ctx.branch_id, sup, at, at))
        out = run_node(self, SCREENS, "owner", OWNER_PW, sup)
        for text in (out["order"], out["invoice"]):
            self.assertIn(f"{yesterday:%d/%m/%Y}", text)
