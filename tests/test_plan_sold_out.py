"""«أصناف خلصت ووقف بيعها»: an item that ran out stops selling, and the plan's own rule then forgets it. With the owner's
switch on, the plan carries such items in a list of their own; with it off, its answer is what it was. Invented data."""
import json
import random
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from unittest import mock

from app.catalog import card
from app.catalog import service as cat
from app.core import accounts
from app.core.clock import local_today, pharmacy_tz
from app.core.errors import Forbidden, ValidationFailed
from app.db import new_id
from app.inventory import service as inv
from app.procurement import demand
from app.procurement import purchase_plan as pp
from app.procurement import sold_out
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase, H
from tests.test_procurement_estock_quotes import ArchiveBase
from tests.test_u4_purchase_plan import MONTHS12, TODAY, PlanBase

NOW = f"{TODAY:%Y-%m}"                                  # the month we are in, 2026-11; MONTHS12 are the 12 before it
FADED = (5, 5, 10, 1, 8, 6, 1, 1, 1, 0, 0, 1)           # and two boxes this month
SUMMER = (6, 6, 15, 12, 12, 3, 3, 6, 0, 0, 0, 0)        # nothing since the shelf went empty
SMALL = (1, 2, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0)            # and two boxes this month


class SoldOutBase(PlanBase):
    def setUp(self):
        super().setUp()
        sold_out.set_enabled(self.db, self.ctx, True)
        self.ledger = []

    def history(self, item, units, start=0):
        self.months(item, {m: u for m, u in zip(MONTHS12[start:], units) if u})

    def move(self, item, qty, day, kind="adjustment", lot=None, hour="10:00"):
        """A movement of a day we choose; plan() writes them, in the order of their time as the ledger is written."""
        self.ledger.append((f"{day}T{hour}:00.000Z", item, lot, qty, kind))

    def plan(self, ctx=None, **kw):
        with self.db.transaction():
            for at, item, lot, qty, kind in sorted(self.ledger, key=lambda m: m[0]):
                self.db.execute("INSERT INTO stock_movements (id, org_id, branch_id, item_id, batch_id, qty_delta,"
                                " movement_type, ref_type, ref_id, created_at) VALUES (?,?,?,?,?,?,?,'test',?,?)",
                                (new_id(), self.ctx.org_id, self.ctx.branch_id, item, lot, qty, kind, new_id(), at))
                self.db.execute("INSERT INTO stock_balances (org_id, branch_id, item_id, batch_key, qty) VALUES (?,?,?,?,?)"
                                " ON CONFLICT(org_id, branch_id, item_id, batch_key) DO UPDATE SET qty=qty+excluded.qty",
                                (self.ctx.org_id, self.ctx.branch_id, item, lot or "", qty))
        self.ledger.clear()
        return super().plan(ctx, **kw)

    def lot(self, item, expiry, owner="pharmacy"):
        with self.db.transaction():
            return inv.get_or_create_batch(self.db, self.ctx, item, new_id()[-6:], expiry, owner=owner)

    def sell(self, item, qty, day):
        """Bought and sold to the last one on the same day."""
        self.move(item, qty, day, "purchase", hour="08:00")
        self.move(item, -qty, day, "sale")

    def starts(self, day):
        """The program's first sale (of an item that is still there): from this day on its own ledger says what stood
        on the shelf."""
        other = self.item("Zanuvar 25")
        self.move(other, 9, day, "purchase", hour="08:00")
        self.move(other, -1, day, "sale")

    def gone(self, **kw):
        return {r["item_id"]: r for r in self.plan(**kw)["sold_out"]}


