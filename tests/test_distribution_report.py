"""«جدول التوزيع»: one row per dosage form, read only (owner request 07/12/2026).

What each test pins:
- a form with items gets its own row, and the items with no dosage form get a row of their own, never folded in;
- units, stock value and the 90-day sales of a form are the sum of its items, and the sales money agrees with the
  sales report's own ranking of the same items (one money rule, not a second one);
- a person without `costs.read` gets no cost and no value — not on the screen, not in the Excel file;
- the three states the owner asked for: no sale in 90 days, a lot ending inside the near-expiry months, and an
  item that sells with nothing on the shelf (short in 90 days);
- a sale out of the Hikma hospital's own store is neither the pharmacy's shelf nor its money (review P1-3);
- the report writes nothing, and carries no customer, patient or invoice number.

Synthetic data only.
"""
import io
import json
from datetime import date, timedelta
from decimal import Decimal

from openpyxl import load_workbook

from app.catalog import service as cat
from app.core import people
from app.core.errors import Forbidden
from app.inventory import service as inv
from app.reports import distribution as dist
from app.reports import service as rep
from app.sales.cash import CashDrawer
from app.sales.service import Sales
from tests.helpers import DBTestCase, today
from tests.test_api import APICase, H

PW = "Staff-Pass-2026"


class DistBase(DBTestCase):
    def setUp(self):
        super().setUp()
        self.s, self.cd = Sales(self.db), CashDrawer(self.db)
        self.cd.open(self.ctx, 0)
        self.n = 0

    def item(self, name, form=None, pack=2, price=4000, qty=0, cost="10", expiry_days=400, code=None,
             inactive=False):
        it = cat.create_item(self.db, self.ctx, {"name_en": name, "pack_size": pack, "public_price": price,
                                                 "dosage_form": form, "code": code or name[:8]})
        if qty:
            self.n += 1
            with self.db.transaction():
                b = inv.get_or_create_batch(self.db, self.ctx, it, f"B{self.n}",
                                            (date.fromisoformat(today()) + timedelta(days=expiry_days)).isoformat())
                inv.post_movement(self.db, self.ctx, item_id=it, qty_delta=qty, batch_id=b,
                                  movement_type="purchase",
                                  unit_cost=Decimal(cost) if cost is not None else None)
        if inactive:
            with self.db.transaction():
                self.db.execute("UPDATE items SET status='inactive' WHERE id=? AND org_id=?",
                                (it, self.ctx.org_id))
        return it

    def sell(self, item, units, customer=None):
        sid = self.s.create(self.ctx, customer)
        d = self.s.add_line(self.ctx, sid, item, units=units)
        f = self.s.safety_check(self.ctx, sid)
        return self.s.complete(self.ctx, sid, paid_cash=d["total"],
                               safety_decisions={i: "ok" for i in range(len(f))})

    def hospital_sale(self, item, units):
        """A sale out of the Hikma hospital's own store (owner 04/12/2026): its lots are not the pharmacy's shelf,
        and its money is the hospital's half of the claim, never the pharmacy's sales."""
        from app.db import new_id
        from app.inventory import hospital_store as hs
        hs.set_enabled(self.db, self.ctx, True)
        with self.db.transaction():
            self.db.execute("INSERT INTO customers (id, org_id, name, credit_limit, notes) VALUES (?,?,?,?,?)",
                            (new_id(), self.ctx.org_id, "مستشفى تجربة شبين", 10_000_000, "كود إي ستوك: 50"))
        hs.post_opening(self.db, self.ctx, [{"item_id": item, "units": units + 2,
                                             "expiry_date": (date.fromisoformat(today()) + timedelta(days=300)).isoformat(),
                                             "batch_no": "H1", "unit_cost": "10"}], hs.new_ref())
        sid = self.s.create(self.ctx)
        self.s.set_details(self.ctx, sid, {"stock_owner": "hospital", "hikma_branch": "shibin"})
        d = self.s.add_line(self.ctx, sid, item, units=units)
        f = self.s.safety_check(self.ctx, sid)
        return self.s.complete(self.ctx, sid, paid_cash=d["total"],
                               safety_decisions={i: "ok" for i in range(len(f))})

    def row(self, data, form):
        return next((r for r in data["rows"] if r["form"] == form), None)


