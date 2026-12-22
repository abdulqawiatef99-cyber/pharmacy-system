"""Findings of the full review of 22/12/2026 (money and stock, access): a zero typed for a supplier's return, months far
off, a hidden item named through four doors, and requests of a wrong shape that answered 500. Synthetic data only."""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from decimal import Decimal
from unittest import mock
from uuid import uuid4

from app.catalog import service as cat, suggest_sections
from app.core import clock, people
from app.core.errors import Forbidden, NotFound, ValidationFailed
from app.finance import expenses, payroll, schedules
from app.inventory import service as inventory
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
    def back(self, note=None, ctx=None, **line):
        return returns.create(self.db, ctx or self.ctx, self.sup, [{"item_id": self.item, "batch_id": self.batch(), "qty_packs": 2,
                                                                    "reason": "expired", **line}], note, explicit_unit_values=True)

    def told(self):
        n = self.db.one("SELECT severity, body FROM notifications WHERE kind='supplier_return' ORDER BY rowid DESC LIMIT 1")
        a = self.db.one("SELECT after_json FROM audit_log WHERE action='supplier.return' ORDER BY rowid DESC LIMIT 1")
        return n["severity"], n["body"], json.loads(a["after_json"])["for_nothing"]

    def asked(self, worth, **line):
        with self.assertRaises(ValidationFailed) as refused:
            self.back(**line)
        self.assertEqual((refused.exception.code, refused.exception.details["worth"]), ("zero_reason_required", worth))
        self.assertIn(f"{worth / 100:.2f}", refused.exception.message)

    def test_it_needs_a_reason_of_its_own(self):
        """Two boxes bought at 32.00 left the shelf and the supplier was still owed 320.00, with no question asked. The
        note is not the reason: it is usually the representative's name (independent review of 922)."""
        for value in ({"box_value": 0}, {"unit_value": 0}):
            for why in ({}, {"zero_reason": None}, {"zero_reason": " . "}, {"note": "محمد"}):
                with self.subTest(value=value, why=why):
                    self.asked(6400, **value, **why)
        self.assertEqual((self.on_hand(), self.balance()), (200, 32000))
        done = self.back("محمد", box_value=0, zero_reason="المورد لا يعوّض هذه التشغيلة")
        self.assertEqual((done["total"], self.on_hand(), self.balance()), (0, 160, 32000))
        severity, body, kept = self.told()
        self.assertEqual((severity, kept), ("warning", [{"item_id": self.item, "worth": 6400, "why": "المورد لا يعوّض هذه التشغيلة"}]))
        self.assertIn("المورد لا يعوّض هذه التشغيلة", body)

    def test_one_reason_does_not_answer_for_another_line(self):
        other = cat.create_item(self.db, self.ctx, {"name_en": "Second tab", "pack_size": 1, "public_price": 1000})
        with self.db.transaction():
            inventory.post_movement(self.db, self.ctx, item_id=other, qty_delta=5, movement_type="opening", unit_cost=Decimal("8"))
        lines = [{"item_id": self.item, "batch_id": self.batch(), "qty_packs": 1, "reason": "expired", "box_value": 0, "zero_reason": "بلا تعويض"},
                 {"item_id": other, "qty_base": 1, "reason": "expired", "unit_value": 0}]
        with self.assertRaises(ValidationFailed) as refused:
            returns.create(self.db, self.ctx, self.sup, lines, explicit_unit_values=True)
        self.assertEqual((refused.exception.code, refused.exception.details["item_id"], refused.exception.details["line"]),
                         ("zero_reason_required", other, 1))
        self.assertEqual(self.on_hand(), 200)
        # one item and lot on two lines: the refusal says which of the two it asks about
        twice = [dict(lines[0]), {k: v for k, v in lines[0].items() if k != "zero_reason"}]
        with self.assertRaises(ValidationFailed) as refused:
            returns.create(self.db, self.ctx, self.sup, twice, explicit_unit_values=True)
        self.assertEqual(refused.exception.details["line"], 1)

    def test_a_value_or_none_asks_nothing(self):
        self.assertEqual(self.back(box_value=1)["total"], 2)
        self.assertEqual(self.back()["total"], 6400)
        self.assertEqual(self.told()[::2], ("info", None))

    def test_an_item_with_no_cost_and_nothing_typed(self):
        """It went out at 0.00 with no word."""
        bare = cat.create_item(self.db, self.ctx, {"name_en": "Bare tab", "pack_size": 1, "public_price": 5500})
        with self.db.transaction():
            inventory.post_movement(self.db, self.ctx, item_id=bare, qty_delta=5, movement_type="opening")
        line = {"item_id": bare, "batch_id": None, "qty_packs": 1}
        with self.assertRaises(ValidationFailed) as refused:
            self.back(**line)
        self.assertEqual((refused.exception.code, refused.exception.details), ("value_required", {"item_id": bare, "line": 0}))
        self.assertEqual(self.back(**line, box_value=2000)["total"], 2000)
        self.assertEqual(self.back(**line, box_value=0)["total"], 0)
        self.assertEqual((self.told()[0], self.told()[2]), ("warning", [{"item_id": bare, "worth": None, "why": None}]))
        # a person who may return and does not see values is not stopped: the owner is told
        uid = people.add_user(self.db, self.ctx, username="pharma1", full_name="P", password=PW, role_code="pharmacist")
        for perm, mode in (("purchases.approve", "grant"), ("purchases.return_by_box", "grant"), ("costs.read", "deny"), ("suppliers.pay", "deny")):
            people.set_exception(self.db, self.ctx, uid, perm, mode)
        self.back(ctx=self.login("pharma1", PW), **line)
        severity, body, kept = self.told()
        self.assertEqual((severity, kept), ("warning", [{"item_id": bare, "worth": None, "why": None}]))
        self.assertIn("ليس له تكلفة", body)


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

    def test_a_salary(self):
        """The salary of 2099-01, with a bonus of 500.00, was approved and paid from the drawer (independent review of 922)."""
        for far in ("1999-01", "2099-01", month(-13), month(13)):
            with self.subTest(far), self.assertRaises(ValidationFailed) as refused:
                payroll.approve(self.db, self.ctx, self.uid, far, bonus=50000)
            self.assertEqual(refused.exception.code, "far_month")
        for near in (month(-12), month(0), month(12)):
            payroll.approve(self.db, self.ctx, self.uid, near, bonus=1000)
            payroll.pay(self.db, self.ctx, self.uid, near, "drawer")
        self.assertEqual(self.drawer(), 97000)

    def test_the_first_month_of_a_scheduled_expense(self):
        """1999-01 was saved, offered as late and paid; 2099-01 was saved and never came up (independent review of 922)."""
        cat_id = self.db.one("SELECT id FROM expense_categories WHERE org_id=? LIMIT 1", (self.ctx.org_id,))["id"]
        item = lambda start, sid=None, **more: schedules.save(self.db, self.ctx, {     # noqa: E731
            "name": "إيجار", "category_id": cat_id, "amount": 1000, "day_of_month": 1, "start_month": start, "paid_from": "drawer", **more}, sid)
        for far in ("1999-01", "2099-01", month(-13), month(13)):
            with self.subTest(far), self.assertRaises(ValidationFailed) as refused:
                item(far)
            self.assertEqual(refused.exception.code, "far_month")
        sid = item(month(-12))["id"]
        item(month(12))
        # an item that is years old by now is still edited, with the first month it has
        with self.db.transaction():
            self.db.execute("UPDATE expense_schedules SET start_month=? WHERE id=?", (month(-40), sid))
        self.assertEqual(item(month(-40), sid, amount=2000)["amount"], 2000)
        with self.assertRaises(ValidationFailed):
            item(month(-41), sid)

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

    def pharmacist(self):
        uid = people.add_user(self.db, self.ctx, username="pharma1", full_name="P", password=PW, role_code="pharmacist")
        people.set_exception(self.db, self.ctx, uid, "purchases.approve", "grant")
        a = self.login("pharma1", PW)
        self.assertTrue(a.can("purchases.read") and a.can("purchases.approve") and a.can("items.write") and not a.can("items.hidden"))
        return a

    def test_the_doors_that_were_left(self):
        """Independent review of 922: the price review of an approved invoice, and the suggested sections. The supplier's
        invoice he returns from names it: two hidden items that read the same would send the wrong one back."""
        a = self.pharmacist()
        with self.db.transaction():
            self.db.execute("UPDATE items SET hidden=1, public_price=5000, dosage_form='tablet', category_id=NULL WHERE id=?", (self.item,))
            if not self.db.one("SELECT 1 FROM categories WHERE name=? AND org_id=?", (suggest_sections.MEDICINES, self.ctx.org_id)):
                self.db.execute("INSERT INTO categories (id, org_id, name, no_return) VALUES ('med',?,?,0)", (self.ctx.org_id, suggest_sections.MEDICINES))
        sections = lambda c: suggest_sections.suggest(self.db, c)      # noqa: E731
        read = lambda c: str(self.p.price_review(c, self.inv)["changes"])      # noqa: E731
        self.assertIn("صنف مخفي", read(a))
        self.assertNotIn("Box tab", read(a))
        self.assertIn("Box tab", read(self.ctx))
        self.assertIn("Box tab", str(returns.from_invoice(self.db, a, self.sup, "INV-1")["lines"]))
        self.assertNotIn("Box tab", str(sections(a)))
        self.assertIn("Box tab", str(sections(self.ctx)))

    def test_the_paper_the_supplier_signs_names_the_goods(self):
        a = self.pharmacist()
        done = returns.create(self.db, a, self.sup, [{"item_id": self.item, "batch_id": self.batch(), "qty_packs": 1, "reason": "expired"}])
        with self.db.transaction():
            self.db.execute("UPDATE items SET hidden=1 WHERE id=?", (self.item,))
        self.http_login("pharma1", PW)
        self.assertNotIn("Box tab", self.c.get(f"/api/supplier-returns/{done['id']}", headers=H).text)
        self.assertIn("Box tab", self.c.get(f"/supplier-return/{done['id']}", headers=H).text)
        with mock.patch("app.printing.documents._send", side_effect=lambda db, ctx, rows, *a: rows):
            self.assertIn("BOX TAB", str(documents.print_supplier_return(self.db, a, done["id"])))

    def test_a_new_item_is_not_saved_hidden_by_who_may_not_hide(self):
        """It was saved, and the answer was «غير موجود»: he would type it again."""
        a = self.pharmacist()
        people.set_exception(self.db, self.ctx, a.user_id, "items.price", "grant")
        a, before = self.login("pharma1", PW), self.db.one("SELECT count(*) n FROM items")["n"]
        with self.assertRaises(Forbidden):
            cat.create_item(self.db, a, {"name_en": "Betatest 10mg", "pack_size": 1, "public_price": 1000, "hidden": True})
        self.assertEqual(self.db.one("SELECT count(*) n FROM items")["n"], before)
        cat.create_item(self.db, a, {"name_en": "Betatest 10mg", "pack_size": 1, "public_price": 1000, "hidden": False})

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
        r = self.c.request(method, path, content=json.dumps(body), headers={**self.key(), "Content-Type": "application/json"})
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

    def test_other_names_and_what_no_text_can_be(self):
        """What the independent review of 922 found left: a list or a number under other names, half of a character, a
        number of thousands of digits, and bytes that are no text."""
        for method, path, body in (("POST", "/api/sales", {"customer_id": ["x"]}), ("POST", "/api/purchases", {"supplier_id": ["x"]}),
                                   ("POST", "/api/customers", {"name": "Two", "notes": ["x"]}), ("POST", "/api/customers", {"name": "Two", "phone": 5}),
                                   ("PATCH", f"/api/customers/{self.cus}", {"notes": {"a": 1}}), ("PATCH", f"/api/customers/{self.cus}", {"phone2": ["x"]}),
                                   ("POST", "/api/suppliers", {"name": "S2", "phone": ["x"]}), ("POST", "/api/suppliers", {"name": ["x"]}),
                                   ("POST", f"/api/suppliers/{self.sup}/pay", {"amount": 100, "method": "drawer", "ref": ["x"]}),
                                   ("POST", "/api/customers", {"name": "a\ud83d"}), ("POST", "/api/customers", {"name": "x", "tags": ["\udc00"]})):
            self.refused(method, path, body)
        for raw in (b'{"amount": ' + b"9" * 4400 + b"}", b'{"name": "\xff\xfe"}'):
            r = self.c.post("/api/customers", content=raw, headers={**self.key(), "Content-Type": "application/json"})
            self.assertEqual(r.status_code, 422, r.text[:200])
        ok = self.c.post("/api/customers", json={"name": "وردة 🌹", "notes": "x"}, headers=self.key())
        self.assertEqual(ok.status_code, 201, ok.text[:200])

    def test_what_the_screens_send_under_the_same_names_is_taken(self):
        """«phone» is a switch of the label, and «notes» holds the dispensing notes: both screens could not save for an hour
        of 22/12/2026, on this branch (independent review of 922)."""
        cfg = self.c.get("/api/settings/receipt", headers=H).json()
        label = {"label_size": cfg["label_size"], "label_barcode_source": cfg["label_barcode_source"], "label_fields": {**cfg["label_fields"], "phone": False}}
        self.assertEqual(self.c.put("/api/settings/receipt", json=label, headers=self.key()).status_code, 200)
        self.assertEqual(self.c.post("/api/print/label-preview", json=label, headers=self.key()).status_code, 200)
        r = self.c.put("/api/settings/dispensing-notes", json={"notes": {"gabapentin": {"enabled": False, "rules": ["روشتة سارية"]}}}, headers=self.key())
        self.assertEqual((r.status_code, r.json()["gabapentin"]["enabled"]), (200, False))

    def test_the_reads(self):
        for path in ("/api/sales?day=2026-12-22T99:99", "/api/sales?day=x", "/api/sales/summary?day=x", "/api/sales?no=" + "9" * 23,
                     "/api/money/movements?from=9999-12-31", "/api/money/summary?from=9999-12-31",
                     "/api/reports/day-review?day=9999-12-31"):
            with self.subTest(path):
                r = self.c.get(path, headers=H)
                self.assertEqual(r.status_code, 422, r.text[:200])
        today = local_today()
        for path in (f"/api/sales?day={today}", f"/api/money/summary?from={today - timedelta(days=3)}&to={today}"):
            self.assertEqual(self.c.get(path, headers=H).status_code, 200, path)

    def test_the_reads_on_windows(self):
        """The pharmacy's PC: no zone names, so the machine's own clock is asked, and Windows answers a day after the year 3000 with an
        OSError. Three reads answered 500 there (the first Windows run of release 40)."""
        class WindowsClock(datetime):
            def astimezone(self, tz=None):
                if tz is None and self.year > 3000:
                    raise OSError(22, "Invalid argument")
                return super().astimezone(tz)
        with mock.patch.object(clock, "PHARMACY_TZ", None), mock.patch.object(clock, "datetime", WindowsClock):
            self.test_the_reads()
            self.assertEqual(clock.local_day_text("3500-01-01T00:00:00.000000Z"), "3500-01-01")

    def test_a_fault_of_the_program_stays_a_fault(self):
        with mock.patch.object(Sales, "day_summary", side_effect=ValueError("a real one")), self.assertLogs("pharm", "ERROR"):
            r = self.c.get(f"/api/sales/summary?day={local_today()}", headers=H)
        self.assertEqual(r.status_code, 500)

    def test_the_report_of_an_open_shift_can_be_drawn(self):
        CashDrawer(self.db).open(self.ctx, 100000)
        shift = self.db.one("SELECT id FROM cash_shifts")["id"]
        rows = documents.shift_rows("P", CashDrawer(self.db).report(self.ctx, shift), receipt.get(self.db, self.ctx.org_id))
        self.assertIn("المتوقع في الخزينة", [r[1] for r in rows])
        self.assertNotIn("المعدود", [r[1] for r in rows])
        self.http_login()
        page = self.c.get(f"/shift-report/{shift}", headers=H)
        self.assertEqual(page.status_code, 200)
        self.assertNotIn("المعدود", page.text)


if __name__ == "__main__":
    import unittest
    unittest.main()