class TestWhoIsInTheList(SoldOutBase):
    def test_what_ran_out_is_suggested_from_the_months_it_was_there(self):
        a, b, c = self.item("Norvexin 500"), self.item("Glutamex Vial"), self.item("Zedopril Plus")
        for i, units in ((a, FADED), (b, SUMMER), (c, SMALL)):
            self.history(i, units)
        self.sell(a, 2, f"{NOW}-05")
        self.sell(c, 2, f"{NOW}-09")
        out = self.plan()
        self.assertEqual({r["item_id"] for r in out["rows"]} & {a, b, c}, set())       # the plan's own rule drops them
        got = {r["item_id"]: r for r in out["sold_out"]}
        self.assertEqual(set(got), {a, b, c})
        # boxes for a week, two weeks and a month at 39/12, 63/8 and 9/8 a month: the empty months at the end do not
        # count, and the month we are in is never part of the average
        self.assertEqual([got[i]["qty"] for i in (a, b, c)],
                         [{"7": 1, "14": 2, "30": 4}, {"7": 2, "14": 4, "30": 8}, {"7": 1, "14": 1, "30": 2}])
        self.assertEqual([got[i]["months_counted"] for i in (a, b, c)], [12, 8, 8])
        self.assertEqual([got[i]["last_month"] for i in (a, b, c)], [NOW, "2026-06", NOW])
        self.assertEqual(got[b]["units"], list(SUMMER))
        self.assertEqual(got[b]["reasons"], ["بيع في 8 من آخر 12 شهرًا",
                                             "متوسط الشهر 7.9 علبة، من الشهور التي كان فيها على الرف (8)"])
        self.assertIn("بيع منه هذا الشهر 2 وحدة", got[a]["reasons"])

    def test_sold_this_month_only_is_shown_with_one_box(self):
        i = self.item("Tudazone 40", name_ar="تودازون 40", code="T-40")
        self.sell(i, 4, f"{NOW}-12")
        r = self.gone()[i]
        self.assertEqual((r["qty"], r["avg_month"], r["month_units"]), ({"7": 1, "14": 1, "30": 1}, 0, 4))
        self.assertEqual((r["name_en"], r["name_ar"], r["code"]), ("Tudazone 40", "تودازون 40", "T-40"))
        self.assertIn("لا يوجد متوسط من الشهور السابقة: الاقتراح علبة واحدة", r["reasons"])

    def test_a_new_item_is_never_suggested_under_the_plans_own_average(self):
        i = self.item("Novelle Drops")
        self.history(i, (3, 5), start=10)                             # first sold two months ago
        self.sell(i, 4, f"{NOW}-12")
        plain = next(r for r in self.plan(scope="all")["rows"] if r["item_id"] == i)
        r = self.gone()[i]
        self.assertEqual((r["qty"], r["avg_month"]), (plain["qty"], plain["avg_month"]))
        self.assertEqual(r["qty"]["30"], 3)                           # 8/3 a month, not 8/12
        self.assertIn("متوسط الشهر 2.7 علبة، من آخر الشهور كما في الطلبية", r["reasons"])

    def test_five_months_of_twelve_and_nothing_this_month_is_not_enough(self):
        i, j = self.item("Aaa"), self.item("Bbb")
        self.history(i, (1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0))
        self.history(j, (1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0))
        self.assertEqual(set(self.gone()), {j})

    def test_stock_left_or_coming_keeps_an_item_out(self):
        left, draft, sent, asked, none = (self.item(n) for n in ("Left", "Draft", "Sent", "Asked", "None"))
        for i in (left, draft, sent, asked, none):
            self.history(i, SUMMER)
        self.stock(left, 1)
        self.buy(draft, self.s1, qty=3, status="draft", days_ago=0)
        pp.create_order(self.db, self.ctx, supplier_id=self.s1, lines=[{"item_id": sent, "packs": 1}], now=TODAY)
        card.set_shortage(self.db, self.ctx, asked, True)              # in the plan's own rows already
        self.assertEqual(set(self.gone()), {none})

    def test_hidden_supplies_services_and_stopped_items_follow_the_plan(self):
        hid, soap, srv, off = (self.item(n) for n in ("Hid", "Soap", "Srv", "Off"))
        for i in (hid, soap, srv, off):
            self.history(i, SUMMER)
        with self.db.transaction():
            self.db.execute("UPDATE items SET hidden=1 WHERE id=?", (hid,))
            self.db.execute("UPDATE items SET is_drug=0 WHERE id=?", (soap,))
            self.db.execute("UPDATE items SET is_service=1 WHERE id=?", (srv,))
            self.db.execute("UPDATE items SET status='inactive' WHERE id=?", (off,))
        self.assertEqual(set(self.gone()), {hid})
        self.assertEqual(set(self.gone(supplies=True)), {hid, soap})
        staff = replace(self.ctx, permissions=self.ctx.permissions - {"items.hidden"})
        self.assertEqual(set(self.gone(ctx=staff)), set())

    def test_another_pharmacy_sees_none_of_ours(self):
        self.history(self.item("Ours"), SUMMER)
        _org, other = self.second_tenant()
        sold_out.set_enabled(self.db, other, True)
        self.assertEqual(self.plan(ctx=other)["sold_out"], [])
        self.assertEqual(len(self.gone()), 1)