class TestTheRowsAreOnePerForm(DistBase):
    def test_a_form_has_its_own_row_and_the_items_without_a_form_have_another(self):
        self.item("PANADOL 24 TAB", "tab", qty=10)
        self.item("AUGMENTIN 14 TAB", "tab", qty=6)
        self.item("AMOXIL 12 CAP", "cap", qty=4)
        self.item("SOMETHING UNKNOWN", None, qty=2)
        d = dist.distribution(self.db, self.ctx)
        self.assertEqual((self.row(d, "tab")["items"], self.row(d, "cap")["items"]), (2, 1))
        none = self.row(d, None)
        self.assertEqual((none["items"], none["units"], none["label"]), (1, 2, "بدون شكل دوائي"))
        self.assertEqual(d["rows"][-1]["form"], None)                 # its own row, and last
        self.assertEqual(d["totals"]["items"], 4)
        self.assertEqual(sum(r["items"] for r in d["rows"]), d["totals"]["items"])

    def test_a_catalogue_with_no_formless_item_has_no_formless_row(self):
        self.item("ONLY TAB", "tab", qty=5)
        d = dist.distribution(self.db, self.ctx)
        self.assertEqual([r["form"] for r in d["rows"]], ["tab"])

    def test_an_unknown_form_code_is_shown_as_it_is_not_guessed_into_a_form(self):
        self.item("ODD FORM ITEM", "lollipop", qty=1)
        self.assertEqual(self.row(dist.distribution(self.db, self.ctx), "lollipop")["label"], "lollipop")

    def test_a_service_is_not_a_drug_form_and_not_stock(self):
        cat.create_item(self.db, self.ctx, {"name_en": "DELIVERY FEE", "pack_size": 1, "public_price": 1000,
                                            "is_service": 1})
        d = dist.distribution(self.db, self.ctx)
        self.assertEqual(d["items_checked"], 0)
        self.assertEqual(d["rows"], [])

    def test_an_inactive_item_still_on_the_shelf_stays_in_and_one_with_nothing_does_not(self):
        self.item("OLD BUT STOCKED", "tab", qty=3, inactive=True)
        self.item("OLD AND EMPTY", "tab", qty=0, inactive=True)
        self.item("ACTIVE", "tab", qty=1)
        d = dist.distribution(self.db, self.ctx)
        self.assertEqual(self.row(d, "tab")["items"], 2)
        self.assertEqual(self.row(d, "tab")["units"], 4)

    def test_an_inactive_item_with_nothing_on_the_shelf_but_a_sale_in_the_window_stays(self):
        # review P2-6: it sold in the 90 days, so its money is in this table; dropping it would make the rows
        # disagree with the totals and with the sales report
        a = self.item("SOLD THEN STOPPED", "tab", pack=1, qty=2, cost="5")
        self.sell(a, 2)
        with self.db.transaction():
            self.db.execute("UPDATE items SET status='inactive' WHERE id=? AND org_id=?", (a, self.ctx.org_id))
        tab = self.row(dist.distribution(self.db, self.ctx), "tab")
        self.assertEqual((tab["items"], tab["units"], tab["sold_qty"], tab["missing_items"]), (1, 0, 2, 1))


