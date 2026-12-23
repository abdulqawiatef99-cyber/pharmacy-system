"""The hospital's claim and what comes back of the old program's invoices.

Those invoices (E-Stock, before the program started) were claimed by hand. When some of their goods come back after the
move, from «تاريخ إي ستوك», the customer's account goes down, and the claim of that month has to go down too, as it does
for any invoice of an earlier claim. The claim read `sale_returns` only, where such a return is not written, so it asked
for the goods and nothing on the screen said so. Every name and figure here is invented."""
from datetime import date, timedelta
from unittest import mock

from app.catalog import service as cat
from app.core import audit
from app.core.errors import Conflict
from app.inventory import hospital_store
from app.reports import hikma_claim as hk
from app.sales import estock_returns as er
from app.sales.cash import CashDrawer
from app.sales.service import Sales
from tests import test_estock_db_import
from tests.helpers import today
from tests.test_estock_returns import tables


def old_invoices(own_store="الصيدليه"):
    """Of the branch with code 50: 200 (two boxes of one item, one of another), 201 and 206 (the hospital's own store; 206 names
    no lot and no expiry), 202 (paid in cash), 203 (paid in part), 205 (a few piasters). 204 is another customer's."""
    t = tables()
    t["Stores"][0]["store_name_ar"] = own_store
    t["Customer"].append({"customer_id": "50", "customer_code": "50", "customer_name_ar": "مستشفى تجربة", "deleted": "1",
                          "active": "1", "customer_current_money": "0.0000", "customer_max_money": "9999999999999.0000"})

    def head(n, total, cash="0", store="1", customer="50"):
        t["Sales_header"].append({"sales_id": n, "store_id": store, "customer_id": customer, "total_bill_net": total, "bill_cash": cash,
                                  "network_money": "0", "money_change": "0", "insert_date": "2026-10-12T10:00:00.000"})

    def line(n, sale, amount, sell, total, buy, product="1"):
        t["Branches_sales_details"].append({
            "branch_id": "3", "details_id": n, "counter_id": f"9{n}", "sales_id": sale, "product_id": product, "amount": amount,
            "sale_unit_change": "1", "sale_unit": "1", "sell_price": sell, "total_sell": total, "buy_price": buy,
            "exp_date": "2028-05-01T00:00:00", "insert_date": "2026-10-12T10:00:00.000"})

    head("200", "200.0000")
    line("20", "200", "2", "30.0000", "60.0000", "21.3500")
    line("21", "200", "1", "140.0000", "140.0000", "97.6300", product="3")
    head("201", "30.0000", store="2")
    line("22", "201", "1", "30.0000", "30.0000", "20.0000")
    head("202", "30.0000", cash="30.0000")
    line("23", "202", "1", "30.0000", "30.0000", "20.0000")
    head("203", "60.0000", cash="40.0000")
    line("24", "203", "2", "30.0000", "60.0000", "20.0000")
    head("204", "30.0000", customer="1")
    line("25", "204", "1", "30.0000", "30.0000", "20.0000")
    head("205", "0.6000")
    line("26", "205", "1", "30.0000", "0.6000", "0.4120")
    head("206", "30.0000", store="2")
    line("27", "206", "1", "30.0000", "30.0000", "20.0000")
    t["Branches_sales_details"][-1].update(counter_id="", exp_date="")
    return t


class OldReturnCase(test_estock_db_import.Base):
    STORES = ["الصيدليه"]                 # what the person chose at the move: the pharmacy's own

    def tables(self):
        return old_invoices(self.STORES[0])

    def setUp(self):
        super().setUp()
        self.assertTrue(self.run_import(tables=self.tables(), stores=self.STORES)["ok"])
        self.cust = hk.settings(self.db, self.ctx.org_id)["shibin"]["customer_id"]
        self.day = date.fromisoformat(today())

    def ago(self, days):
        return (self.day - timedelta(days=days)).isoformat()

    def give_back(self, sale, lines, on=None):
        """A return from «تاريخ إي ستوك», recorded today or on the day named."""
        with mock.patch.object(audit, "_now", (lambda: f"{on}T10:00:00.000000Z") if on else audit._now):
            return er.return_items(self.db, self.ctx, sale, lines, reason="مرتجع المستشفى", key=f"{sale}-{on}-{sorted(lines)}")

    def claim(self, since=None, until=None, **kw):
        return hk.claim(self.db, self.ctx, "shibin", since or today(), until or since or today(), **kw)

    def issue(self, since, until=None):
        r = self.claim(since, until)
        return hk.issue(self.db, self.ctx, "shibin", since, until or since, expected=r["fingerprint"])

    def lots(self, sale):
        return {r["owner"] for r in self.db.all("SELECT coalesce(b.owner,'pharmacy') owner FROM stock_movements m LEFT JOIN batches b"
                                                " ON b.id=m.batch_id WHERE m.ref_type='estock_sale_return' AND m.ref_id=?", (sale,))}

    def shelf_cost(self):
        return self.db.one("SELECT c.avg_cost v FROM item_costs c JOIN items i ON i.id=c.item_id WHERE i.code='100'")["v"]


