"""Findings of the full review of 22/12/2026 (money and stock, access): a zero typed for a supplier's return, months far
off, a hidden item named through four doors, and requests of a wrong shape that answered 500. Synthetic data only."""
from __future__ import annotations

from datetime import timedelta
from uuid import uuid4

from app.catalog import service as cat
from app.core import people
from app.core.errors import NotFound, ValidationFailed
from app.finance import expenses, payroll, schedules
from app.printing import documents, settings as receipt
from app.procurement import returns
from app.purchasing.service import Purchasing
from app.safety.engine import SafetyEngine
from app.sales.cash import CashDrawer
from app.sales.service import Sales, local_today
from tests.test_api import APICase, H
from tests.test_supplier_return_box import Base as BoxReturns

PW = "Staff-Pass-2026"


def month(ahead: int) -> str:
    t = local_today()
    y, m = divmod(t.year * 12 + t.month - 1 + ahead, 12)
    return f"{y:04d}-{m + 1:02d}"


class TestASupplierReturnTypedAsZero(BoxReturns):
    def back(self, note=None, **value):
        return returns.create(self.db, self.ctx, self.sup, [{"item_id": self.item, "batch_id": self.batch(), "qty_packs": 2,
                                                             "reason": "expired", **value}], note)

    def test_it_needs_its_reason(self):
        """Two boxes bought at 32.00 left the shelf and the supplier was still owed 320.00, with no question asked."""
        for value in ({"box_value": 0}, {"unit_value": 0}):
            for note in (None, "", " . "):
                with self.subTest(value=value, note=note), self.assertRaises(ValidationFailed) as refused:
                    self.back(note, **value)
                self.assertEqual(refused.exception.code, "reason_required")
                self.assertIn("64.00", refused.exception.message)
        self.assertEqual((self.on_hand(), self.balance()), (200, 32000))
        done = self.back("اتفقنا إنها من غير قيمة", box_value=0)
        self.assertEqual((done["total"], self.on_hand(), self.balance()), (0, 160, 32000))

    def test_a_value_or_none_asks_nothing(self):
        self.assertEqual(self.back(box_value=1)["total"], 2)
        self.assertEqual(self.back()["total"], 6400)


class TestMonthsFarOff(APICase):
    def setUp(self):
        super().setUp()
        expenses.ensure_defaults(self.db)
        self.uid = people.add_user(self.db, self.ctx, username="asst", full_name="A", password=PW, role_code="assistant")
        CashDrawer(self.db).open(self.ctx, 100000)

    def drawer(self):
        return CashDrawer(self.db).summary(self.ctx)["expected_cash"]

    def test_an_advance(self):
        for far in ("1999-01", "2999-01", month(-4), month(13)):
            with self.subTest(far), self.assertRaises(ValidationFailed) as refused:
                payroll.add_advance(self.db, self.ctx, self.uid, 10000, far, None, "drawer")
            self.assertEqual(refused.exception.code, "far_month")
        self.assertEqual(self.drawer(), 100000)
        for near in (month(-3), month(0), month(12)):
            payroll.add_advance(self.db, self.ctx, self.uid, 10000, near, None, "drawer")
        self.assertEqual(self.drawer(), 70000)

    def test_a_scheduled_expense(self):
        s = {"start_month": month(0), "every_months": 1}
        self.assertEqual(schedules._own_period(s, month(12)), month(12))
        with self.assertRaises(ValidationFailed) as refused:
            schedules._own_period(s, month(13))
        self.assertEqual(refused.exception.code, "far_month")


class TestAHiddenItemIsNotNamed(BoxReturns):
    def test_the_card_the_check_the_invoice_and_the_return(self):
        done = returns.create(self.db, self.ctx, self.sup, [{"item_id": self.item, "batch_id": self.batch(), "qty_packs": 1,
                                                             "reason": "expired"}])
        with self.db.transaction():
            self.db.execute("UPDATE items SET hidden=1 WHERE id=?", (self.item,))
        people.add_user(self.db, self.ctx, username="asst", full_name="A", password=PW, role_code="assistant")
        a = self.login("asst", PW)
        self.assertFalse(a.can("items.hidden"))
        for read in (lambda c: cat.get_item(self.db, c, self.item),
                     lambda c: SafetyEngine(self.db).check(c, [{"item_id": self.item}])):
            with self.assertRaises(NotFound):
                read(a)
            read(self.ctx)
        for read in (lambda c: self.p.get(c, self.inv)["lines"], lambda c: returns.get(self.db, c, done["id"])["lines"]):
            if a.can("purchases.read"):
                line = read(a)[0]
                self.assertNotIn("Box tab", str(line))
                self.assertIn("صنف مخفي", str(line))
            self.assertIn("Box tab", str(read(self.ctx)[0]))

    def test_the_draft_he_types_keeps_its_names(self):
        draft = self.p.create_manual(self.ctx, supplier_id=self.sup)
        self.p.add_line(self.ctx, draft, {"item_id": self.item, "qty": 1}, self.p.get(self.ctx, draft)["invoice"]["version"])
        with self.db.transaction():
            self.db.execute("UPDATE items SET hidden=1 WHERE id=?", (self.item,))
        people.add_user(self.db, self.ctx, username="asst", full_name="A", password=PW, role_code="assistant")
        a = self.login("asst", PW)
        if a.can("purchases.read"):
            self.assertIn("Box tab", str(self.p.get(a, draft)["lines"][0]))