class TestTheNumbers(DistBase):
    def test_units_value_and_sales_of_a_form_are_the_sum_of_its_items(self):
        a = self.item("A TAB", "tab", pack=2, price=4000, qty=10, cost="15")     # 10 units at 15.00 = 150.00
        b = self.item("B TAB", "tab", pack=1, price=2000, qty=6, cost="5")       # 6 at 5.00 = 30.00
        self.item("C CREAM", "cream", qty=2, cost="20")                          # 2 at 20.00 = 40.00
        self.sell(a, 2)                                                          # 2 x 20.00 = 40.00
        self.sell(b, 1)                                                          # 1 x 20.00 = 20.00
        d = dist.distribution(self.db, self.ctx)
        tab = self.row(d, "tab")
        self.assertEqual((tab["items"], tab["units"]), (2, 13))       # 10 - 2 sold, 6 - 1 sold
        self.assertEqual(tab["stock_value"], 14500)          # 8 x 15.00 + 5 x 5.00 = 145.00
        self.assertEqual((tab["sold_qty"], tab["sold_value"]), (3, 6000))        # 40.00 + 20.00
        cream = self.row(d, "cream")
        self.assertEqual((cream["units"], cream["stock_value"], cream["sold_value"]), (2, 4000, 0))
        self.assertEqual(d["totals"]["stock_value"], 18500)
        self.assertEqual(d["totals"]["sold_value"], 6000)
        self.assertEqual(tab["sold_bp"], 10000)              # every piaster sold was a tablet
        self.assertEqual(cream["sold_bp"], 0)

    def test_the_sales_money_agrees_with_the_sales_report(self):
        a = self.item("X TAB", "tab", pack=2, price=4000, qty=20, cost="10")
        b = self.item("Y CAP", "cap", pack=1, price=3000, qty=20, cost="10")
        sale = self.sell(a, 4)
        self.sell(b, 2)
        self.s.return_items(self.ctx, sale["id"], {sale["lines"][0]["id"]: 1}, refund_method="cash",
                            reason="مرتجع")
        d = dist.distribution(self.db, self.ctx)
        top = rep.sales_report(self.db, self.ctx, d["from"], d["to"])["top_items"]
        by_item = {r["item_id"]: r["revenue"] for r in top}
        self.assertEqual(self.row(d, "tab")["sold_value"], by_item[a])
        self.assertEqual(self.row(d, "cap")["sold_value"], by_item[b])
        self.assertEqual(d["totals"]["sold_value"], sum(by_item.values()))
        # and the units are the kept ones: 4 sold, 1 returned
        self.assertEqual(self.row(d, "tab")["sold_qty"], 3)

    def test_a_sale_from_the_hospitals_own_store_is_not_the_pharmacys_sale(self):
        # review P1-3: the shelf leaves the hospital's lots out, so the sales must leave its invoices out too,
        # or the same row would count units it never had
        a = self.item("HIKMA TAB", "tab", pack=1, price=3000, qty=10, cost="10")
        self.hospital_sale(a, 2)
        d = dist.distribution(self.db, self.ctx)
        tab = self.row(d, "tab")
        self.assertEqual((tab["sold_qty"], tab["sold_value"], tab["units"]), (0, 0, 10))
        self.assertEqual(d["totals"]["sold_value"], 0)
        # the sales report still counts the hospital's invoices (its own rule, left as it is); the difference is
        # exactly the hospital money, which is the hospital's half of the claim and never the pharmacy's sale
        top = rep.sales_report(self.db, self.ctx, d["from"], d["to"])["top_items"]
        self.assertEqual(sum(r["revenue"] for r in top), 6000)

    def test_a_pharmacy_sale_still_counts_when_the_hospital_store_is_on(self):
        a = self.item("MINE TAB", "tab", pack=1, price=3000, qty=10, cost="10")
        self.hospital_sale(a, 1)
        self.sell(a, 2)
        tab = self.row(dist.distribution(self.db, self.ctx), "tab")
        self.assertEqual((tab["sold_qty"], tab["sold_value"]), (2, 6000))

    def test_the_shares_add_up_to_the_whole(self):
        a = self.item("P TAB", "tab", pack=1, price=3000, qty=10, cost="10")
        b = self.item("Q CREAM", "cream", pack=1, price=7000, qty=10, cost="10")
        self.sell(a, 1)
        self.sell(b, 1)
        d = dist.distribution(self.db, self.ctx)
        self.assertEqual(sum(r["sold_bp"] for r in d["rows"]), 10000)
        self.assertEqual(self.row(d, "cream")["sold_bp"], 7000)

    def test_a_sale_outside_the_window_is_not_counted(self):
        a = self.item("OLD SALE TAB", "tab", pack=1, price=2000, qty=10, cost="5")
        sale = self.sell(a, 2)
        long_ago = (date.fromisoformat(today()) - timedelta(days=200)).isoformat() + "T09:00:00.000Z"
        with self.db.transaction():
            self.db.execute("UPDATE sales SET completed_at=? WHERE id=?", (long_ago, sale["id"]))
        d = dist.distribution(self.db, self.ctx)
        row = self.row(d, "tab")
        self.assertEqual((row["sold_qty"], row["sold_value"], row["dead_items"]), (0, 0, 1))