class TestWhatStoodOnTheShelf(SoldOutBase):
    """The program's own ledger tells an empty shelf from an item nobody buys."""
    def item_until_june(self, name, left=0, lot=None):
        """Sold from November to June (63 in 8 months); `left` more units stay on the shelf after the last sale."""
        i = self.item(name)
        self.history(i, SUMMER[:6])
        self.sell(i, SUMMER[6], "2026-05-10")
        self.move(i, SUMMER[7] + left, "2026-06-08", "purchase", lot)
        self.move(i, -SUMMER[7], "2026-06-20", "sale", lot)
        return i

    def test_an_item_that_really_stopped_stays_out(self):
        self.starts("2026-05-01")
        ran_out = self.item_until_june("Glutamex Vial")
        stopped = self.item_until_june("Oldacor 10", left=5)
        self.move(stopped, -5, f"{NOW}-10", "supplier_return")         # on the shelf four months, bought by nobody
        got = self.gone()
        self.assertEqual(set(got), {ran_out})
        self.assertEqual((got[ran_out]["qty"]["30"], got[ran_out]["months_counted"]), (8, 8))
        self.assertEqual((got[ran_out]["out_on"], got[ran_out]["out_before"]), ("2026-06-20", None))

    def test_one_month_there_without_a_sale_is_not_yet_a_stop_two_are(self):
        self.starts("2026-05-01")
        one, two = self.item_until_june("One", left=5), self.item_until_june("Two", left=5)
        self.move(one, -5, "2026-08-02", "damage")
        self.move(two, -5, "2026-09-02", "damage")
        got = self.gone()
        self.assertEqual(set(got), {one})
        self.assertEqual(got[one]["months_counted"], 9)                # July was there and sold nothing: a month of 0

    def test_a_month_with_an_empty_shelf_does_not_count(self):
        self.starts("2025-11-01")                                      # every month is the program's own
        empty, there = self.item("Empty"), self.item("There")
        for k, mo in enumerate(MONTHS12[:9]):
            if k not in (2, 3):
                self.sell(empty, 4, f"{mo}-20")
                self.sell(there, 4, f"{mo}-20")
        self.move(there, 2, "2026-01-02", "purchase")                  # January and February: on the shelf, not sold
        self.move(there, -2, "2026-03-01", "damage")
        got = self.gone()
        self.assertEqual((got[empty]["months_counted"], got[empty]["avg_month"]), (7, 4.0))
        self.assertEqual((got[there]["months_counted"], got[there]["avg_month"]), (9, round(28 / 9, 2)))

    def test_a_lot_past_its_date_is_not_on_the_shelf(self):
        self.starts("2026-05-01")
        i = self.item("Shortdate")
        early = self.lot(i, "2026-07-31")
        j = self.item("Longdate")
        late = self.lot(j, "2027-07-31")
        for k, lot in ((i, early), (j, late)):
            self.history(k, SUMMER[:6])
            self.sell(k, 3, "2026-05-10")
            self.move(k, 11, "2026-06-08", "purchase", lot)
            self.move(k, -6, "2026-06-20", "sale", lot)
            self.move(k, -5, f"{NOW}-10", "damage", lot)
        got = self.gone()
        self.assertEqual(set(got), {i})                                # one month there; the other one stood for four
        self.assertEqual(got[i]["out_on"], "2026-07-31")               # the last day it could be sold

    def test_a_hospitals_lot_and_a_recalled_one_are_not_the_pharmacys_shelf(self):
        self.starts("2026-05-01")
        shared, recalled = self.item_until_june("Shared"), self.item_until_june("Recalled")
        self.move(shared, 40, "2026-06-01", "purchase", self.lot(shared, "2028-01-31", owner="hospital"))
        bad = self.lot(recalled, "2028-01-31")
        self.move(recalled, 40, "2026-06-01", "purchase", bad)
        self.db.conn.execute("PRAGMA foreign_keys=OFF")
        with self.db.transaction():
            self.db.execute("INSERT INTO recall_matches (id, org_id, notice_item_id, item_id, batch_id, match_basis,"
                            " qty_in_stock, status) VALUES (?,?,'x',?,?,'batch_only',40,'confirmed')",
                            (new_id(), self.ctx.org_id, recalled, bad))
        self.db.conn.execute("PRAGMA foreign_keys=ON")
        got = self.gone()
        for i in (shared, recalled):
            self.assertEqual((got[i]["on_hand"], got[i]["months_counted"], got[i]["out_on"]), (0, 8, "2026-06-20"))

    def test_each_branch_has_its_own_shelf(self):
        self.starts("2026-05-01")
        i = self.item_until_june("Two Shops")
        with self.db.transaction():
            self.db.execute("INSERT INTO branches (id, org_id, name) VALUES ('br2',?,'فرع آخر')", (self.ctx.org_id,))
        self.plan()
        with self.db.transaction():                                    # the other branch has it, and sold one in October
            inv.post_movement(self.db, self.ctx, item_id=i, qty_delta=9, movement_type="purchase", branch_id="br2")
            self.db.execute("INSERT INTO stock_movements (id, org_id, branch_id, item_id, qty_delta, movement_type, ref_type,"
                            " ref_id, created_at) VALUES (?,?,'br2',?,-1,'sale','sale','s','2026-10-05T10:00:00.000Z')",
                            (new_id(), self.ctx.org_id, i))
        r = self.gone()[i]
        self.assertEqual((r["units"], r["out_on"]), (list(SUMMER), "2026-06-20"))
        self.assertEqual(self.plan(ctx=replace(self.ctx, branch_id="br2"))["sold_out"], [])

    def test_nothing_since_the_program_started(self):
        i = self.item("Before Us")
        self.history(i, SUMMER)
        self.assertEqual([self.gone()[i][k] for k in ("out_on", "out_before")], [None, None])     # no sale here yet
        self.starts(f"{NOW}-03")
        self.assertEqual([self.gone()[i][k] for k in ("out_on", "out_before")], [None, f"{NOW}-03"])


