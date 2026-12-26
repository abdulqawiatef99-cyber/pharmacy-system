"""A supplier's sheet that writes a dash where there is nothing: the cell is empty, and is not «there and could not be read» (26/12/2026).
A dash for the bonus stopped every line of the invoice, and one for the code was learned as the code of the first item that had none. Invented data."""
from datetime import timedelta

from app.catalog import service as cat
from app.core.clock import local_today
from app.purchasing.importers.table import _empty, grid_to_invoice
from app.purchasing.service import Purchasing
from tests.helpers import DBTestCase

DASHES = ("-", " - ", "—", "–", "--")


class TestADashIsNothing(DBTestCase):
    def setUp(self):
        super().setUp()
        self.p, self.exp = Purchasing(self.db), (local_today() + timedelta(days=700)).strftime("%m/%Y")
        for name in ("Zanlate 10mg Tab", "Morvexin 20mg Cap"):
            cat.create_item(self.db, self.ctx, {"name_en": name, "public_price": 2000}, force=True)
        self.sup = cat.create_supplier(self.db, self.ctx, name="Synthetic supplier")

    def read(self, heads, *rows):
        text = "\n".join((heads, *rows)) + "\n"
        return self.p.get(self.ctx, self.p.import_file(self.ctx, text.encode(), "sheet.csv", supplier_id=self.sup))

    def test_a_dash_is_an_empty_cell_and_a_letter_is_not(self):
        def stops(n, bonus, disc, net, total):
            d = self.read("Item,Qty,Bonus,Public Price,Discount,Net Price,Total,Batch,Expiry",
                          f"Zanlate 10mg Tab,10,{bonus},20.00,{disc},{net},{total},B{n},{self.exp}")
            line = d["lines"][0]
            self.assertEqual((line["bonus_qty"], line["unit_net_price"], line["line_total"]), (0, 1500, 15000))
            return [(x["code"], x["field"]) for x in d["issues"] if x["line_id"] and x["code"] != "public_price_changed"]

        for n, dash in enumerate(DASHES):
            with self.subTest(dash):
                self.assertEqual(stops(f"a{n}", dash, 25, dash, dash), [])
                self.assertEqual(stops(f"b{n}", dash, dash, "15.00", dash), [])
        self.assertIn(("unreadable", "bonus_qty"), stops("c", "x", 25, "15.00", "150.00"))

    def test_ten_and_two_beside_a_bonus_of_nothing(self):
        heads = "Item,Qty,Bonus,Public Price,Discount,Batch,Expiry"
        for n, none in enumerate((*DASHES, "", "0")):
            with self.subTest(none):
                line = self.read(heads, f"Zanlate 10mg Tab,10+2,{none},20.00,25,B{n},{self.exp}")["lines"][0]
                self.assertEqual((line["qty"], line["bonus_qty"]), (10, 2))
        asked = self.read(heads, f"Zanlate 10mg Tab,10+2,x,20.00,25,B9,{self.exp}")
        self.assertIsNone(asked["lines"][0]["qty"])

    def test_a_dash_is_no_code_no_barcode_and_no_lot(self):
        heads = "Code,Barcode,Item,Qty,Public Price,Discount,Batch,Expiry"
        first = self.read(heads, f"-,-,Zanlate 10mg Tab,10,20.00,25,-,{self.exp}")
        self.assertEqual([first["lines"][0][k] for k in ("raw_code", "raw_barcode", "batch_no")], [None] * 3)
        cat.set_supplier_code(self.db, self.ctx, self.sup, "ZN-7", first["lines"][0]["item_id"])                       # a dash inside a code is a part of it
        kept = self.read(heads, f"ZN-7,622-1,Zanlate 10mg Tab,10,20.00,25,B-7,{self.exp}")["lines"][0]
        self.assertEqual([kept[k] for k in ("raw_code", "raw_barcode", "batch_no", "match_method")], ["ZN-7", "622-1", "B-7", "supplier_code"])

    def test_a_name_with_dashes_alone_is_no_line_and_a_total_with_a_nought_is_the_total(self):
        rows = [["Item", "Qty", "Public Price", "Total"], ["Zanlate 10mg Tab", 10, 20, 200], ["Tablets", "-", " — ", "-"], ["Total of all", 0, None, 200], ["Total Zan cream", 1, 30, 30]]
        inv = grid_to_invoice(rows)
        self.assertEqual(([x.raw_name for x in inv.lines], inv.declared_total), (["Zanlate 10mg Tab", "Total Zan cream"], 200))

    def test_what_is_written_is_not_nothing(self):
        self.assertEqual([x for x in (None, "", " ", "\u00a0", *DASHES) if not _empty(x)], [])
        self.assertEqual([x for x in (0, 0.0, "0", "-5", "x", ".", "/", "B-7") if _empty(x)], [])