class TestDeadNearExpiryAndMissing(DistBase):
    def test_a_shelf_with_no_sale_in_the_window_is_dead_and_valued(self):
        self.item("DEAD TAB", "tab", pack=1, qty=4, cost="12.50")
        d = dist.distribution(self.db, self.ctx)
        tab = self.row(d, "tab")
        self.assertEqual((tab["dead_items"], tab["dead_value"]), (1, 5000))     # 4 x 12.50 = 50.00

    def test_a_lot_ending_inside_the_months_is_counted_and_an_expired_one_apart(self):
        self.item("SOON TAB", "tab", qty=5, expiry_days=30)
        self.item("GONE TAB", "tab", qty=5, expiry_days=-10)
        self.item("FINE TAB", "tab", qty=5, expiry_days=900)
        d = dist.distribution(self.db, self.ctx)
        tab = self.row(d, "tab")
        self.assertEqual((tab["near_lots"], tab["expired_lots"]), (1, 1))
        self.assertEqual(d["months"], 6)
        self.assertEqual(d["expiry_cutoff"], dist.expiry_cutoff(date.fromisoformat(today()), 6).isoformat())

    def test_an_item_that_sells_with_nothing_on_the_shelf_is_missing_not_dead(self):
        a = self.item("EMPTY TAB", "tab", pack=1, qty=2, cost="5")
        self.sell(a, 2)
        d = dist.distribution(self.db, self.ctx)
        tab = self.row(d, "tab")
        self.assertEqual((tab["missing_items"], tab["dead_items"], tab["units"]), (1, 0, 0))

    def test_an_item_with_no_recorded_cost_is_counted_apart_not_valued_at_zero(self):
        self.item("NOCOST TAB", "tab", pack=1, qty=5, cost=None)
        d = dist.distribution(self.db, self.ctx)
        tab = self.row(d, "tab")
        self.assertEqual((tab["no_cost_items"], tab["stock_value"]), (1, 0))


class TestTheCostPermissionIsRequired(DistBase):
    """review P1 (v3): the whole report is for whoever may see costs, not the cost columns only. Hiding a column
    while the numbers behind it are still computed and still travel in the answer is not a permission."""

    def test_a_manager_without_the_cost_permission_is_refused_the_answer(self):
        self.item("COSTED TAB", "tab", pack=1, qty=5, cost="9")
        people.add_user(self.db, self.ctx, username="mgr1", full_name="M", password=PW, role_code="manager")
        mgr = self.login("mgr1", PW)
        with self.assertRaises(Forbidden):
            dist.distribution(self.db, mgr)
        self.assertTrue(dist.distribution(self.db, self.ctx)["rows"])      # the owner still reads it

    def test_the_excel_file_of_a_manager_without_the_cost_permission_is_refused(self):
        self.item("COSTED TAB", "tab", pack=1, qty=5, cost="9")
        people.add_user(self.db, self.ctx, username="mgr2", full_name="M", password=PW, role_code="manager")
        mgr = self.login("mgr2", PW)
        with self.assertRaises(Forbidden):
            dist.workbook(self.db, mgr)
        owner = load_workbook(io.BytesIO(dist.workbook(self.db, self.ctx)))
        self.assertIn("قيمة المخزون", [c.value for row in owner["الملخص"].iter_rows() for c in row])


