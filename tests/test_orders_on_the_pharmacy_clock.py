"""The day and the month of a sale, an order or an invoice are the pharmacy's (Africa/Cairo), whatever the PC is set to,
and never the day in UTC: from midnight to two or three in the morning that is still the day before. The pharmacy is
open past midnight. Invented data only."""
import os
import time
import unittest
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from unittest import mock

from app.catalog import card
from app.catalog.last_price import last_price
from app.core import clock
from app.db import new_id
from app.procurement import purchase_plan as pp
from app.procurement import returns, suppliers
from app.procurement.service import Procurement
from app.purchasing.service import Purchasing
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

    def sold(self, item, qty, wall, customer=None):
        """A completed sale at that moment, by its lines alone: what a service is sold by, and what a customer bought."""
        sale, line = new_id(), new_id()
        with self.db.transaction():
            self.db.execute("INSERT INTO sales (id, org_id, branch_id, status, customer_id, created_by, completed_at)"
                            " VALUES (?,?,?,'completed',?,?,?)",
                            (sale, self.ctx.org_id, self.ctx.branch_id, customer, self.ctx.user_id, utc(wall)))
            self.db.execute("INSERT INTO sale_lines (id, sale_id, org_id, line_no, item_id, qty_base) VALUES (?,?,?,1,?,?)",
                            (line, sale, self.ctx.org_id, item, qty))
            self.db.execute("INSERT INTO sale_allocations (id, sale_line_id, qty_base, unit_price) VALUES (?,?,?,1000)",
                            (new_id(), line, qty))

    def customer(self):
        cid = new_id()
        with self.db.transaction():
            self.db.execute("INSERT INTO customers (id, org_id, name) VALUES (?,?,'عميل تجربة')", (cid, self.ctx.org_id))
        return cid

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


    def test_the_card_counts_a_services_own_sales_in_the_same_months(self):
        """A service moves no stock: the card reads its months from its sale lines."""
        it = self.item("Edge Service", is_service=1)
        for qty, wall in ((32, "2025-12-31T23:30"), (16, "2026-01-01T00:30"),          # the twelve months begin
                          (1, "2026-06-30T23:30"), (2, "2026-07-01T00:30"),
                          (4, "2026-10-31T23:30"), (8, "2026-11-01T00:30"),
                          (64, "2027-01-01T00:30")):                                   # a PC whose clock was ahead: in no month
            self.sold(it, qty, wall)
        months = card.card(self.db, self.ctx, it, DAY)["monthly"]
        self.assertEqual({m["month"]: m["qty"] for m in months if m["qty"]},
                         {"2026-01": 16, "2026-06": 1, "2026-07": 2, "2026-10": 4, "2026-11": 8})

    def test_what_a_customer_bought_in_three_months_is_three_of_the_pharmacys(self):
        three, two, cid = self.item("Three Tab"), self.item("Two Tab"), self.customer()
        for wall in ("2026-09-30T23:30", "2026-10-01T00:30", "2026-11-01T00:30"):      # two months in UTC
            self.sold(three, 1, wall, cid)
        for wall in ("2026-09-01T00:30", "2026-09-15T12:00", "2026-10-10T12:00"):      # and here three
            self.sold(two, 1, wall, cid)
        got = customers.profile(self.db, self.ctx, cid, today=DAY)["suggest_refills"]
        self.assertEqual([(r["item_id"], r["months"]) for r in got], [(three, 3)])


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

    def test_what_a_customer_usually_buys_counts_from_the_first_day(self):
        it, cid = self.item("Usual Tab"), self.customer()
        self.sold(it, 1, "2026-06-18T23:30", cid)               # six months of 31 days back is 19 June
        self.sold(it, 2, "2026-06-19T00:30", cid)
        got = customers.usual_items(self.db, self.ctx, cid, today=DAY)
        self.assertEqual([(r["item_id"], r["times"], r["last_qty"]) for r in got], [(it, 1, 2)])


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

    def test_every_screen_gives_an_undated_invoice_that_one_day(self):
        """The same two invoices: the last known price and the last discount take the later one, and the purchases list of a
        day holds what was entered on it."""
        it = self.item("One Day Tab", public_price=None)
        late = self.undated(it, self.s1, "2026-12-05T00:30", public=6000)
        paper, draft = self.buy(it, self.s1, public=5000), self.buy(it, self.s1, status="draft")
        with self.db.transaction():
            self.db.execute("UPDATE purchase_invoices SET invoice_date='2026-12-04', approved_at=?, created_at=? WHERE id=?",
                            (utc("2026-12-06T12:00"), utc("2026-12-06T12:00"), paper))
            self.db.execute("UPDATE purchase_invoice_lines SET discount_bp=CASE invoice_id WHEN ? THEN 2000 ELSE 1000 END", (late,))
        known = last_price(self.db, self.ctx.org_id, it, None)
        self.assertEqual((known["price"], known["last_bought"]), (6000, "2026-12-05"))
        p = Purchasing(self.db, None)
        offered = p.last_supplier_discount(self.ctx, draft, it)
        self.assertEqual((offered["invoice_id"], offered["discount_bp"], offered["date"]), (late, 2000, "2026-12-05"))
        for day, want in (("2026-12-04", [paper]), ("2026-12-05", [late])):
            got = p.list(self.ctx, "approved", date_from=day, date_to=day)
            self.assertEqual([r["id"] for r in got], want, day)
        self.assertEqual([r["id"] for r in p.list(self.ctx, "approved")], [late, paper])                    # the newest first

    def test_the_fifty_newest_invoices_to_return_from_are_chosen_by_that_day(self):
        it = self.item("Fifty Tab")
        late = self.undated(it, self.s1, "2026-12-05T00:30")                       # in UTC the same day as the fifty, and earlier
        papers = [self.buy(it, self.s1) for _ in range(returns.INVOICE_PICK_CAP)]
        with self.db.transaction():
            for inv in papers:
                self.db.execute("UPDATE purchase_invoices SET invoice_date='2026-12-04', approved_at=? WHERE id=?",
                                (utc("2026-12-06T12:00"), inv))
        self.assertEqual(returns.invoices_for(self.db, self.ctx, self.s1)[0]["id"], late)

    def test_the_invoices_to_return_from_and_the_cards_purchases_are_listed_by_that_day(self):
        it = self.item("Return Tab")
        late, paper = self.undated(it, self.s1, "2026-12-05T00:30", qty=3), self.buy(it, self.s1, qty=7)
        with self.db.transaction():
            self.db.execute("UPDATE purchase_invoices SET invoice_date='2026-12-04', approved_at=? WHERE id=?",
                            (utc("2026-12-06T12:00"), paper))
        rows = returns.invoices_for(self.db, self.ctx, self.s1)
        self.assertEqual([(r["id"], r["day"]) for r in rows], [(late, "2026-12-05"), (paper, "2026-12-04")])
        bought = card.card(self.db, self.ctx, it, DAY, recent_purchases=True)["recent_purchases"]
        self.assertEqual([(r["qty"], r["invoice_date"]) for r in bought], [(3, "2026-12-05"), (7, "2026-12-04")])