class TestTheShelfDayByDay(SoldOutBase):
    def test_reading_back_from_today_is_the_ledger_replayed_day_by_day(self):
        """_on_shelf() starts from today's balances and reads only the movements it needs. The slow way, here, replays the
        whole of a random ledger one day after the other: the same days on the shelf, the same day it ran out."""
        rnd, tz = random.Random(11), pharmacy_tz()
        items, info, rows = [self.item(f"Random {n}") for n in range(12)], {"": ("9999", True)}, []
        for i in items:
            side = [""]
            for n in range(3):
                date_, owner = (date(2026, 2, 1) + timedelta(days=rnd.randrange(400))).isoformat(), n and "pharmacy"
                side.append(self.lot(i, date_, owner=owner or "hospital"))
                info[side[-1]] = (date_, bool(owner))
            t, have = datetime(2025, 12, 1, 9, tzinfo=timezone.utc) + timedelta(hours=rnd.randrange(400)), {}
            while t.date() < TODAY:
                lot, n = rnd.choice(side), rnd.randint(1, 5)
                n, kind = (n, "purchase") if rnd.random() < .4 else (-min(n, have.get(lot, 0)), rnd.choice(("sale", "damage")))
                if n:
                    have[lot] = have.get(lot, 0) + n
                    rows.append((t, i, lot, n))
                    self.move(i, n, t.date().isoformat(), kind, lot or None, hour=f"{t:%H:%M}")
                t += timedelta(hours=rnd.choice((2, 21, 70, 300, 900)))
        self.plan()                                                       # writes the ledger
        cut = demand.cutoff(self.db, self.ctx)
        first_sale, seen = datetime.fromisoformat(cut), 0

        def replay(item, first):
            """(the days from `first` on with something to sell, what is left to sell today)"""
            mine = [(t.astimezone(tz).replace(tzinfo=None), lot, n) for t, i, lot, n in sorted(rows, key=lambda r: r[0])
                    if i == item and info[lot][1]]
            have, days, d = {}, set(), date(2025, 12, 1)

            def left(day):
                return sum(n for lot, n in have.items() if info[lot][0] >= day.isoformat())
            while d <= TODAY:
                of_day = [m for m in mine if m[0].date() == d]
                for t, lot, n in of_day:                                  # the first day begins with the first sale
                    if d == first_sale.date() and t < first_sale:
                        have[lot] = have.get(lot, 0) + n
                there = left(d) > 0
                for t, lot, n in of_day:
                    if d != first_sale.date() or t >= first_sale:
                        have[lot] = have.get(lot, 0) + n
                        there = there or left(d) > 0
                if there and d >= first:
                    days.add(d.toordinal())
                d += timedelta(days=1)
            return days, left(TODAY)
        for ask in (date(2025, 11, 1), date(2026, 3, 1), date(2026, 8, 1), date(2026, 11, 1)):
            got = sold_out._on_shelf(self.db, self.ctx, {i: ask.toordinal() for i in items}, cut, {}, TODAY)
            for i in items:
                known, spans, ran_out = got[i]
                self.assertEqual(known, max(ask, first_sale.date()).toordinal())
                want, left_now = replay(i, max(ask, first_sale.date()))
                days = [d for a, b in spans for d in range(a, b)]
                self.assertEqual((len(days), set(days)), (len(want), want))
                self.assertEqual(ran_out, max(want) if want and left_now <= 0 else None)
                seen += len(want)
        self.assertGreater(seen, 2000)