class TestTheExcelFile(DistBase):
    def test_the_summary_sheet_carries_the_expired_lots_beside_the_near_ones(self):
        # review P2-1: an expired lot is not a near-expiry lot; it is counted in its own column, on both sheets
        self.item("SOON TAB", "tab", qty=5, expiry_days=30)
        self.item("GONE TAB", "tab", qty=5, expiry_days=-10)
        wb = load_workbook(io.BytesIO(dist.workbook(self.db, self.ctx)))
        rows = [[c.value for c in r] for r in wb["الملخص"].iter_rows()]
        head = next(r for r in rows if r and r[0] == "الشكل الدوائي")
        self.assertIn("قرب الانتهاء — تشغيلات", head)
        self.assertIn("منتهية — تشغيلات", head)
        data = rows[rows.index(head) + 1]
        self.assertEqual((data[head.index("قرب الانتهاء — تشغيلات")], data[head.index("منتهية — تشغيلات")]), (1, 1))
        items_head = [c.value for c in wb["الأصناف"][4]]
        self.assertIn("منتهية — تشغيلات", items_head)

    def test_the_english_items_sheet_writes_its_dates_in_english_too(self):
        # review v4 P1-2: the format the sheet asks for has to survive into export.py, not just the date value
        self.item("FMT TAB", "tab", qty=1, expiry_days=90)
        en = load_workbook(io.BytesIO(dist.workbook(self.db, self.ctx, "en")))
        head = [c.value for c in en["Items"][4]]
        cell = [c for c in en["Items"][5]][head.index("Nearest expiry")]
        self.assertEqual(cell.number_format, "dd mmm yyyy")
        self.assertIsNotNone(cell.value)
        ar = load_workbook(io.BytesIO(dist.workbook(self.db, self.ctx)))
        head_ar = [c.value for c in ar["الأصناف"][4]]
        cell_ar = [c for c in ar["الأصناف"][5]][head_ar.index("أقرب صلاحية")]
        self.assertEqual(cell_ar.number_format, "dd/mm/yyyy")

    def test_an_arabic_file_reads_right_to_left_and_an_english_one_left_to_right(self):
        # review P2-5
        self.item("DIR TAB", "tab", qty=1)
        ar = load_workbook(io.BytesIO(dist.workbook(self.db, self.ctx)))
        en = load_workbook(io.BytesIO(dist.workbook(self.db, self.ctx, "en")))
        for name in ar.sheetnames:
            self.assertTrue(ar[name].sheet_view.rightToLeft, name)
        for name in en.sheetnames:
            self.assertFalse(en[name].sheet_view.rightToLeft, name)

    def test_the_english_file_writes_its_dates_as_a_month_name(self):
        # review P2-4: 07/12/2026 reads as 12 July to an English reader
        self.item("DAY TAB", "tab", qty=1)
        wb = load_workbook(io.BytesIO(dist.workbook(self.db, self.ctx, "en")))
        sub = wb["Summary"]["A2"].value
        self.assertRegex(sub, r"\d{2} [A-Z][a-z]{2} \d{4} to \d{2} [A-Z][a-z]{2} \d{4}")
        self.assertNotIn("/", sub)
        head = next([c.value for c in r] for r in wb["Summary"].iter_rows() if r and r[0].value == "Dosage form")
        self.assertIn("No sale in 90 days — items", head)
        self.assertIn("Short in 90 days — items", head)
        self.assertIn("Expired — lots", head)


class TestTheV3Review(DistBase):
    """The independent review of v3 on app/reports/distribution.py: round once, count packs, fill the date
    column, and name the forms in the file's own language."""

    def test_a_forms_value_is_rounded_once_and_not_item_by_item(self):
        # two items at 10.005 a unit, one unit each: 1000.5 + 1000.5 = 2001 piasters, not 1001 + 1001 = 2002
        self.item("HALF A TAB", "tab", pack=1, qty=1, cost="10.005")
        self.item("HALF B TAB", "tab", pack=1, qty=1, cost="10.005")
        d = dist.distribution(self.db, self.ctx)
        self.assertEqual(self.row(d, "tab")["stock_value"], 2001)
        self.assertEqual(d["totals"]["stock_value"], 2001)

    def test_the_shelf_is_counted_in_packs_beside_the_units(self):
        self.item("BOX OF 12", "tab", pack=12, qty=24)      # two boxes
        self.item("SINGLE", "tab", pack=1, qty=5)           # five
        d = dist.distribution(self.db, self.ctx)
        self.assertEqual((self.row(d, "tab")["units"], self.row(d, "tab")["packs"]), (29, 7))
        self.assertEqual(d["totals"]["packs"], 7)

    def test_the_items_sheet_has_the_nearest_expiry_date(self):
        day = (date.fromisoformat(today()) + timedelta(days=90)).isoformat()
        self.item("DATED TAB", "tab", qty=1, expiry_days=90)
        wb = load_workbook(io.BytesIO(dist.workbook(self.db, self.ctx)))
        head = [c.value for c in wb["الأصناف"][4]]
        row = [c.value for c in wb["الأصناف"][5]]
        self.assertEqual(str(row[head.index("أقرب صلاحية")])[:10], day)

    def test_the_english_summary_sheet_names_the_forms_in_english(self):
        self.item("EN TAB", "tab", qty=1)
        self.item("EN FORM", None, qty=1)
        wb = load_workbook(io.BytesIO(dist.workbook(self.db, self.ctx, "en")))
        rows = [[c.value for c in r] for r in wb["Summary"].iter_rows()]
        head = next(r for r in rows if r and r[0] == "Dosage form")
        names = [r[0] for r in rows[rows.index(head) + 1:] if r and r[0]]
        self.assertIn("Tablets", names)
        self.assertIn("No dosage form", names)
        for arabic in ("أقراص", "بدون شكل دوائي"):
            self.assertNotIn(arabic, names)

    def test_the_shares_add_up_to_exactly_the_whole(self):
        # three equal forms: rounding each alone gives 33.33 + 33.33 + 33.33 = 99.99, not 100
        for n, form in (("A", "tab"), ("B", "cap"), ("C", "cream")):
            it = self.item(f"{n} TAB", form, pack=1, price=3000, qty=5, cost="5")
            self.sell(it, 1)
        d = dist.distribution(self.db, self.ctx)
        self.assertEqual(sum(r["sold_bp"] for r in d["rows"]), 10000)
        self.assertEqual(sorted(r["sold_bp"] for r in d["rows"]), [3333, 3333, 3334])


