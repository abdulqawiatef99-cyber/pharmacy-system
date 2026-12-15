"""Review 15/12/2026 N7: the E-Stock archive inside the program showed old purchase totals and the supplier's old
account to a person without the cost or the supplier-payment permission. An old purchase's money is a purchase
price: only with costs.read (like the program's own purchase list); the supplier's old statement follows the
program's statement rule (suppliers.pay or costs.read). Synthetic data only."""
from app.core import people
from app.core.errors import Forbidden
from app.dataimport import estock_history as h
from tests.helpers import OWNER_PW
from tests.test_estock_db_import import Base, base_tables
from tests.test_estock_history_api import ApiBase

PW = "Staff-Pass-2026"


class N7ArchiveCost(Base):
    def setUp(self):
        super().setUp()
        t = base_tables()
        t["Purchase_header"][0].update({"insert_date": "2026-10-01T09:00:00.000", "bill_number": "P-77",
                                        "bill_cash": "500.0000"})
        t["Purchase_details"][0].update({"sell_price": "40.0000", "total_sell": "480.0000", "disc_money": "320.0000",
                                         "back_price": "24.0000"})
        self.assertTrue(self.run_import(tables=t)["ok"])
        self.sup = self.db.one("SELECT id FROM suppliers WHERE name='مورد تجربة'")["id"]
        people.add_user(self.db, self.ctx, username="ph1", full_name="صيدلي", password=PW, role_code="pharmacist")
        self.ph = self.login("ph1", PW)
        self.assertTrue(self.ph.can("purchases.read") and self.ph.can("suppliers.read"))
        self.assertFalse(self.ph.can("costs.read") or self.ph.allowed("suppliers.pay"))

    def test_pharmacist_reads_the_old_purchases_without_their_money(self):
        rows = h.invoices(self.db, self.ph, "purchase")
        self.assertEqual([(r["bill_number"], r["party"]) for r in rows], [("P-77", "مورد تجربة")])  # the list works
        for k in ("total", "cash", "network"):
            self.assertNotIn(k, rows[0])
        inv = h.invoice(self.db, self.ph, "purchase", "1")
        self.assertNotIn("total", inv)
        self.assertEqual(inv["lines"][0]["qty"], "20")
        for k in ("cost", "total", "discount", "return_price"):
            self.assertNotIn(k, inv["lines"][0])
        hist = [r for r in h.item_history(self.db, self.ph, self.item("100")["id"]) if r["kind"] == "purchase"]
        self.assertTrue(hist)
        self.assertNotIn("price", hist[0])                    # a purchase line's price is its buy price

    def test_pharmacist_period_by_supplier_has_the_count_not_the_money(self):
        rows, tot = h.period_with_total(self.db, self.ph, "2026-01-01", "2026-12-31", supplier_id=self.sup)
        self.assertEqual([r.get("purchases_count") for r in rows], [1])
        self.assertFalse([r for r in rows if "purchases" in r or "purchases_unreadable" in r])
        self.assertEqual(tot.get("purchases_count"), 1)
        self.assertNotIn("purchases", tot)

    def test_pharmacist_cannot_open_the_suppliers_old_statement(self):
        for call in (lambda: h.statement(self.db, self.ph, "supplier", self.sup),
                     lambda: h.statement_with_opening(self.db, self.ph, "supplier", self.sup)):
            with self.assertRaises(Forbidden) as e:
                call()
            self.assertIn("ليس لديك صلاحية", str(e.exception))

    def test_manager_with_supplier_payment_reads_the_statement(self):
        people.add_user(self.db, self.ctx, username="mg1", full_name="مدير", password=PW, role_code="manager")
        mg = self.login("mg1", PW)
        self.assertEqual(h.statement(self.db, mg, "supplier", self.sup)[0]["for_him"], "600.00")

    def test_owner_still_gets_every_amount(self):
        rows = h.invoices(self.db, self.ctx, "purchase")
        self.assertEqual((rows[0]["total"], rows[0]["cash"]), ("500.00", "500.00"))
        line = h.invoice(self.db, self.ctx, "purchase", "1")["lines"][0]
        self.assertEqual((line["cost"], line["total"], line["discount"], line["return_price"]),
                         ("24.00", "480.00", "320.00", "24.00"))
        rows, tot = h.period_with_total(self.db, self.ctx, "2026-01-01", "2026-12-31", supplier_id=self.sup)
        self.assertEqual((rows[0]["purchases"], tot["purchases"], tot["purchases_count"]), ("500.00", "500.00", 1))
        self.assertEqual(h.statement(self.db, self.ctx, "supplier", self.sup)[0]["for_him"], "600.00")
        hist = [r for r in h.item_history(self.db, self.ctx, self.item("100")["id"]) if r["kind"] == "purchase"]
        self.assertEqual(hist[0]["price"], "24.00")


class N7ArchiveCostRoutes(ApiBase):
    def test_routes_hide_the_money_and_refuse_the_statement(self):
        people.add_user(self.db, self.ctx, username="ph2", full_name="صيدلي", password=PW, role_code="pharmacist")
        self.login_as("ph2", PW)
        rows = self.get("/api/estock/invoices?kind=purchase")["invoices"]
        self.assertTrue(rows)
        self.assertFalse([r for r in rows if {"total", "cash", "network"} & set(r)])
        per = self.get(f"/api/estock/period?from=2000-01-01&to=2030-12-31&supplier={self.sup}")
        self.assertNotIn("purchases", per["total"])
        r = self.c.get(f"/api/estock/statement/supplier/{self.sup}", headers={"X-Requested-With": "pharm"})
        self.assertEqual(r.status_code, 403, r.text)
        self.assertIn("ليس لديك صلاحية", r.text)
        self.login_as("owner", OWNER_PW)
        self.assertTrue([r for r in self.get("/api/estock/invoices?kind=purchase")["invoices"] if r.get("total")])
        self.get(f"/api/estock/statement/supplier/{self.sup}")


del ApiBase
