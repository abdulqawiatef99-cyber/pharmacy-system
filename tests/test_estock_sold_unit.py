"""An E-Stock sale line counts the unit that was SOLD, never a box by default (synthetic data only).

The owner, 22/12/2026, on the order the plan made: an item sold by the sachet, with a full box and an open one on
the shelf, was asked for again. The demand had read «3 sachets» as three boxes of 24. On the pharmacy's own history
the reading below came to what was really bought in the same months; the old one came to twice that."""
from datetime import date, datetime, timedelta
from decimal import Decimal

from app.core import audit
from app.core.errors import Conflict, ValidationFailed
from app.dataimport import estock_history as eh
from app.dataimport.estock_units import SoldUnits
from app.procurement import demand
from app.procurement import purchase_plan as pp
from app.sales import contracts, estock_returns as er
from app.sales.cash import CashDrawer
from tests.test_estock_db_import import Base, base_tables, product, stock_row

TODAY = date(2026, 11, 22)
BOX, SACHET = ("1", 1), ("2", 24)                  # (sale_unit, how many of it in a box)
PER_BOX = lambda per, small: str(per)              # noqa: E731 - the column counts sold units in a box
SMALLEST = lambda per, small: str(small // per)    # noqa: E731 - or smallest units in the sold unit
ALWAYS_ONE = lambda per, small: "1"                # noqa: E731 - or it says nothing


def sale(t, sid, pid, amount, unit, price, *, cost="", at="2026-11-10T11:00:00.000", factor=PER_BOX, small=24, **line):
    """One invoice of one line: `amount` of `unit` at that unit's price."""
    name, per = unit
    total = Decimal(amount) * Decimal(price)
    t["Sales_header"].append({"sales_id": str(sid), "store_id": "1", "customer_id": "1", "total_bill_net": f"{total:.4f}",
                              "bill_cash": f"{total:.4f}", "network_money": "0", "money_change": "0", "insert_date": at,
                              "ticket_name": "", "ticket_id": "", "ticket_num": ""})
    row = {"branch_id": "3", "details_id": "1", "sales_id": str(sid), "product_id": str(pid), "amount": str(amount),
           "sale_unit": name, "sell_price": price, "buy_price": cost, "total_sell": f"{total:.4f}", "counter_id": "9",
           "exp_date": "2028-03-01T00:00:00", "insert_date": at, **line}
    if factor:
        row["sale_unit_change"] = factor(per, small)
    t["Branches_sales_details"].append(row)


def back(t, sid, pid, amount, money, **doc):
    """One of E-Stock's own return documents: it names the invoice and the product, never the line, and its back_price is
    the money of all that came back (2 strips at 23.00 are 46.00, on every document of the pharmacy's history)."""
    n = str(len(t["Back_sales_header"]) + 1)
    t["Back_sales_header"].append({"back_sales_id": n, "sales_id": str(sid), "customer_id": "1", "total_bill_net": money,
                                   "insert_date": "2026-11-11T10:00:00.000"})
    t["Back_Sales_details"].append({"back_sales_id": n, "sales_id": str(sid), "product_id": str(pid),
                                    "back_amount": str(amount), **doc})


def archive(factor=PER_BOX, votes=25):
    """A 24-sachet box at 288.00 (a sachet at 12.00), and other items sold often enough for the column to be read."""
    t = base_tables()
    t["Sales_header"], t["Branches_sales_details"], t["Back_sales_header"], t["Back_Sales_details"] = [], [], [], []
    t["Products"] += [
        product(10, "200", "Testviscon 24 sach", product_unit2="2", product_unit1_2="24", sell_price="288.0000",
                buy_price="227.5200"),
        product(11, "201", "Testofen 30 tab", product_unit2="2", product_unit3="3", product_unit1_2="3",
                product_unit1_3="30", sell_price="90.0000", buy_price="70.0000")]
    t["Product_Amount"].append(stock_row(20, 10, 1, "1.5833333333333333", "227.5200", "2028-03-01T00:00:00"))
    for n in range(votes):
        unit, price = (BOX, "90.0000") if n % 3 else (("2", 3), "30.0000")
        sale(t, 900 + n, 11, 1, unit, price, at="2026-03-05T10:00:00.000", factor=factor, small=30)
    return t


class Case(Base):
    def months(self, t, code="200"):
        self.assertTrue(self.run_import(tables=t)["ok"])
        demand._cache.clear()
        m = demand.monthly(self.db, self.ctx, today=TODAY)
        self.read_as = m.get("estock_units") or {}
        return {k: v["units"] for k, v in m["items"].get(self.item(code)["id"], {}).items()}


class TestTheOrdersDemand(Case):
    def test_sachets_strips_and_boxes_each_count_as_what_they_are(self):
        for factor, reading in ((PER_BOX, "per_box"), (SMALLEST, "smallest"), (ALWAYS_ONE, "price"), (None, "price")):
            with self.subTest(reading):
                self.tearDown()
                self.setUp()
                t = archive(factor)
                sale(t, 1, 10, 3, SACHET, "12.0000", cost="9.4800", factor=factor)
                sale(t, 2, 10, 1, SACHET, "12.0000", cost="9.4800", factor=factor)
                sale(t, 3, 10, 1, BOX, "288.0000", cost="227.5200", factor=factor)
                sale(t, 4, 10, 2, SACHET, "9.4800", cost="9.4800", factor=factor)       # sold at cost: still sachets
                sale(t, 5, 11, 2, ("3", 30), "3.0000", factor=factor, small=30)         # two tablets of 30
                self.assertEqual(self.months(t), {"2026-11": 3 + 1 + 24 + 2})
                self.assertEqual(self.read_as.get("reading"), reading)
                per = demand.monthly(self.db, self.ctx, today=TODAY)["items"][self.item("201")["id"]]
                self.assertEqual({k: v["units"] for k, v in per.items()}, {"2026-03": 9 * 10 + 16 * 30, "2026-11": 2})

    def test_the_column_settles_what_an_old_price_cannot(self):
        """Two strips a box, and the price has gone up by 60% since: 50.00 was a whole box then, 80.00 now, a strip
        40.00. By the price alone 50.00 reads as a strip."""
        for factor in (PER_BOX, SMALLEST):
            with self.subTest(factor(2, 2)):
                self.tearDown()
                self.setUp()
                t = archive(factor)
                t["Products"].append(product(12, "202", "Testalone 20 tab", product_unit2="2", product_unit1_2="2",
                                             sell_price="80.0000", buy_price="60.0000"))
                sale(t, 1, 12, 1, BOX, "50.0000", factor=factor, small=2)
                sale(t, 2, 12, 1, ("2", 2), "25.0000", factor=factor, small=2)
                self.assertEqual(self.months(t, "202"), {"2026-11": 2 + 1})

    def test_what_came_back_is_taken_off_in_its_own_unit(self):
        t = archive()
        sale(t, 1, 10, 5, SACHET, "12.0000", back_amount="2", back_unit_change="24")       # on the line itself
        sale(t, 2, 10, 4, SACHET, "12.0000")                                               # and by a return document
        back(t, 2, 10, 1, "12.0000")
        self.assertEqual(self.months(t), {"2026-11": (5 - 2) + (4 - 1)})

    def test_a_shelf_that_lasts_two_months_is_not_ordered_again(self):
        """The owner's own case: 38 sachets on the shelf, some 14 sold in a month."""
        t = archive()
        for m in range(12):
            at = (datetime(2026, 11, 3, 10) - timedelta(days=30 * m)).strftime("%Y-%m-%dT%H:%M:%S.000")
            for n in range(7):
                sale(t, 100 + 10 * m + n, 10, 2, SACHET, "12.0000", cost="9.4800", at=at)
        self.months(t)
        got = pp.plan(self.db, self.ctx, today=TODAY, scope="all")
        row = next((r for r in got["rows"] if r["code"] == "200"), None)
        self.assertEqual(got["estock_units"], {"reading": "per_box", "clear": 25 + 84, "agree": 25 + 84})
        self.assertIsNone(row, "38 sachets cover a month of 14: nothing to order")


class Old(Case):
    def setUp(self):
        super().setUp()
        CashDrawer(self.db).open(self.ctx, 100000)

    def ready(self, t):
        self.assertTrue(self.run_import(tables=t)["ok"])

    def lines(self, sid):
        return [(l["sold_units"], l["returned_units"]) for l in er.invoice_lines(self.db, self.ctx, str(sid))]

    def claimed(self):
        """{invoice: (quantity, money, cost)} of the old lines on the claim of the customer's contract."""
        cust = self.db.one("SELECT id, contract_id FROM customers WHERE name='أحمد تجربة'")
        kid = cust["contract_id"] or contracts.save(self.db, self.ctx, {"name": "مستشفى تجربة"})[0]["id"]
        contracts.link_customer(self.db, self.ctx, cust["id"], kid)
        return {r["invoice"]: (r["qty"], r["sale"], r["cost"]) for r in
                contracts.claim(self.db, self.ctx, kid, "2026-11-01", "2026-11-30")["lines"] if r["source"] == "estock"}


class TestWhatCameBack(Old):
    """A return is written in a unit of its own: 24 sachets sold, the box taken back as 1 (independent review of 913)."""

    def test_a_box_back_from_sachets_and_sachets_back_from_a_box(self):
        t = archive()
        sale(t, 1, 10, 48, SACHET, "12.0000", back_amount="1", back_unit_change="1", back_price="288.0000")
        sale(t, 2, 10, 1, BOX, "288.0000", back_amount="3", back_unit_change="24", back_price="36.0000")
        sale(t, 3, 10, 24, SACHET, "12.0000")
        back(t, 3, 10, 1, "288.0000", back_unit_change="1")
        sale(t, 4, 10, 1, BOX, "288.0000")
        back(t, 4, 10, 6, "72.0000", back_unit_change="24")
        sale(t, 5, 10, 1, BOX, "288.0000", back_amount="3", back_unit_change="24", back_price="12.0000")     # or each
        self.assertEqual(self.months(t), {"2026-11": 24 + 21 + 0 + 18 + 21})
        self.assertEqual([self.lines(n) for n in (1, 2, 3, 4, 5)], [[(48, 24)], [(24, 3)], [(24, 24)], [(24, 6)], [(24, 3)]])
        self.assertEqual(self.claimed(), {"1": ("24", "288.00", None), "2": ("0.875", "252.00", None),
                                          "4": ("0.75", "216.00", None), "5": ("0.875", "252.00", None)})

    def test_with_no_unit_written_its_price_or_what_was_sold_says_it(self):
        t = archive()
        sale(t, 1, 10, 24, SACHET, "12.0000")
        back(t, 1, 10, 1, "288.0000", back_price="288.0000")           # the box
        sale(t, 2, 10, 24, SACHET, "12.0000")
        back(t, 2, 10, 1, "10.8000", back_price="10.8000")             # a sachet, a tenth taken off
        sale(t, 3, 10, 3, SACHET, "12.0000")
        back(t, 3, 10, 1, "12.0000")                                   # no price: three sachets never held a box
        sale(t, 4, 10, 1, BOX, "288.0000")
        back(t, 4, 10, 3, "36.0000")                                   # and one box never held three
        sale(t, 5, 11, 1, BOX, "90.0000", small=30)
        back(t, 5, 11, 2, "60.0000", back_price="60.0000")             # two strips of three, the money of both
        sale(t, 6, 11, 6, ("2", 3), "30.0000", small=30)
        back(t, 6, 11, 2, "180.0000", back_price="180.0000")           # six strips sold, and the two boxes came back
        sale(t, 7, 11, 6, ("2", 3), "30.0000", small=30)
        back(t, 7, 11, 2, "60.0000", back_price="60.0000")             # or two of the strips
        self.ready(t)
        self.assertEqual([self.lines(n) for n in range(1, 8)],
                         [[(24, 24)], [(24, 1)], [(3, 1)], [(24, 3)], [(30, 20)], [(60, 60)], [(60, 20)]])

    def test_a_unit_the_card_has_lost_a_free_box_and_a_unit_the_money_contradicts(self):
        t = archive()
        sale(t, 1, 10, 1, BOX, "288.0000")
        back(t, 1, 10, 1, "24.0000", back_unit_change="12", back_price="24.0000")      # a strip of two sachets, then
        sale(t, 2, 11, 1, BOX, "0.0000", small=30)                                     # one free, one paid
        sale(t, 2, 11, 1, BOX, "90.0000", small=30, details_id="2")
        t["Sales_header"].pop()
        back(t, 2, 11, 1, "90.0000", back_price="90.0000")
        sale(t, 3, 10, 24, SACHET, "12.0000")
        back(t, 3, 10, 1, "12.0000", back_unit_change="1", back_price="12.0000")       # «a box» for a sachet's money
        self.ready(t)
        self.assertEqual([self.lines(n) for n in (1, 2, 3)], [[(24, 2)], [(30, 30), (30, 0)], [(None, 0)]])

    def test_nothing_is_claimed_when_the_parts_that_came_back_make_the_whole(self):
        t = archive()
        sale(t, 1, 11, 1, BOX, "90.0000", small=30, back_amount="1", back_unit_change="3", back_price="30.0000")
        back(t, 1, 11, 2, "60.0000", back_unit_change="3", back_price="60.0000")       # the line's strip is one of the two
        sale(t, 2, 11, 1, BOX, "90.0000", small=30)
        back(t, 2, 11, 1, "30.0000", back_unit_change="3", back_price="30.0000")
        self.ready(t)
        self.assertEqual(self.claimed(), {"1": ("0.333", "30.00", None), "2": ("0.667", "60.00", None)})
        er.return_items(self.db, self.ctx, "1", {"1": 10}, reason="تجربة", key="a")
        self.assertEqual(list(self.claimed()), ["2"])

    def test_a_return_that_could_be_a_box_or_a_sachet_is_not_paid_again(self):
        t = archive()
        sale(t, 1, 10, 24, SACHET, "12.0000")
        sale(t, 1, 11, 4, BOX, "90.0000", small=30, details_id="2")    # the rest of the invoice's cash
        t["Sales_header"].pop()
        t["Sales_header"][-1].update(total_bill_net="648.0000", bill_cash="648.0000")
        back(t, 1, 10, 1, "288.0000")
        self.ready(t)
        with self.assertRaises(ValidationFailed) as e:
            er.return_items(self.db, self.ctx, "1", {"1": 23}, reason="تجربة", key="a")
        self.assertEqual(e.exception.code, "fractional_line")
        self.assertEqual(er.return_items(self.db, self.ctx, "1", {"2": 30}, reason="تجربة", key="b")["refund"], 9000)


class TestAReturnOnAnOldInvoice(Old):

    def test_sachets_come_back_as_sachets_at_their_own_price_and_cost(self):
        t = archive()
        sale(t, 1, 10, 3, SACHET, "12.0000", cost="9.4800")
        self.ready(t)
        line = er.invoice_lines(self.db, self.ctx, "1")[0]
        self.assertEqual((line["sold_units"], line["net"]), (3, 3600))
        before = self.stock("200")
        with self.assertRaises(Conflict):
            er.return_items(self.db, self.ctx, "1", {line["line_key"]: 4}, reason="تجربة", key="a")
        out = er.return_items(self.db, self.ctx, "1", {line["line_key"]: 1}, reason="تجربة", key="b")
        self.assertEqual(out["refund"], 1200)
        self.assertEqual(self.stock("200") - before, 1)
        m = self.db.one("SELECT qty_delta, unit_cost FROM stock_movements WHERE ref_type='estock_sale_return'")
        self.assertEqual((m["qty_delta"], m["unit_cost"]), (1, "9.480000"))

    def stock(self, code):
        return self.db.one("SELECT coalesce(sum(qty_delta),0) q FROM stock_movements WHERE item_id=?",
                           (self.item(code)["id"],))["q"]

    def test_a_unit_that_is_only_a_guess_moves_no_stock(self):
        t = archive(None)
        sale(t, 1, 10, 3, SACHET, "40.0000", factor=None)          # neither a sachet's price nor a box's
        self.ready(t)
        line = er.invoice_lines(self.db, self.ctx, "1")[0]
        self.assertIsNone(line["sold_units"])
        with self.assertRaises(ValidationFailed) as e:
            er.return_items(self.db, self.ctx, "1", {line["line_key"]: 1}, reason="تجربة", key="a")
        self.assertEqual(e.exception.code, "fractional_line")

    def test_the_claim_takes_off_the_sachet_that_came_back(self):
        t = archive()
        sale(t, 1, 10, 3, SACHET, "12.0000", cost="9.4800")
        self.ready(t)
        er.return_items(self.db, self.ctx, "1", {"1": 1}, reason="تجربة", key="b")
        self.assertEqual(self.claimed(), {"1": ("2", "24.00", "18.96")})

    def test_a_return_recorded_before_the_unit_was_read_counts_what_really_came_back(self):
        """One sachet of three, as the program wrote it until 22/12/2026: 24 units of 72."""
        t = archive()
        sale(t, 1, 10, 3, SACHET, "12.0000", cost="9.4800")
        self.ready(t)
        with self.db.transaction():
            audit.record(self.db, self.ctx, er.ACTION, "estock_sale", "1", after={
                "return_id": "r", "refund": 1200, "parts": {"account": 0, "cash": 1200, "card": 0}, "lines": {"1": 24},
                "key": "old", "line_refunds": {"1": 1200}})
        self.assertEqual(self.lines(1), [(3, 1)])
        self.assertEqual([er.returned_units({"lines": {"1": n}}, "1", 24) for n in (1, 24, 25)], [1, 1, 2])
        self.assertEqual(self.claimed(), {"1": ("2", "24.00", "18.96")})
        self.assertEqual(er.return_items(self.db, self.ctx, "1", {"1": 2}, reason="تجربة", key="new")["refund"], 2400)
        self.assertEqual((self.lines(1), self.claimed()), ([(3, 3)], {}))


class TestTheCustomersOldItems(Old):
    def test_strips_and_boxes_of_one_item_add_up_in_boxes(self):
        t = archive(votes=0)
        sale(t, 1, 11, 1, BOX, "90.0000", small=30)
        sale(t, 2, 11, 10, ("2", 3), "30.0000", small=30)
        back(t, 2, 11, 2, "60.0000", back_price="60.0000")
        sale(t, 3, 10, 2, BOX, "288.0000")
        self.ready(t)
        cust = self.db.one("SELECT id FROM customers WHERE name='أحمد تجربة'")["id"]
        self.assertEqual([(i["item"], i["qty"], i["invoices"]) for i in eh.customer_items(self.db, self.ctx, cust)],
                         [("Testofen 30 tab", "3.67", 2), ("Testviscon 24 sach", "2", 1)])


class TestTheReading(Case):
    def units(self, t):
        self.assertTrue(self.run_import(tables=t)["ok"])
        con = eh._con(self.db, self.ctx)
        self.addCleanup(con.close)
        return SoldUnits(eh._Arch(con))

    def test_too_few_plain_lines_are_not_believed(self):
        u = self.units(archive(votes=19))
        self.assertEqual((u.reading, u.clear), (None, 19))
        self.assertEqual(u.per_box("10", "24", "12.0000", ""), (24, True))              # its price says it
        self.assertEqual(u.per_box("10", "24", "", ""), (1, False))                     # nothing says it
        self.assertEqual(u.per_box("2", "", "1.0000", ""), (1, True))                   # one unit only: a box

    def test_a_column_that_always_says_the_same_is_not_believed_because_most_sales_are_boxes(self):
        for says in (ALWAYS_ONE, lambda per, small: "30"):              # 1, or the whole box's smallest units
            with self.subTest(says(1, 30)):
                self.tearDown()
                self.setUp()
                t = archive(votes=0)
                for n in range(100):
                    unit, price = (BOX, "90.0000") if n % 20 else (("2", 3), "30.0000")
                    sale(t, 900 + n, 11, 1, unit, price, at="2026-03-05T10:00:00.000", factor=says, small=30)
                u = self.units(t)
                self.assertEqual((u.reading, u.clear), (None, 100))
                self.assertEqual(u.per_box("11", says(1, 30), "30.0000", ""), (3, True))

    def test_nine_in_ten_of_the_small_units_must_agree(self):
        for wrong, reading in ((1, "per_box"), (2, None)):
            with self.subTest(wrong=wrong):
                self.tearDown()
                self.setUp()
                t = archive(votes=0)
                for n in range(40):
                    unit, price = (BOX, "90.0000") if n >= 10 else (("2", 3), "30.0000")
                    sale(t, 900 + n, 11, 1, unit, price, at="2026-03-05T10:00:00.000", small=30,
                         factor=ALWAYS_ONE if n < wrong else PER_BOX)
                self.assertEqual(self.units(t).reading, reading)

    def test_smallest_units_are_read_on_the_card_only_while_it_still_fits(self):
        """Two strips in the box when it was sold (2 of the smallest), three of ten on the card today."""
        u = self.units(archive(SMALLEST))
        self.assertEqual(u.reading, "smallest")
        self.assertEqual(u.per_box("11", "2", "90.0000", ""), (1, True))                # 30/2 = 15: not a unit it has
        self.assertEqual(u.per_box("11", "10", "30.0000", ""), (3, True))
        self.assertEqual(u.per_box("11", "10", "90.0000", ""), (3, False))              # the price says a box

    def test_a_unit_the_card_does_not_have_is_known_only_when_the_price_agrees(self):
        u = self.units(archive())
        self.assertEqual(u.reading, "per_box")
        self.assertEqual(u.per_box("10", "7", "12.0000", ""), (7, False))               # 7 x 12.00 is no box of 288.00
        self.assertEqual(u.per_box("10", "12", "24.0000", ""), (12, True))              # sold by twos then: 12 x 24.00

    def test_an_id_with_a_decimal_point_is_the_same_item(self):
        u = self.units(archive())
        self.assertEqual(u.per_box("10.0", "24.0000", "12.0000", ""), (24, True))