class TestNothingIsWrittenAndNothingPrivateLeaks(DistBase):
    def test_the_report_writes_nothing(self):
        a = self.item("QUIET TAB", "tab", qty=5, cost="7")
        self.sell(a, 1)
        before = {t: self.db.one(f"SELECT count(*) n FROM {t}")["n"]
                  for t in ("audit_log", "stock_movements", "sales", "items", "stock_balances")}
        dist.distribution(self.db, self.ctx)
        dist.workbook(self.db, self.ctx)
        after = {t: self.db.one(f"SELECT count(*) n FROM {t}")["n"] for t in before}
        self.assertEqual(before, after)

    def test_no_customer_patient_or_invoice_number_in_the_answer_or_the_file(self):
        a = self.item("PRIVATE TAB", "tab", pack=1, qty=5, cost="7")
        cust = self.s.create_customer(self.ctx, name="مريض تجربة سري", credit_limit=100000)
        self.sell(a, 1, customer=cust)
        said = json.dumps(dist.distribution(self.db, self.ctx), ensure_ascii=False, default=str)
        wb = load_workbook(io.BytesIO(dist.workbook(self.db, self.ctx)))
        cells = " ".join(str(c.value) for name in wb.sheetnames for row in wb[name].iter_rows() for c in row)
        for private in ("مريض تجربة سري", "0100", "فاتورة"):
            self.assertNotIn(private, said)
            self.assertNotIn(private, cells)


class TestTheApi(APICase):
    def setUp(self):
        super().setUp()
        self.cd = CashDrawer(self.db)
        self.cd.open(self.ctx, 0)
        self.tab = cat.create_item(self.db, self.ctx, {"name_en": "API TAB", "pack_size": 1, "public_price": 3000,
                                                       "dosage_form": "tab", "code": "APITAB"})
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, self.tab, "BA",
                                        (date.fromisoformat(today()) + timedelta(days=500)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=self.tab, qty_delta=5, batch_id=b,
                              movement_type="purchase", unit_cost=Decimal("8"))

    def test_the_summary_and_the_file(self):
        self.http_login()
        r = self.c.get("/api/reports/distribution", headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["rows"][0]["form"], "tab")
        f = self.c.get("/api/reports/distribution.xlsx", headers=H)
        self.assertEqual(f.status_code, 200)
        wb = load_workbook(io.BytesIO(f.content))
        self.assertEqual(wb.sheetnames, ["الملخص", "الأصناف"])
        self.assertEqual([c.value for c in wb["الأصناف"][5]][:4], ["APITAB", "API TAB", "أقراص", 5])

    def test_the_english_file_says_it_in_english(self):
        self.http_login()
        wb = load_workbook(io.BytesIO(self.c.get("/api/reports/distribution.xlsx?lang=en", headers=H).content))
        self.assertEqual(wb.sheetnames, ["Summary", "Items"])
        self.assertEqual([c.value for c in wb["Items"][5]][2], "Tablets")

    def test_whoever_may_not_see_the_branch_totals_is_refused(self):
        people.add_user(self.db, self.ctx, username="asst1", full_name="A", password=PW, role_code="assistant")
        self.http_login("asst1", PW)
        self.assertEqual(self.c.get("/api/reports/distribution", headers=H).status_code, 403)
        self.assertEqual(self.c.get("/api/reports/distribution.xlsx", headers=H).status_code, 403)

    def test_a_manager_without_the_cost_permission_is_refused(self):
        people.add_user(self.db, self.ctx, username="mgr5", full_name="M", password=PW, role_code="manager")
        self.http_login("mgr5", PW)
        self.assertEqual(self.c.get("/api/reports/distribution", headers=H).status_code, 403)
        self.assertEqual(self.c.get("/api/reports/distribution.xlsx", headers=H).status_code, 403)

    def test_signed_out_gets_nothing(self):
        self.assertEqual(self.c.get("/api/reports/distribution", headers=H).status_code, 401)