class TestAWrongShapeIsRefusedInWords(APICase):
    """Every one of these answered 500."""

    def setUp(self):
        super().setUp()
        self.http_login()
        self.sup = self.db.one("SELECT id FROM suppliers")["id"]
        self.cus = self.c.post("/api/customers", json={"name": "عميل"}, headers=self.key()).json()["id"]

    def key(self):
        return {**H, "Idempotency-Key": uuid4().hex}

    def rows(self):
        return [self.db.one(f"SELECT count(*) n FROM {t}")["n"] for t in
                ("stock_movements", "supplier_ledger", "customer_ledger", "expenses", "supplier_returns", "purchase_invoice_lines")]

    def refused(self, method, path, body):
        r = self.c.request(method, path, json=body, headers=self.key())
        self.assertIn(r.status_code, (400, 409, 422), (method, path, body, r.status_code, r.text[:200]))
        self.assertRegex(r.json()["error"]["message"], "[\u0600-\u06ff]")

    def test_the_writes(self):
        CashDrawer(self.db).open(self.ctx, 100000)
        with self.db.transaction():
            self.db.execute("INSERT INTO stock_balances (org_id, branch_id, item_id, batch_key, qty) VALUES (?,?,?,'',50)",
                            (self.ctx.org_id, self.ctx.branch_id, self.pan))
        s = Sales(self.db)
        sid = s.create(self.ctx, None)
        line = s.add_line(self.ctx, sid, self.pan, units=2)["lines"][0]["id"]
        p = Purchasing(self.db, self.s)
        inv = p.create_manual(self.ctx, supplier_id=self.sup)
        p.add_line(self.ctx, inv, {"item_id": self.pan, "qty": 1}, p.get(self.ctx, inv)["invoice"]["version"])
        pline = self.db.one("SELECT id FROM purchase_invoice_lines WHERE invoice_id=?", (inv,))["id"]
        before, odd = self.rows(), (5, ["x"], {"a": 1})
        huge = 10 ** 30
        self.refused("PATCH", f"/api/sales/{sid}/lines/{line}", {"discount_amount": huge})
        self.refused("PATCH", f"/api/sales/{sid}/lines/{line}", {"qty_base": True})
        self.refused("PATCH", f"/api/sales/{sid}/lines/{line}", {"discount_bp": True})
        self.refused("PUT", f"/api/sales/{sid}/invoice-discount", {"amount": huge})
        for bad in ("x", ["x"], {"a": "b"}, 7):
            self.refused("POST", f"/api/sales/{sid}/complete", {"paid_cash": 8000, "safety_decisions": bad})
            self.refused("POST", f"/api/purchases/{inv}/lines", {"line": bad if bad != {"a": "b"} else {"item_id": ["x"]}, "version": 2})
            if bad != {"a": "b"}:
                self.refused("PATCH", f"/api/purchases/{inv}/lines/{pline}", {"changes": bad, "version": 2})
        for bad in odd:
            self.refused("POST", f"/api/customers/{self.cus}/payments", {"amount": 100, "method": "cash", "note": bad})
            self.refused("POST", "/api/expenses", {"amount": 100, "category_id": "x", "paid_from": "drawer", "note": bad})
            self.refused("POST", f"/api/suppliers/{self.sup}/pay", {"amount": 100, "method": "drawer", "note": bad})
            self.refused("POST", f"/api/suppliers/{self.sup}/pay", {"amount": 100, "source": bad})
            self.refused("POST", f"/api/items/{self.pan}/adjust", {"qty_delta": 1, "reason": "count", "batch_id": bad})
            for field in ("batch_id", "reason", "item_id"):
                self.refused("POST", "/api/supplier-returns", {"supplier_id": self.sup, "lines": [
                    {"item_id": self.pan, "qty_packs": 1, "reason": "expired", field: bad}]})
        self.assertEqual(self.rows(), before, "a refused request wrote something")

    def test_the_reads(self):
        for path in ("/api/sales?day=x", "/api/sales/summary?day=x", "/api/sales?no=" + "9" * 23,
                     "/api/money/movements?from=9999-12-31", "/api/money/summary?from=9999-12-31",
                     "/api/reports/day-review?day=9999-12-31"):
            with self.subTest(path):
                r = self.c.get(path, headers=H)
                self.assertEqual(r.status_code, 422, r.text[:200])
        today = local_today()
        for path in (f"/api/sales?day={today}", f"/api/money/summary?from={today - timedelta(days=3)}&to={today}"):
            self.assertEqual(self.c.get(path, headers=H).status_code, 200, path)

    def test_a_fault_of_the_program_stays_a_fault(self):
        from unittest import mock
        with mock.patch.object(Sales, "day_summary", side_effect=ValueError("a real one")), self.assertLogs("pharm", "ERROR"):
            r = self.c.get(f"/api/sales/summary?day={local_today()}", headers=H)
        self.assertEqual(r.status_code, 500)

    def test_the_report_of_an_open_shift_can_be_drawn(self):
        CashDrawer(self.db).open(self.ctx, 100000)
        shift = self.db.one("SELECT id FROM cash_shifts")["id"]
        rows = documents.shift_rows("P", CashDrawer(self.db).report(self.ctx, shift), receipt.get(self.db, self.ctx.org_id))
        self.assertIn("المتوقع في الخزينة", [r[1] for r in rows])
        self.assertNotIn("المعدود", [r[1] for r in rows])


if __name__ == "__main__":
    import unittest
    unittest.main()