class TestTheOldArchive(SoldOutBase, ArchiveBase):
    """Before the program's first sale only what is certain counts: the stock that sale found on the shelf had been there
    since the item's last purchase line in the archive."""
    def setUp(self):
        super().setUp()
        card.set_shortage(self.db, self.ctx, self.it, False)
        with closing(sqlite3.connect(self.path)) as con, con:         # a box line of the old program: one box sold
            have = {r[1] for r in con.execute("PRAGMA table_info(e_Sales_details)")}
            for c in {"sale_unit", "sale_unit_change", "sell_price"} - have:
                con.execute(f"ALTER TABLE e_Sales_details ADD COLUMN {c} TEXT")
            for n, mo in enumerate(MONTHS12[:7]):
                con.execute("INSERT INTO e_Sales_header (sales_id, insert_date) VALUES (?,?)", (n, f"{mo}-15 12:00:00"))
                con.execute("INSERT INTO e_Sales_details (sales_id, product_id, amount, back_amount, sale_unit,"
                            " sale_unit_change, sell_price) VALUES (?,'901','1','0','1','1','110.00')", (n,))

    def left_at_the_move(self, expiry="2028-01-31"):
        lot = self.lot(self.it, expiry)
        self.move(self.it, 8, "2026-11-20", "opening", lot, hour="06:00")
        self.starts("2026-11-20")
        self.move(self.it, -8, "2026-11-21", "supplier_return", lot)

    def bought(self, day):
        self.old_buy("7", days_ago=(TODAY - date.fromisoformat(day)).days)

    def test_what_stood_there_since_its_last_purchase_stopped(self):
        self.bought("2026-05-10")
        self.left_at_the_move()
        self.assertEqual(self.gone(), {})                             # June to October: there, and nobody bought it

    def test_without_that_purchase_line_nothing_is_certain(self):
        self.left_at_the_move()
        r = self.gone()[self.it]
        self.assertEqual((r["months_counted"], r["qty"]["30"], r["out_on"]), (7, 1, "2026-11-21"))
        self.assertEqual(r["last_month"], "2026-05")

    def test_a_later_invoice_of_the_programs_own_makes_it_uncertain_again(self):
        self.bought("2026-05-10")                                     # was this what stood there, or did more come later?
        self.buy(self.it, self.s1, days_ago=60)
        self.left_at_the_move()
        self.assertEqual(self.gone()[self.it]["months_counted"], 7)

    def test_nothing_was_left_at_the_move(self):
        self.bought("2026-05-10")
        self.starts("2026-11-20")
        self.assertEqual([self.gone()[self.it][k] for k in ("months_counted", "out_before")], [7, "2026-11-20"])

    def test_a_lot_that_died_on_the_shelf_stood_there_until_its_date(self):
        self.bought("2026-05-10")
        self.left_at_the_move("2026-06-30")                           # one month there: not a stop yet
        r = self.gone()[self.it]
        self.assertEqual((r["months_counted"], r["out_on"]), (8, "2026-06-30"))


class TestSuppliersAndCosts(SoldOutBase):
    KEYS = ("suppliers", "best", "last", "flags", "implausible_discount", "public_price", "pack_size")

    def test_the_supplier_is_the_one_the_plan_would_name(self):
        pp.set_discount_ceiling(self.db, self.ctx, enabled=True)
        ran_out, asked = self.item("Same A", public_price=31000), self.item("Same B", public_price=31000)
        s3 = cat.create_supplier(self.db, self.ctx, name="مورد ج")
        for i in (ran_out, asked):
            self.history(i, SUMMER)
            self.buy(i, self.s1, public=31000, net=24000, days_ago=40, raw="n")
            self.buy(i, self.s2, public=31000, net=26000, bonus=2, days_ago=9, raw="n")
            self.buy(i, s3, public=31000, net=300, days_ago=3, raw="n")                # a slip: 99%
        card.set_shortage(self.db, self.ctx, asked, True)
        out = self.plan()
        a = next(r for r in out["sold_out"] if r["item_id"] == ran_out)
        b = next(r for r in out["rows"] if r["item_id"] == asked)

        def shape(r):
            r = {k: r[k] for k in self.KEYS}
            r["last"] = {k: v for k, v in r["last"].items() if k not in ("inv", "invoice_no")}
            return r
        self.assertEqual(shape(a), shape(b))
        self.assertEqual((a["best"]["supplier_id"], a["best"]["discount_bp"]), (self.s2, 3011))
        self.assertTrue(a["implausible_discount"])
        self.assertTrue(any("خصم غير منطقي" in x for x in a["reasons"]))
        self.assertIn("expensive", a["flags"])

    def test_no_discount_without_the_cost_permission(self):
        i = self.item("Costly")
        self.history(i, SUMMER)
        self.buy(i, self.s1, net=4000)
        staff = replace(self.ctx, permissions=self.ctx.permissions - {"costs.read"})
        r = self.gone(ctx=staff)[i]
        self.assertIsNone(r["best"])
        self.assertEqual([(s["supplier"], s["discount_bp"], s["unit_net_price"]) for s in r["suppliers"]],
                         [("مورد أ", None, None)])
        self.assertEqual(self.gone()[i]["best"]["discount_bp"], 2000)

    def test_the_dearest_comes_first(self):
        cheap, dear = self.item("Aaa", public_price=1000), self.item("Zzz", public_price=9000)
        for i in (cheap, dear):
            self.history(i, SUMMER)
        self.assertEqual(list(self.gone()), [dear, cheap])