class TestTheDayOfACustomersMonthlyOrder(ClockCase):
    def test_the_home_screen_the_list_and_the_customers_card_say_one_day(self):
        """Taken half an hour into 28 November, every 30 days: due on 28 December, six days from the 22nd."""
        it, cid = self.item("Monthly Tab"), self.customer()
        customers.save_refill(self.db, self.ctx, cid, it, 1, 30)
        said = {}
        for wall in ("2026-11-28T00:30", "2026-11-27T23:30"):
            with self.db.transaction():
                self.db.execute("UPDATE customer_refills SET last_at=?", (utc(wall),))
            with mock.patch.object(reports, "local_today", return_value=DAY):
                near = [a for a in reports.home(self.db, self.ctx)["alerts"] if "موعد طلبهم الشهري" in a["text"]]
            said[customers.profile(self.db, self.ctx, cid, today=DAY)["refills"][0]["due"]] = (
                len(near), len(customers.listing(self.db, self.ctx, only="refill", today=DAY)),
                customers.listing(self.db, self.ctx, today=DAY)[0]["next_refill"])
        self.assertEqual(said, {"2026-12-28": (0, 0, "2026-12-28"), "2026-12-27": (1, 1, "2026-12-27")})   # five days before

    def test_a_moment_written_in_another_form_never_breaks_a_screen(self):
        it, cid = self.item("Monthly Tab"), self.customer()
        customers.save_refill(self.db, self.ctx, cid, it, 1, 30)
        for at in ("2026-11-27", "2026-11-27 12:00:00", "2026-11-27T12:00:00Z"):         # due on the last day that is asked about
            with self.subTest(at), self.db.transaction():
                self.db.execute("UPDATE customer_refills SET last_at=?", (at,))
                with mock.patch.object(reports, "local_today", return_value=DAY):
                    texts = [a["text"] for a in reports.home(self.db, self.ctx)["alerts"]]
                self.assertTrue([t for t in texts if "موعد طلبهم الشهري" in t])
                self.assertEqual(customers.listing(self.db, self.ctx, only="refill", today=DAY)[0]["next_refill"], "2026-12-27")
                self.assertEqual(customers.profile(self.db, self.ctx, cid, today=DAY)["refills"][0]["due"], "2026-12-27")

    def test_the_first_item_due_is_the_one_the_list_says(self):
        """Two items of one customer, and another customer with none."""
        cid, none = self.customer(), self.customer()
        for name, days, wall in (("First Tab", 30, "2026-12-01T00:30"), ("Second Tab", 14, "2026-12-10T12:00")):
            it = self.item(name)
            customers.save_refill(self.db, self.ctx, cid, it, 1, days)
            with self.db.transaction():
                self.db.execute("UPDATE customer_refills SET last_at=? WHERE item_id=?", (utc(wall), it))
        self.assertEqual({r["id"]: r["next_refill"] for r in customers.listing(self.db, self.ctx, today=DAY)},
                         {cid: "2026-12-24", none: None})
        self.assertEqual([r["id"] for r in customers.listing(self.db, self.ctx, only="refill", today=DAY)], [cid])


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
