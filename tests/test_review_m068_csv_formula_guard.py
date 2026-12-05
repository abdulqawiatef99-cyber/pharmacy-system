"""Review full-2026-12-04, M-068 (P2, security): the E-Stock move CSV reports were written with a plain
csv.writer, so text that came from E-Stock and starts with = + - @ (or a tab / carriage return) became a live
formula in the owner's Excel. docs/SECURITY.md requires the guard for every export. Fails on develop 3670561."""
import io
import unittest

from app.dataimport.estock_db import _SafeWriter, csv_text


class TestCsvFormulaGuard(unittest.TestCase):
    def test_text_that_excel_would_read_as_a_formula_is_written_as_text(self):
        for raw in ("=1+1", "+1+1", "-1+1", "@SUM(1+1)", "\tcmd", "\rfoo"):
            with self.subTest(raw=raw):
                self.assertEqual(csv_text(raw), "'" + raw)

    def test_a_string_number_stays_a_number(self):
        # the reports hold costs and losses as strings (egp() gives "-45.50"): escaping them makes Excel skip
        # them in a SUM and shows an apostrophe, so a plain number is never escaped (M-068 review)
        for raw in ("-45.50", "-3", "+2.5", "-1,234.00", "12.00", "-0.01"):
            with self.subTest(raw=raw):
                self.assertEqual(csv_text(raw), raw)
        for raw in ("-1+1", "=1+1", "@SUM(1+1)", "-3 apples"):     # anything else stays guarded
            with self.subTest(raw=raw):
                self.assertEqual(csv_text(raw), "'" + raw)

    def test_ordinary_text_and_real_numbers_are_untouched(self):
        self.assertEqual(csv_text("بنادول"), "بنادول")
        self.assertEqual(csv_text(""), "")
        self.assertEqual(csv_text(-5), -5)                     # a real negative number stays a number
        self.assertEqual(csv_text(0), 0)

    def test_every_written_row_goes_through_the_guard(self):
        buf = io.StringIO()
        w = _SafeWriter(buf)
        w.writerow(["1", "V1", "=1+1", "@SUM(1+1)", "emp_tel: @SUM(1+1) 01222222222"])
        w.writerow(["2", "V2", "-3", 12.5, "عادي"])
        rows = buf.getvalue().splitlines()
        self.assertIn("'=1+1", rows[0])
        self.assertIn("'@SUM(1+1)", rows[0])
        self.assertIn("emp_tel: @SUM(1+1) 01222222222", rows[0])   # text that starts with a word is text
        self.assertTrue(rows[1].startswith("2,V2,-3,12.5,"))


if __name__ == "__main__":
    unittest.main()


class TestRealReportFiles(unittest.TestCase):
    """The guard on the real path: write_reports() itself, not csv_text in isolation."""

    def plan(self):
        from types import SimpleNamespace as NS
        return NS(
            dq=[{"severity": "review", "table": "invoices", "estock_id": "7", "code": "C", "field": "value",
                 "estock_value": "-5", "action": "kept", "value_egp": "-45.50"},
                {"severity": "info", "table": "items", "estock_id": "8", "code": "C", "field": "expiry",
                 "estock_value": "=1+1", "action": "kept", "value_egp": "12.00"}],
            suppliers=[{"estock_id": "1", "code": "V1", "name": "=1+1", "phone": "01111111111",
                        "contacts": ["emp_tel: @SUM(1+1) 01222222222"], "internal": False, "kind": "supplier",
                        "estock_balance": 0}],
            customers=[], items=[], blocking=[],
            hospital=[{"store_id": 2, "pa_id": "9", "product_id": "p1", "code": "C1", "name_en": "Panadol",
                       "amount": -3, "expiry": "2028-01-31", "buy_price": "-2.5", "sell_price": "5",
                       "value": "-7.50"}],
            stock_source={"decision": {"key": "k", "why": "w"}, "candidates": [], "stores": [], "chosen_stores": []},
            checks={}, rules={}, issue=lambda *a, **k: None)

    def test_the_owner_gets_numbers_as_numbers_and_formulas_as_text(self):
        import csv
        import tempfile
        from pathlib import Path
        from unittest import mock
        from app.dataimport import estock_db as ed
        with tempfile.TemporaryDirectory() as d, mock.patch.object(ed, "write_openings", lambda plan, path: None):
            paths = ed.write_reports(Path(d), self.plan(), {"ok": True, "mismatches": []}, {})
            quality = list(csv.reader(open(paths["data_quality"], encoding="utf-8-sig")))
            hospital = list(csv.reader(open(paths["hospital_stock"], encoding="utf-8-sig")))
            contacts = list(csv.reader(open(paths["supplier_contacts"], encoding="utf-8-sig")))
        self.assertEqual(quality[1][5], "-5")               # E-Stock value: a number, not "'-5"
        self.assertEqual(quality[1][7], "-45.50")           # cost column: a number Excel can sum
        self.assertEqual(quality[2][5], "'=1+1")            # a formula stays guarded
        self.assertEqual(quality[2][7], "12.00")
        self.assertEqual(hospital[1][4], "-3")              # a real int quantity
        self.assertEqual(hospital[1][6], "-2.5")            # buy price as E-Stock sent it
        self.assertEqual(hospital[1][8], "-7.50")           # the value column
        self.assertEqual(contacts[1][2], "'=1+1")
        self.assertEqual(contacts[1][4], "emp_tel: @SUM(1+1) 01222222222")