class TestTheClaimTakesThemOff(OldReturnCase):
    def test_goods_of_the_pharmacy_their_cost_and_half_the_margin(self):
        """A box at 30.00 that cost 21.35 and one at 140.00 that cost 97.63: 170.00 at 118.98, so 144.49 comes off."""
        self.assertEqual(self.give_back("200", {"20": 3, "21": 14})["parts"], {"account": 17000, "cash": 0, "card": 0})
        r = self.claim()
        back = r["previous_returns"]
        self.assertEqual((back["value"], back["cost"], back["due"]), (17000, 11898, 14449))
        self.assertEqual((r["due"], r["total"]), (-14449, -14449))
        self.assertEqual([(x["sale_no"], x["value"]) for x in back["rows"]], [("200", 17000)])     # the screen's line and its count
        self.assertEqual(back["by_owner"], {"pharmacy": 17000, "hospital": 0})

    def test_goods_of_the_hospitals_own_store_half_the_margin_only(self):
        """30.00 that cost 20.00: 5.00 comes off, and the box goes back to the hospital's goods, not onto our shelf. The same
        for a line of the old program that names no lot and no expiry."""
        self.issue(self.ago(60))
        before = self.shelf_cost()
        for sale, line, due in (("201", "22", 500), ("206", "27", 1000)):
            self.give_back(sale, {line: 3})
            back = self.claim()["previous_returns"]
            self.assertEqual((back["due"], back["by_owner"]), (due, {"pharmacy": 0, "hospital": due * 6}))
            self.assertEqual((self.lots(sale), self.shelf_cost()), ({"hospital"}, before))

    def test_the_hospitals_goods_that_came_back_before_the_first_claim_is_recorded(self):
        """Independent review of 939: the first claim is recorded after the month's returns, so that one was recorded cannot be
        what tells a pharmacy that bills the hospital. Its store being open does, and so does its branch chosen by hand."""
        for sale, line, due, know in (
                ("201", "22", 500, lambda: hospital_store.set_enabled(self.db, self.ctx, True)),
                ("206", "27", 1000, lambda: (hospital_store.set_enabled(self.db, self.ctx, False),
                                             hk.save_settings(self.db, self.ctx, "shibin", self.cust)))):
            know()
            self.assertIsNone(self.db.one("SELECT 1 FROM hikma_claims"))
            self.give_back(sale, {line: 3}, on=self.ago(1))
            self.assertEqual((self.claim(self.ago(1))["previous_returns"]["due"], self.lots(sale)), (due, {"hospital"}))
        self.assertEqual(self.issue(self.ago(1))["saved"]["previous_returns"], 1000)      # 30.00 that cost 20.00, twice

    def test_a_pharmacy_that_bills_no_hospital_keeps_every_box_on_its_own_shelf(self):
        """No claim was ever recorded here: whatever its second store is called, the goods are its own."""
        self.give_back("201", {"22": 3})
        self.assertEqual(self.lots("201"), {"pharmacy"})
        self.issue(self.ago(60))
        self.assertEqual(self.claim()["previous_returns"]["due"], 2500)                   # they went onto our shelf: at our rule, still

    def test_goods_whose_cost_is_not_on_record_are_counted_in_the_warning(self):
        with self.db.transaction():
            self.db.execute("UPDATE items SET is_service=1 WHERE code='100'")
        self.give_back("200", {"20": 3})
        self.assertEqual(self.claim()["no_cost_lines"], 1)

    def test_what_was_paid_at_the_counter_was_never_claimed(self):
        CashDrawer(self.db).open(self.ctx, 100000)
        self.give_back("202", {"23": 3})
        r = self.claim()
        self.assertEqual((r["due"], r["previous_returns"]["rows"]), (0, []))
        self.assertEqual(self.give_back("203", {"24": 6})["parts"]["account"], 2000)      # a third of it was on the account
        self.assertEqual(self.claim()["previous_returns"]["due"], 1667)                   # 13.33 and half of 6.67

    def test_each_return_once_in_the_month_it_was_made_in(self):
        self.give_back("200", {"20": 3}, on=self.ago(40))
        self.give_back("200", {"20": 2}, on=self.ago(20))
        self.give_back("200", {"20": 1}, on=self.ago(1))                                  # the same line three times: 3, 2 and 1 strips
        due = [self.claim(self.ago(a), self.ago(b))["previous_returns"]["due"] for a, b in ((45, 30), (29, 10), (9, 0), (45, 0))]
        self.assertEqual(due, [2568, 1712, 856, 5135])

    def test_only_this_customers_and_only_this_pharmacys(self):
        self.give_back("204", {"25": 3})
        self.assertEqual(self.claim()["due"], 0)
        self.give_back("200", {"20": 3})
        _, other = self.second_tenant()
        self.assertEqual(er.claim_returns(self.db, other.org_id, self.cust, "2026-01-01", "2099-01-01"), [])

    def test_one_rounding_with_the_months_own_goods(self):
        """100.4 piasters of this month less 50.6 that came back is 49.8: 50, not 100 less 51."""
        from decimal import Decimal
        from app.inventory import service as inv
        item = cat.create_item(self.db, self.ctx, {"name_en": "Penny Probe", "public_price": 55})
        CashDrawer(self.db).open(self.ctx, 0)
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=5, movement_type="opening", unit_cost=Decimal("0.454"))
        s = Sales(self.db)
        sid = s.create(self.ctx, self.cust)
        total = s.add_line(self.ctx, sid, item, units=2)["total"]
        s.complete(self.ctx, sid, on_credit=total, safety_decisions={i: "تمت" for i in range(len(s.safety_check(self.ctx, sid)))})
        self.assertEqual(self.claim()["due"], 100)
        self.give_back("205", {"26": 3})
        r = self.claim()
        self.assertEqual((r["pharmacy"]["due"], r["previous_returns"]["due"], r["due"]), (100, 50, 50))