# What the plan answered to seed() on the commit before this switch existed (ids written as names, the times left out).
BEFORE = (
    '{"rows": [{"unsure_raw": null, "item_id": "reg", "code": "R-1", "label": "Regular Tab", "pack_size": 2,'
    ' "public_price": 5000, "on_hand": 5, "arrived": 6, "on_order": 0, "expired": 0,'
    ' "units": [30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30], "avg_month": 30.0, "class": "regular",'
    ' "qty": {"7": 0, "14": 2, "30": 10}, "asked": false, "shown": true, "supply": false, "flags": [],'
    ' "implausible_discount": false, "open_box": false, "keep_box": null, "suppliers": [{"supplier_id": "s1",'
    ' "supplier": "مورد أ", "active": true, "discount_bp": 3167, "date": "2026-11-17", "source": "program",'
    ' "estock_supplier_id": null, "bonus": 2, "unit_net_price": 4100, "implausible": null, "prev_bp": null,'
    ' "kind": "other"}], "best": {"supplier_id": "s1", "supplier": "مورد أ", "active": true, "discount_bp": 3167,'
    ' "date": "2026-11-17", "source": "program", "estock_supplier_id": null, "bonus": 2, "unit_net_price": 4100,'
    ' "implausible": null, "prev_bp": null, "kind": "other"}, "last": {"supplier_id": "s1", "supplier": "مورد أ",'
    ' "date": "2026-11-17", "qty": 10, "bonus": 2, "public_price": 5000, "unit_net_price": 4100,'
    ' "source": "program", "inv": "inv", "raw_name": "x", "invoice_no": "inv", "active": true,'
    ' "discount_bp": 3167, "unsure": false}, "reasons": ["منتظم: اتباع في 12 شهر من 12 (3 من آخر 3)",'
    ' "متوسط الشهر 15.0 علبة", "وصل ومش متسجل: 6 وحدة"]}, {"unsure_raw": null, "item_id": "gone", "code": null,'
    ' "label": "Gone Cap", "pack_size": 1, "public_price": 5000, "on_hand": 0, "arrived": 0, "on_order": 0,'
    ' "expired": 0, "units": [6, 6, 15, 12, 12, 3, 3, 6, 0, 0, 0, 0], "avg_month": 1.5, "class": "irregular",'
    ' "qty": {"7": 1, "14": 1, "30": 2}, "asked": false, "shown": false, "supply": false, "flags": [],'
    ' "implausible_discount": false, "open_box": false, "keep_box": null, "suppliers": [], "best": null,'
    ' "last": null, "reasons": ["متقطع: اتباع في 8 شهر من 12 (0 من آخر 3)", "متوسط الشهر 1.5 علبة"]}],'
    ' "months": ["2025-11", "2025-12", "2026-01", "2026-02", "2026-03", "2026-04", "2026-05", "2026-06",'
    ' "2026-07", "2026-08", "2026-09", "2026-10"], "periods": [7, 14, 30], "period_default": 7,'
    ' "counts": {"regular": 1, "semi": 0, "irregular": 1, "dead": 0, "hidden": 1}, "ask_about": [],'
    ' "check_names": [], "expensive_from": 30000, "keep_box": {"enabled": false, "can_switch": true,'
    ' "can_pick": true, "own": 0}, "check_discounts": [], "discount_ceiling_bp": null, "suppliers": [{"id": "s1",'
    ' "name": "مورد أ", "kind": "other"}], "all_suppliers": [{"id": "s1", "name": "مورد أ"}, {"id": "s2",'
    ' "name": "مورد ب"}], "shown_ids": 2, "estock_archive": false}')


