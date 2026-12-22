"""The item card's twelve months read the same source as the purchases plan (demand.monthly): an item sold in the old
E-Stock archive no longer shows nothing for the months before the move, and no sale is counted twice around the move.
Invented data; the archive is built by the real move, its lines as the old program writes them: the amount is in the
unit that was sold, at that unit's price (a box line: 1 box; a strip line: 1 strip, with the strips of a box beside it)."""
import calendar
import os
import random
import sqlite3
import stat
from contextlib import closing
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from unittest import mock

from app.catalog import card
from app.catalog import service as catalog
from app.core.clock import local_today
from app.dataimport import estock_history as eh
from app.db import new_id
from app.inventory import service as inv
from app.procurement import demand
from app.sales.cash import CashDrawer
from app.sales.service import Sales
from tests.test_estock_db_import import Base, base_tables

TODAY = date(2026, 11, 22)
SMALL = {"1": ("2", 3), "3": ("3", 14)}         # base_tables(): product 1 (code 100) by the strip, 3 (102) by the tablet


class OldSales(Base):
    def setUp(self):
        super().setUp()
        demand._cache.clear()
        self.t, self.n = base_tables(), 100
        self.box = {p["product_id"]: Decimal(p["sell_price"]) for p in self.t["Products"]}
        for name in ("Sales_header", "Branches_sales_details", "Back_Sales_details"):
            self.t[name] = []                          # only the invoices a test writes itself

    def old(self, day, product="1", *, boxes=0, small=0, back="0", box_price=None):
        """One old invoice with one line: whole boxes, or so many of the small unit. box_price: before a price rise."""
        self.n += 1
        sid, at = str(self.n), f"{day} 12:00:00.000"
        unit, per = ("1", 1) if boxes else SMALL[product]
        amount, price = boxes or small, Decimal(box_price or self.box[product]) / per
        self.t["Sales_header"].append({"sales_id": sid, "store_id": "1", "customer_id": "0", "insert_date": at,
                                       "total_bill_net": f"{amount * price:.4f}", "ticket_name": "", "ticket_id": "",
                                       "ticket_num": ""})
        self.t["Branches_sales_details"].append({
            "branch_id": "3", "details_id": f"d{sid}", "sales_id": sid, "product_id": product, "insert_date": at,
            "amount": str(amount), "sale_unit": unit, "sale_unit_change": str(per), "sell_price": f"{price:.4f}",
            "back_amount": back})
        return sid

    def moved(self):
        self.assertTrue(self.run_import(tables=self.t)["ok"])
        demand._cache.clear()

    def sold(self, code, qty, at, kind="sale", ref=None):
        """A movement of the program's own, at a time we choose."""
        with self.db.transaction():
            self.db.execute("INSERT INTO stock_movements (id, org_id, branch_id, item_id, qty_delta, movement_type,"
                            " ref_type, ref_id, created_at) VALUES (?,?,?,?,?,?,'sale',?,?)",
                            (new_id(), self.ctx.org_id, self.ctx.branch_id, self.item(code)["id"],
                             qty if kind == "sale_return" else -qty, kind, ref or new_id(), at))

    def upload(self, code, *months, qty=30):
        """Months of sales uploaded from a file, before the program could read the old archive."""
        with self.db.transaction():
            for mo in months:
                end = calendar.monthrange(int(mo[:4]), int(mo[5:]))[1]
                self.db.execute("INSERT INTO consumption_history (id, org_id, branch_id, item_id, period_start,"
                                " period_end, qty_base, source) VALUES (?,?,?,?,?,?,?,'manual')",
                                (new_id(), self.ctx.org_id, self.ctx.branch_id, self.item(code)["id"], f"{mo}-01",
                                 f"{mo}-{end}", qty))

    def card(self, code="100", ctx=None, today=TODAY):
        months = card.card(self.db, ctx or self.ctx, self.item(code)["id"], today)["monthly"]
        self.assertEqual(len(months), 12)
        return {m["month"]: (m["qty"], m["source"]) for m in months if m["qty"] or m["source"]}

    def plan_months(self, code, today=TODAY):
        m = demand.monthly(self.db, self.ctx, months=12, today=today)
        return {mo: v["units"] for mo, v in m["items"].get(self.item(code)["id"], {}).items() if v["units"]}

    def test_the_months_before_the_move_are_on_the_card(self):
        self.old("2026-03-10", boxes=2)
        self.old("2026-08-09", boxes=1)
        self.old("2025-11-20", boxes=5)                                # a year ago: outside the twelve months
        self.moved()
        self.assertEqual(self.card(), {"2026-03": (6, "import"), "2026-08": (3, "import")})        # strips: 3 a box

    def test_the_month_of_the_move_counts_each_sale_once(self):
        self.old("2026-10-10", boxes=1)
        self.old("2026-11-05", boxes=1)
        self.old("2026-11-19", boxes=1)                                # typed in both programs after the move
        self.moved()
        self.sold("100", 2, "2026-11-18T08:00:00.000Z")                # the program's first sale: the move
        self.sold("100", 1, "2026-11-20T08:00:00.000Z")
        self.assertEqual(self.card(), {"2026-10": (3, "import"), "2026-11": (3 + 2 + 1, "sales")})
        self.assertEqual(self.plan_months("100"), {"2026-10": 3, "2026-11": 6})

    def test_the_card_and_the_plan_never_say_two_figures(self):
        rnd = random.Random(3)
        self.old("2026-01-03", "77", boxes=1, box_price="10.00")       # an item the program never had, and one that
        self.old("2026-01-20", "4", boxes=1, box_price="9.00")         # only the move's own map knows: it has no code
        for _ in range(120):
            day, product = date(2026, 2, 15) + timedelta(days=rnd.randrange(278)), rnd.choice("13")
            kind = {"boxes": rnd.randint(1, 3)} if rnd.random() < .5 else {"small": rnd.randint(1, 4)}
            sid = self.old(day.isoformat(), product, **kind, back="1" if rnd.random() < .15 else "0")
            if rnd.random() < .2:                                      # an id the export wrote as a decimal number
                self.t["Branches_sales_details"][-1]["product_id"] = f"{product}.0"
            if rnd.random() < .15:                                     # some came back on a paper of their own
                self.t["Back_Sales_details"].append({"back_sales_id": "1", "sales_id": sid, "product_id": product,
                                                     "back_amount": "1"})
        self.moved()
        for code in ("100", "102"):
            self.upload(code, *demand.monthly(self.db, self.ctx, today=TODAY)["months"], qty=int(code))
        self.sold("100", 4, "2026-11-19T09:00:00.000Z", ref="s1")
        self.sold("100", 1, "2026-11-20T09:00:00.000Z", "sale_return", ref="s1")
        self.sold("102", 5, "2026-11-20T10:00:00.000Z")
        seen = {code: self.plan_months(code) for code in ("100", "101", "102", "E4")}
        for code, want in seen.items():
            self.assertEqual({mo: q for mo, (q, _) in self.card(code).items()}, want, code)
            iid = self.item(code)["id"]                                # and only what this item's card needs is read
            self.assertLessEqual(set(demand.monthly(self.db, self.ctx, today=TODAY, item_id=iid)["items"]), {iid})
        self.assertEqual((seen["101"], seen["E4"]), ({}, {"2026-01": 1}))
        for code in ("100", "102"):                                    # the archive starts on 20 January: December is
            self.assertEqual((len(seen[code]), seen[code]["2025-12"]), (11, int(code)))      # uploaded, January nobody's
        # items the archive's own map does not know are found by their code, by the card as by the plan
        path = eh.archive_path(self.db)
        os.chmod(path, stat.S_IREAD | stat.S_IWRITE)
        with closing(sqlite3.connect(path)) as con, con:
            con.execute("DELETE FROM map_items")
        demand._cache.clear()
        for code in ("100", "102"):                                    # it starts in February now, and nothing else moves
            want = {**seen[code], "2026-01": int(code)}
            self.assertEqual(self.plan_months(code), want)
            self.assertEqual({mo: q for mo, (q, _) in self.card(code).items()}, want)

    def test_a_box_sold_before_a_price_rise_is_one_figure_on_both(self):
        """What the reader learns from the whole archive holds for the card too: this box cost 75.00 when it was sold and
        140.00 now, half a box by its price alone; the other items' lines say how the old program counts its units."""
        for n in range(30):
            self.old("2026-07-05", **({"small": 1} if n % 3 == 0 else {"boxes": 1}))
        self.old("2026-08-09", "3", boxes=1, box_price="75.00")
        self.moved()
        self.assertEqual(self.plan_months("102"), {"2026-08": 14})
        self.assertEqual(self.card("102"), {"2026-08": (14, "import")})

    def test_a_return_paper_that_says_no_unit_is_read_one_way(self):
        """A box and a strip of one item on one invoice, and a paper that gives one back without saying which: the first line
        of the invoice, as it was typed, says it, to the plan and to the card."""
        def two_lines(day, first, second):
            sid = self.old(day, **first)
            self.old(day, **second)
            self.t["Sales_header"].pop()                               # the second line is of the same invoice
            self.t["Branches_sales_details"][-1]["sales_id"] = sid
            self.t["Back_Sales_details"].append({"back_sales_id": sid, "sales_id": sid, "product_id": "1", "back_amount": "1"})
        two_lines("2026-07-10", {"boxes": 2}, {"small": 1})            # 2 boxes and a strip, a box back: 7 - 3
        two_lines("2026-08-10", {"small": 2}, {"boxes": 1})            # 2 strips and a box, a strip back: 5 - 1
        two_lines("2026-09-10", {"boxes": 1}, {"small": 2})
        two_lines("2026-10-10", {"small": 1}, {"boxes": 2})
        self.moved()
        want = {"2026-07": 7 - 3, "2026-08": 5 - 1, "2026-09": 5 - 3, "2026-10": 7 - 1}
        self.assertEqual(self.plan_months("100"), want)
        self.assertEqual({mo: qty for mo, (qty, _) in self.card().items()}, want)

    def test_an_uploaded_month_counts_only_where_the_archive_does_not(self):
        self.old("2026-01-10", "77", boxes=1, box_price="10.00")       # an item the program never had: the archive's
        self.old("2026-05-10", boxes=1)                                # months start with the first one it knows
        self.moved()
        self.upload("100", "2026-02", "2026-06", "2026-05")
        self.assertEqual(self.card(), {"2026-02": (30, "import"), "2026-05": (3, "import")})
        self.assertEqual(self.plan_months("100"), {"2026-02": 30, "2026-05": 3})
        for iid in (None, self.item("100")["id"]):                     # one place says it, to the plan and to the card
            m = demand.monthly(self.db, self.ctx, today=TODAY, item_id=iid)
            self.assertEqual(m["archive_from"], "2026-05-10")

    def test_a_service_has_the_old_sales_and_its_own(self):
        """A service is sold without a stock movement: the program's own sales of it are its sale lines, also after it has
        become an ordinary item with a shelf (the other way round is refused: an item that moved is never a service)."""
        today = local_today()
        old = (today.replace(day=1) - timedelta(days=70)).replace(day=5)
        self.old(old.isoformat(), "6", boxes=2)                        # the one that came without stock
        self.moved()
        iid = self.item("E6")["id"]
        catalog.update_item(self.db, self.ctx, iid, {"is_service": 1})
        CashDrawer(self.db).open(self.ctx, 0)
        s = Sales(self.db)

        def sell(units):
            sid = s.create(self.ctx)
            d = s.add_line(self.ctx, sid, iid, units=units)
            s.complete(self.ctx, sid, paid_cash=d["total"], safety_decisions={})
        sell(2)
        want = {f"{old:%Y-%m}": (2, "import"), f"{today:%Y-%m}": (2, "sales")}
        self.assertEqual(self.card("E6", today=today), want)
        catalog.update_item(self.db, self.ctx, iid, {"is_service": 0})
        self.assertEqual(self.card("E6", today=today), want)
        with self.db.transaction():
            lot = inv.get_or_create_batch(self.db, self.ctx, iid, "L1", (today + timedelta(days=400)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=iid, qty_delta=10, batch_id=lot, movement_type="adjustment")
        sell(3)
        want[f"{today:%Y-%m}"] = (2 + 3, "sales")                      # each sale once: 2 as a service, 3 from the shelf
        self.assertEqual(self.card("E6", today=today), want)

    def test_whoever_opens_the_card_sees_them_and_no_one_elses(self):
        self.old("2026-08-09", boxes=1)
        self.moved()
        seller = replace(self.ctx, role_code="assistant", permissions=frozenset({"items.read"}))     # no purchases.read
        self.assertEqual(self.card(ctx=seller), {"2026-08": (3, "import")})
        with self.db.transaction():
            self.db.execute("INSERT INTO branches (id, org_id, name) VALUES ('br2',?,'فرع آخر')", (self.ctx.org_id,))
        self.assertEqual(self.card(ctx=replace(self.ctx, branch_id="br2")), {})       # the archive is the first branch's

    def test_it_opens_without_reading_the_whole_archive(self):
        self.old("2026-08-09", boxes=1)
        self.moved()
        self.sold("100", 2, "2026-11-19T09:00:00.000Z")
        want = {"2026-08": (3, "import"), "2026-11": (2, "sales")}
        with mock.patch.object(demand, "_archive_months", side_effect=AssertionError("the whole archive")):
            self.assertEqual(self.card(), want)
        path = eh.archive_path(self.db)
        os.chmod(path, stat.S_IREAD | stat.S_IWRITE)
        path.write_bytes(b"not a database, for the test only")          # damaged: the card opens with what it has
        del want["2026-08"]
        self.assertEqual(self.card(), want)
