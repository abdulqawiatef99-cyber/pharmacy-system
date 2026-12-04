"""Owner request 36 (2/12): one supplier's purchase invoices in the order of the supplier's statement.

The list was always newest first, and a click on «رقم فاتورة المورد» sorted the numbers as text (10 before 9)
and only the rows the screen got. `order=date` / `order=number` sort on the server, oldest / smallest first,
numbers compared as numbers. Read only: no figure changes."""
from pathlib import Path

from app.catalog import service as cat
from app.core.errors import ValidationFailed
from app.purchasing import service as purch_svc
from tests.test_api import APICase, H

ROOT = Path(__file__).resolve().parent.parent
APP_JS = (ROOT / "app" / "web" / "app.js").read_text(encoding="utf-8")


class TestPurchaseListOrder(APICase):
    def setUp(self):
        super().setUp()
        self.sup = cat.create_supplier(self.db, self.ctx, name="Synthetic Supplier R36")
        self.other = cat.create_supplier(self.db, self.ctx, name="Synthetic Supplier R36 B")
        rows = [("a", "10", "2026-03-05", self.sup), ("b", "0009", "2026-03-20", self.sup),
                ("c", "100", "2026-03-01", self.sup), ("d", "B-7", "2026-03-02", self.sup),
                ("e", "9", "2026-03-03", self.sup), ("f", None, "2026-03-04", self.sup),
                ("i", "A-100", "2026-03-08", self.sup),
                ("g", "99999999999999999999999", "2026-03-06", self.sup), ("h", "1", "2026-03-07", self.other)]
        with self.db.transaction():
            for k, no, day, sup in rows:
                self.db.execute(
                    "INSERT INTO purchase_invoices (id, org_id, branch_id, supplier_id, status, source_type, invoice_no,"
                    " invoice_date, computed_total, created_at) VALUES (?,?,?,?, 'approved', 'manual', ?, ?, 1000, ?)",
                    (f"r36-{k}", self.ctx.org_id, self.ctx.branch_id, sup, no, day, f"2026-03-25T10:00:0{ord(k) - 97}.000Z"))
        self.http_login()

    def _ids(self, extra):
        r = self.c.get(f"/api/purchases?from=2026-03-01&to=2026-03-31&supplier={self.sup}&totals=1{extra}", headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        return [x["id"][4:] for x in r.json()["rows"]]

    def test_default_is_still_newest_first(self):
        self.assertEqual(self._ids(""), ["b", "i", "g", "a", "f", "e", "d", "c"])

    def test_by_date_oldest_first_like_a_statement(self):
        self.assertEqual(self._ids("&order=date"), ["c", "d", "e", "f", "a", "g", "i", "b"])

    def test_by_number_compares_numbers_as_numbers(self):
        # 9 (two invoices, the older first though the newer is written 0009), 10, 100, the very long number,
        # then the numbers with letters as text whatever their length (A-100 before B-7), then the one with none
        self.assertEqual(self._ids("&order=number"), ["e", "b", "a", "c", "g", "i", "d", "f"])

    def test_same_date_falls_back_to_the_number(self):
        with self.db.transaction():
            self.db.execute("UPDATE purchase_invoices SET invoice_date='2026-03-10' WHERE org_id=? AND supplier_id=?",
                            (self.ctx.org_id, self.sup))
        # 0009 and 9 are the same number on the same day: the one entered first comes first
        self.assertEqual(self._ids("&order=date"), ["b", "e", "a", "c", "g", "i", "d", "f"])

    def test_totals_do_not_change_with_the_order(self):
        base = "/api/purchases?from=2026-03-01&to=2026-03-31&totals=1&supplier=" + self.sup
        want = self.c.get(base, headers=H).json()["totals"]
        self.assertEqual(want, {"count": 8, "approved_count": 8, "approved_total": 8000})
        for o in ("date", "number"):
            self.assertEqual(self.c.get(base + "&order=" + o, headers=H).json()["totals"], want)

    def test_plain_list_takes_the_order_too(self):
        r = self.c.get(f"/api/purchases?supplier={self.sup}&order=number", headers=H)
        self.assertEqual([x["id"][4:] for x in r.json()], ["e", "b", "a", "c", "g", "i", "d", "f"])

    def test_unknown_order_is_refused(self):
        r = self.c.get("/api/purchases?order=price", headers=H)
        self.assertEqual(r.status_code, 422, r.text)
        with self.assertRaises(ValidationFailed):
            purch_svc.Purchasing(self.db).list(self.ctx, order="x; DROP TABLE items")

    def test_other_pharmacy_rows_never_come(self):
        from app.core import accounts
        o = accounts.create_organization(self.db, name="Synthetic Other R36", owner_username="other36",
                                         owner_full_name="Other", owner_password="Other-Pass-2026")
        with self.db.transaction():
            self.db.execute("INSERT INTO purchase_invoices (id, org_id, branch_id, supplier_id, status, source_type,"
                            " invoice_no, invoice_date) VALUES ('r36-x', ?, ?, ?, 'approved', 'manual', '2', '2026-03-09')",
                            (o["org_id"], o["branch_id"], self.sup))
        self.assertNotIn("x", self._ids("&order=number"))


class TestPurchaseListOrderScreen(APICase):
    def test_screen_has_the_order_choice_and_sends_it(self):
        self.assertIn('id="puOrd"', APP_JS)
        for text in ("الأحدث الأول", "بالتاريخ (زي كشف حساب المورد)", "برقم فاتورة المورد"):
            self.assertIn(text, APP_JS)
        self.assertIn('qs.set("order", $("#puOrd").value)', APP_JS)
        # the server's order is shown as it came: a column click made before does not re-sort it
        self.assertRegex(APP_JS, r'\$\("#puOrd"\)\.addEventListener\("change",[^\n]*PU_SORT = \{ k: null')