class TestTheSwitch(PlanBase):
    def seed(self) -> dict:
        reg, gone = self.item("Regular Tab", pack_size=2, code="R-1"), self.item("Gone Cap")
        self.months(reg, dict.fromkeys(MONTHS12, 30))
        self.months(gone, {m: u for m, u in zip(MONTHS12, SUMMER) if u})
        self.stock(reg, 5)
        inv_id = self.buy(reg, self.s1, public=5000, net=4100, bonus=2, days_ago=5)
        self.buy(reg, self.s1, qty=3, status="draft", days_ago=0)
        return {reg: "reg", gone: "gone", self.s1: "s1", self.s2: "s2", inv_id: "inv"}

    @staticmethod
    def text(answer, names=None, only=None) -> str:
        """The answer as it is sent, without the times (never the same twice)."""
        answer = {k: v for k, v in answer.items() if k != "timings_ms" and (only is None or k in only)}
        if only is not None:
            answer["rows"] = [{k: v for k, v in r.items() if k in only["rows"][0]} for r in answer["rows"]]
        out = json.dumps(answer, ensure_ascii=False)
        for k, v in (names or {}).items():
            out = out.replace(k, v)
        return out

    def test_off_the_answer_is_byte_for_byte_what_it_was(self):
        names = self.seed()
        self.assertFalse(sold_out.enabled(self.db, self.ctx.org_id))                   # off until the owner turns it on
        off = {s: self.plan(scope=s) for s in ("default", "all")}
        # against the code before the switch: every key it had, in its order, with its value (a key another change
        # adds later is that change's own business), and nothing of this list beside them
        self.assertEqual(self.text(off["all"], names, only=json.loads(BEFORE)), BEFORE)
        self.assertNotIn("sold_out", off["all"])
        sold_out.set_enabled(self.db, self.ctx, True)
        for s, before in off.items():
            on = self.plan(scope=s)
            self.assertEqual([r["label"] for r in on.pop("sold_out")], ["Gone Cap"])
            self.assertEqual(self.text(on), self.text(before))                         # the list is all it adds
        sold_out.set_enabled(self.db, self.ctx, False)
        for s, before in off.items():
            self.assertEqual(self.text(self.plan(scope=s)), self.text(before))

    def test_who_may(self):
        accounts.add_user(self.db, self.ctx, username="mgr2", full_name="m", password="Invented-Pass-2026",
                          role_code="manager")
        with self.assertRaises(Forbidden):
            sold_out.set_enabled(self.db, self.login("mgr2", "Invented-Pass-2026"), True)
        manager = replace(self.ctx, role_code="manager")                               # settings.manage, not the owner
        no_settings = replace(self.ctx, permissions=self.ctx.permissions - {"settings.manage"})        # and the other way
        for who in (manager, no_settings):
            with self.assertRaises(Forbidden):
                sold_out.set_enabled(self.db, who, True)
        for bad in ("yes", 1, None):
            with self.assertRaises(ValidationFailed):
                sold_out.set_enabled(self.db, self.ctx, bad)
        self.assertFalse(sold_out.enabled(self.db, self.ctx.org_id))
        self.assertEqual(sold_out.set_enabled(self.db, self.ctx, True), {"enabled": True})
        self.assertEqual(sold_out.set_enabled(self.db, self.ctx, True), {"enabled": True})
        a = self.db.all("SELECT before_json, after_json FROM audit_log WHERE action='settings.purchase_sold_out'")
        self.assertEqual([(json.loads(r["before_json"]), json.loads(r["after_json"])) for r in a],
                         [({"enabled": False}, {"enabled": True})])                    # one change, one record

    def test_a_damaged_setting_reads_as_off(self):
        for bad in ("[]", "{", '{"enabled": 1}', "null"):
            with self.db.transaction():
                self.db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?,?,?) ON CONFLICT(org_id, key)"
                                " DO UPDATE SET value=excluded.value", (self.ctx.org_id, sold_out.KEY, bad))
            self.assertFalse(sold_out.enabled(self.db, self.ctx.org_id))

    def test_reading_it_writes_nothing_and_asks_no_question_per_item(self):
        self.seed()
        sold_out.set_enabled(self.db, self.ctx, True)

        def asked():
            real, n = {k: getattr(self.db, k) for k in ("one", "all")}, []
            with mock.patch.object(self.db, "one", side_effect=lambda *a: n.append(a) or real["one"](*a)), \
                    mock.patch.object(self.db, "all", side_effect=lambda *a: n.append(a) or real["all"](*a)):
                self.plan()
            return len(n)
        before, first = self.db.conn.total_changes, asked()
        self.assertEqual(self.db.conn.total_changes, before)
        for n in range(8):
            self.months(self.item(f"More {n}"), {m: 1 for m in MONTHS12[:6]})
        self.assertEqual((asked(), len(self.plan()["sold_out"])), (first, 9))


