"""A mark nobody sees in one name (it came with a paste, a scanner or the old program) is left out of an Excel file; it
used to stop every file that held the name."""
import io
import sys
import zipfile
from datetime import timedelta
from decimal import Decimal
from xml.etree import ElementTree

from openpyxl import load_workbook
from openpyxl.cell.cell import Cell

from app.catalog import service as cat
from app.core import xlsx_safe
from app.inventory import service as inv
from app.sales.service import local_today
from tests.test_api import APICase, H

MARKS = "\x00\x07\x0b\x1d\x1f\ufffe\uffff"
NAME = f"Zed{MARKS}ocal 500mg 24 tab"


def as_when_the_program_starts():
    """No Excel file written yet: the library as it comes, and our module not loaded."""
    Cell.check_string = xlsx_safe._check_string
    sys.modules.pop("app.core.xlsx_safe", None)
    if hasattr(sys.modules["app.core"], "xlsx_safe"):
        del sys.modules["app.core"].xlsx_safe


class TestStrayMarks(APICase):
    def setUp(self):
        super().setUp()
        self.http_login()
        self.item = cat.create_item(self.db, self.ctx, {"name_en": "Zedocal 500mg 24 tab", "pack_size": 2, "public_price": 4000})
        with self.db.transaction():
            lot = inv.get_or_create_batch(self.db, self.ctx, self.item, "L1", (local_today() + timedelta(days=400)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=self.item, qty_delta=40, batch_id=lot, movement_type="purchase", unit_cost=Decimal("15"))
            self.db.execute("UPDATE items SET name_en=? WHERE id=?", (NAME, self.item))          # as the old program's move brings it
            self.db.execute("UPDATE suppliers SET name=?", (f"ابن{MARKS} سينا",))
        self.lot, self.supplier = lot, self.db.one("SELECT id FROM suppliers")["id"]
        self.addCleanup(as_when_the_program_starts)

    def opened(self, r):
        """The file opens as Excel opens it: every part of it is a well-made page."""
        self.assertEqual(r.status_code, 200, r.text[:200])
        with zipfile.ZipFile(io.BytesIO(r.content)) as z:
            for part in z.namelist():
                if part.endswith(".xml"):
                    ElementTree.fromstring(z.read(part))
        return [str(c) for ws in load_workbook(io.BytesIO(r.content)).worksheets for row in ws.iter_rows(values_only=True) for c in row if c is not None]

    def test_every_file_of_the_program_is_written(self):
        order = {"groups": [{"supplier_id": self.supplier, "lines": [{"item_id": self.item, "packs": 2}]}]}
        table = {"filename": "x", "sheets": [{"name": f"ت{MARKS}", "columns": [{"label": f"ا{MARKS}"}], "rows": [[NAME], ["=1+1"]]}]}
        for method, path, body, name in (
                ("GET", "/api/export/items.xlsx", None, "Zedocal 500mg 24 tab"), ("POST", "/api/export/xlsx", table, "Zedocal 500mg 24 tab"),
                ("POST", "/api/procurement/plan.xlsx", order, "Zedocal 500mg 24 tab"), ("GET", "/api/reports/distribution.xlsx", None, None),
                ("GET", "/api/procurement/suggestions.xlsx", None, None),
                ("POST", "/api/procurement/clearance.xlsx", {"lines": [{"item_id": self.item, "batch": self.lot, "packs": 1, "discount_bp": 0}]}, "Zedocal 500mg 24 tab")):
            with self.subTest(path=path):
                as_when_the_program_starts()
                cells = self.opened(self.c.request(method, path, json=body, headers=H))
                if name:
                    self.assertTrue(any(name.casefold() in c.casefold() for c in cells), cells[:20])
        self.assertEqual(self.db.one("SELECT name_en FROM items WHERE id=?", (self.item,))["name_en"], NAME)        # the stored name is not touched

    def test_a_name_that_begins_as_a_formula_stays_words(self):
        """With a mark in front of it too: the mark goes, and what is left is still words."""
        with self.db.transaction():
            self.db.execute("UPDATE items SET name_en=? WHERE id=?", ("\x0b=1+1", self.item))
        table = {"filename": "x", "sheets": [{"columns": [{"label": "a"}], "rows": [["\x0b=1+1"]]}]}
        order = {"groups": [{"supplier_id": None, "lines": [{"item_id": self.item, "packs": 2}]}]}
        for method, path, body in (("GET", "/api/export/items.xlsx", None), ("POST", "/api/export/xlsx", table), ("POST", "/api/procurement/plan.xlsx", order)):
            with self.subTest(path=path):
                as_when_the_program_starts()
                r = self.c.request(method, path, json=body, headers=H)
                self.assertIn("=1+1", self.opened(r))
                found = [c for ws in load_workbook(io.BytesIO(r.content)).worksheets for row in ws.iter_rows() for c in row if c.value == "=1+1"]
                self.assertEqual({c.data_type for c in found}, {"s"})
