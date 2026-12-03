"""Review g5: the items workbook (/api/export/items.xlsx) kept a cell object for every value of the whole catalog
(2.4 s at 30,000 items). It is now written row by row (openpyxl write_only) with the same sheet, columns and
values, the formula guard applied as each row is written, and the importer still reads it back. Synthetic data."""
import io
from decimal import Decimal
from unittest import mock

import openpyxl
from openpyxl import load_workbook

from app.catalog import service as cat
from app.dataimport.service import DataImport, export_catalog
from app.inventory import service as inv
from tests.helpers import DBTestCase

HEAD = ["id", "code", "name_en", "name_ar", "active_ingredient", "strength", "dosage_form", "manufacturer",
        "pack_size", "public_price_egp", "barcodes", "stock_base_units", "status"]
MAPPING = {1: "code", 2: "name_en", 3: "name_ar", 4: "active_ingredient", 5: "strength", 6: "dosage_form",
           7: "manufacturer", 8: "pack_size", 9: "public_price", 10: "barcode", 11: "qty"}


class TestItemsExportWriteOnly(DBTestCase):
    def setUp(self):
        super().setUp()
        self.a = cat.create_item(self.db, self.ctx, {"name_en": "Panadol 500mg 24 tab", "name_ar": "بانادول",
                                                     "code": "101", "pack_size": 2, "public_price": 4050,
                                                     "manufacturer": "=GSK", "strength": "-500mg"})
        self.b = cat.create_item(self.db, self.ctx, {"name_ar": "مرهم تجريبي", "code": "102", "pack_size": 1})
        with self.db.transaction():
            self.db.execute("INSERT INTO item_barcodes (org_id, item_id, barcode) VALUES (?,?,?)",
                            (self.ctx.org_id, self.a, "6221025012345"))
            inv.post_movement(self.db, self.ctx, item_id=self.a, qty_delta=7, movement_type="opening",
                              unit_cost=Decimal("15"))

    def test_written_row_by_row(self):
        made = []
        real = openpyxl.Workbook

        def spy(*a, **k):
            made.append(k.get("write_only", False))
            return real(*a, **k)
        with mock.patch.object(openpyxl, "Workbook", spy):
            export_catalog(self.db, self.ctx)
        self.assertEqual(made, [True], "the whole catalog was held as cell objects before saving")

    def test_a_write_only_sheet_without_the_guard_is_refused(self):
        from app.core.xlsx_safe import as_text, text_row
        wb = openpyxl.Workbook(write_only=True)
        ws = wb.create_sheet("x")
        ws.append(["=1+1"])
        with self.assertRaises(ValueError):
            as_text(wb)
        ws2 = openpyxl.Workbook(write_only=True)
        ok = ws2.create_sheet("y")
        ok.append(text_row(ok, ["=1+1", 3, None]))
        as_text(ws2)
        buf = io.BytesIO()
        ws2.save(buf)
        cell = load_workbook(buf)["y"]["A1"]
        self.assertEqual((cell.value, cell.data_type), ("=1+1", "s"))

    def test_same_sheet_columns_values_and_no_formula(self):
        wb = load_workbook(io.BytesIO(export_catalog(self.db, self.ctx)))
        self.assertEqual(wb.sheetnames, ["items"])
        ws = wb["items"]
        rows = list(ws.iter_rows(values_only=True))
        self.assertEqual(list(rows[0]), HEAD)
        by_id = {r[0]: dict(zip(HEAD, r)) for r in rows[1:]}
        self.assertEqual(set(by_id), {self.a, self.b})
        a = by_id[self.a]
        self.assertEqual((a["code"], a["name_en"], a["name_ar"], a["pack_size"], a["public_price_egp"],
                          a["barcodes"], a["stock_base_units"], a["status"], a["manufacturer"], a["strength"]),
                         ("101", "Panadol 500mg 24 tab", "بانادول", 2, 40.5, "6221025012345", 7, "active",
                          "=GSK", "-500mg"))
        b = by_id[self.b]
        self.assertEqual((b["name_en"], b["public_price_egp"], b["barcodes"], b["stock_base_units"]),
                         (None, None, None, 0))
        for row in ws.iter_rows():
            for c in row:
                self.assertNotEqual(c.data_type, "f", c.coordinate)

    def test_the_importer_reads_it_back_as_the_same_items(self):
        di = DataImport(self.db)
        run = di.analyze(self.ctx, export_catalog(self.db, self.ctx), "items.xlsx", mapping=MAPPING)
        got = {r["target_id"]: r for r in di.get(self.ctx, run)["rows"]}
        self.assertEqual(set(got), {self.a, self.b})
        self.assertEqual({r["action"] for r in got.values()}, {"update"})
        d = got[self.a]["data"]
        self.assertEqual((d["code"], d["name_en"], d["name_ar"], d["manufacturer"], d["strength"], d["pack_size"],
                          d["public_price"], d["barcode"], d["qty"]),
                         ("101", "Panadol 500mg 24 tab", "بانادول", "=GSK", "-500mg", 2, "40.5", "6221025012345", "7"))
        self.assertEqual(got[self.b]["data"]["name_ar"], "مرهم تجريبي")


if __name__ == "__main__":
    import unittest
    unittest.main()