SCREEN = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, item, lang, shot] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async (l) => { const { user, organization } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 }));
    await fetch('/api/me/prefs', { method: 'PUT', headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ lang: l }) }); }, lang);
  const errors = []; p.on('pageerror', (e) => errors.push(String(e)));
  await p.setViewportSize({ width: 1366, height: 900 });
  await p.goto(base + '/#/procurement'); await p.reload();
  await p.waitForSelector('#prSoldTog');
  const row = `#prSoldBody tr[data-id="${item}"]`, out = {};
  const over = () => p.evaluate(() => document.documentElement.scrollWidth - innerWidth);
  const order = () => p.evaluate(async () => (await (await fetch('/api/procurement/draft')).json()).lines);
  out.off = await p.locator('#prSoldSw').innerText();
  out.hidden = await p.locator('#prSold').isHidden();
  await p.click('#prSoldTog');
  await p.waitForSelector(row);
  out.on = await p.locator('#prSoldSw').innerText();
  out.row = await p.locator(row).innerText();
  await p.click('#prAddAll');                                   // the plan's own «add all» leaves this list alone
  await p.waitForTimeout(900);                                  // longer than the screen waits before it saves the order
  out.untouched = await order();
  out.before = await p.locator('#prOrder .prDel').count();
  await p.selectOption('#prPeriod', '30');
  out.month = await p.inputValue(`${row} .prQty`);
  out.wide = await over();
  if (shot) await p.screenshot({ path: shot + '.png', fullPage: true });
  await p.setViewportSize({ width: 390, height: 844 });
  await p.waitForTimeout(200);
  out.narrow = await over();
  out.inside = await p.locator(`${row} .prAdd`).evaluate((b) => { const r = b.getBoundingClientRect(); return r.left >= 0 && r.right <= innerWidth && r.height >= 32; });
  if (shot) { await p.locator('#prSold').screenshot({ path: shot + '-phone.png' }); }
  await p.click(`${row} .prAdd`);
  await p.waitForFunction((i) => document.querySelector(`#prOrder .prDel[data-id="${i}"]`), item);
  for (let k = 0; k < 50 && !(await order())[item]; k++) await p.waitForTimeout(100);
  out.added = (await order())[item];
  await p.check('#prAll'); await p.click('#prForm button[type=submit]');
  await p.waitForFunction(() => document.querySelector('#prBody tr.muted'));
  out.once = await p.locator(`.prAdd[data-id="${item}"]`).count();
  out.text = await p.locator('#prSold').innerText() + '\n' + await p.locator('#prSoldSw').innerText();
  out.errors = errors;
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestScreen(APICase):
    SHOT = ""

    def setUp(self):
        super().setUp()
        months, d = [], local_today().replace(day=1)
        for _ in range(12):
            end = d - timedelta(days=1)
            d = end.replace(day=1)
            months.append((d.isoformat(), end.isoformat()))
        self.it = cat.create_item(self.db, self.ctx, {"name_en": "Glutamex Vial", "name_ar": "Glutamex", "public_price": 5000,
                                                      "code": "G-1"})
        rare = cat.create_item(self.db, self.ctx, {"name_en": "Rare Cream", "public_price": 2000})
        self.reg = cat.create_item(self.db, self.ctx, {"name_en": "Regular Tab", "public_price": 2000})
        sup = cat.create_supplier(self.db, self.ctx, name="Invented Supplier")
        with self.db.transaction():
            self.db.execute("UPDATE suppliers SET name='Other Supplier' WHERE id<>?", (sup,))    # English names only
            for item, units in ((self.it, SUMMER), (rare, (0,) * 11 + (1,)), (self.reg, (4,) * 12)):
                for (start, end), u in zip(reversed(months), units):
                    if u:
                        self.db.execute("INSERT INTO consumption_history (id, org_id, branch_id, item_id, period_start,"
                                        " period_end, qty_base, source) VALUES (?,?,?,?,?,?,?,'manual')",
                                        (new_id(), self.ctx.org_id, self.ctx.branch_id, item, start, end, u))
            at = (local_today() - timedelta(days=150)).isoformat() + "T10:00:00.000Z"
            self.db.execute("INSERT INTO purchase_invoices (id, org_id, branch_id, supplier_id, invoice_no, invoice_date,"
                            " status, source_type, approved_at, created_at) VALUES ('pi',?,?,?,'5',?,'approved','manual',?,?)",
                            (self.ctx.org_id, self.ctx.branch_id, sup, at[:10], at, at))
            for n, (item, net) in enumerate(((self.it, 4000), (self.reg, 1700))):
                self.db.execute("INSERT INTO purchase_invoice_lines (id, invoice_id, org_id, line_no, raw_name, item_id,"
                                " qty, bonus_qty, public_price, unit_net_price, match_status, match_method)"
                                " VALUES (?,'pi',?,?,'x',?,10,0,?,?,'confirmed','manual')",
                                (f"pl{n}", self.ctx.org_id, n + 1, item, 5000 - 3000 * n, net))
        self.sup = sup

    def test_the_owner_turns_it_on_and_adds_one_row_himself(self):
        out = run_node(self, SCREEN, "owner", OWNER_PW, self.it, "ar", self.SHOT)
        self.assertEqual(out["errors"], [])
        self.assertIn("مغلقة", out["off"])
        self.assertTrue(out["hidden"])
        self.assertIn("تعمل", out["on"])
        for words in ("GLUTAMEX VIAL", "G-1", "بيع في 8 من آخر 12 شهرًا", "Invented Supplier: 20.00%"):
            self.assertIn(words, out["row"])
        self.assertEqual((list(out["untouched"]), out["before"]), ([self.reg], 1))     # nothing enters by itself
        self.assertEqual(out["month"], "8")                                            # the chosen days: a month
        self.assertEqual((out["added"]["packs"], out["added"]["supplier_id"]), (8, self.sup))
        self.assertEqual(out["once"], 1)                                               # never a second row in the table
        self.assertLessEqual(max(out["wide"], out["narrow"]), 0)
        self.assertTrue(out["inside"])
        self.http_login()
        self.assertEqual(self.c.post("/api/procurement/sold-out", json={"enabled": "x"}, headers=H).status_code, 422)
        self.assertEqual(self.c.post("/api/procurement/sold-out", json={"enabled": False}, headers=H).json(),
                         {"enabled": False})
        self.assertNotIn("sold_out", self.c.get("/api/procurement/plan", headers=H).json())

    def test_the_english_screen(self):
        out = run_node(self, SCREEN, "owner", OWNER_PW, self.it, "en")
        self.assertEqual(out["errors"], [])
        self.assertEqual([x for x in out["text"].split("\n") if any("\u0600" <= c <= "\u06ff" for c in x)], [])
        self.assertIn("Sold in 8 of the last 12 months", out["row"])