class TestAPharmacyNamedAfterAHospital(OldReturnCase):
    STORES = ["صيدلية المستشفى العام"]

    def test_its_own_store_is_its_own(self):
        """Independent review of 939: the store the move took as the pharmacy's is the pharmacy's, whatever it is called."""
        self.issue(self.ago(60))
        self.give_back("200", {"20": 3})
        self.assertEqual(self.lots("200"), {"pharmacy"})
        self.assertEqual(self.claim()["previous_returns"]["by_owner"], {"pharmacy": 3000, "hospital": 0})


class TestStockMovedWithoutLotNumbers(OldReturnCase):
    def tables(self):
        t = super().tables()
        for row in t["Product_Amount"]:
            row["counter_id"] = ""
        return t

    def test_the_store_is_known_from_the_move_itself(self):
        """Codex on 939: lots with no number carry no store number, and that is no proof that the goods were the hospital's.
        The move wrote on every row of stock it took the store it came from."""
        self.assertEqual({r["batch_no"] for r in self.db.all("SELECT batch_no FROM batches")}, {""})
        hospital_store.set_enabled(self.db, self.ctx, True)
        for sale, line, due, owner in (("200", "20", 2568, "pharmacy"), ("201", "22", 2568 + 500, "hospital")):
            self.give_back(sale, {line: 3})
            self.assertEqual((self.claim()["previous_returns"]["due"], self.lots(sale)), (due, {owner}))


class TestASecondStoreOfThePharmacysThatWasEmpty(OldReturnCase):
    STORES = ["الصيدليه", "مخزن الصيدلية"]

    def tables(self):
        t = super().tables()
        t["Stores"].append({"store_id": "3", "store_code": "3", "store_name_ar": self.STORES[1], "store_name_en": "", "active": "1"})
        t["Product_Amount"].append({**t["Product_Amount"][0], "pa_id": "90", "counter_id": "90", "store_id": "3", "amount": "0"})
        t["Sales_header"].append({**next(h for h in t["Sales_header"] if h["sales_id"] == "201"), "sales_id": "207", "store_id": "3"})
        t["Branches_sales_details"].append({**next(x for x in t["Branches_sales_details"] if x["sales_id"] == "201"),
                                            "sales_id": "207", "details_id": "28", "counter_id": "928"})
        return t

    def test_the_move_took_nothing_from_it_and_left_nothing_in_it(self):
        """Codex on 939: chosen at the move with no stock in it, so no row of the move names it. The hospital's own store is one
        that had stock the move left out."""
        hospital_store.set_enabled(self.db, self.ctx, True)
        self.give_back("207", {"28": 3})
        self.assertEqual((self.claim()["previous_returns"]["due"], self.lots("207")), (2500, {"pharmacy"}))
        self.give_back("201", {"22": 3})
        self.assertEqual((self.claim()["previous_returns"]["due"], self.lots("201")), (2500 + 500, {"hospital"}))


class TestARecordedClaim(OldReturnCase):
    def test_it_is_recorded_with_them_and_reads_the_same_again(self):
        self.give_back("200", {"21": 14}, on=self.ago(1))
        saved = self.issue(self.ago(1))["saved"]
        self.assertEqual((saved["total"], saved["previous_returns"]), (-11881, 11881))
        self.assertTrue(hk._row_figures_agree(saved))
        now = hk.issued_claims(self.db, self.ctx, "shibin", self.ago(1), self.ago(1))["compare"]
        self.assertEqual((now["changed"], now["fields"]), (False, []))

    def test_days_between_two_claims_that_hold_only_such_a_return_are_not_left_behind(self):
        self.issue(self.ago(9))
        self.give_back("200", {"20": 3}, on=self.ago(5))
        with self.assertRaises(Conflict) as e:
            self.issue(self.ago(1))
        self.assertEqual((e.exception.code, e.exception.details["returns"]), ("claim_gap", 1))
