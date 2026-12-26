"""A supplier's file that writes a box as 10.005, or a discount as 17.857142%: the line is worth what its paper says, rounded once (26/12/2026). The box
was rounded first and then multiplied: ten thousand of them were owed to the supplier at fifty pounds more, and entered the stock so. Synthetic data."""
import io
import random
import unittest
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from fractions import Fraction

from openpyxl import Workbook

from app import config
from app.catalog import service as cat
from app.core.clock import local_today
from app.procurement import suppliers
from app.purchasing import entry_settings
from app.purchasing.model import ExtractedLine
from app.purchasing.service import Purchasing
from tests.helpers import DBTestCase

FAR = (local_today() + timedelta(days=900)).strftime("%m/%Y")


class TestPaperTotal(unittest.TestCase):
    def total(self, **k):
        return ExtractedLine(raw_name="Zan", **{n: Decimal(v) if isinstance(v, str) else v for n, v in k.items()}).paper_total()

    def test_only_where_a_figure_is_not_kept_whole(self):
        self.assertEqual(self.total(qty=10000, unit_net_price="10.005"), 10_005_000)
        self.assertEqual(self.total(qty=3, unit_net_price="10.005"), 3002)                   # 30.015, once and half up
        self.assertEqual(self.total(qty=10000, public_price="20", discount_pct="17.857142857"), 16_428_571)
        self.assertEqual(self.total(qty=100, public_price="20.005", discount_pct="10"), 180_045)
        for whole in ({"qty": 5, "unit_net_price": "10.05"}, {"qty": 5, "public_price": "20", "discount_pct": "17.85"}, {"qty": 5, "unit_net_price": "10.005", "line_total": "50.03"},
                      {"unit_net_price": "10.005"}, {"qty": 0, "unit_net_price": "10.005"}, {"qty": -5, "unit_net_price": "10.005"}, {"qty": 5, "unit_net_price": "10.005", "confidence": {"line_total": 0.0}}, {"qty": 5, "public_price": "20.005"}):
            self.assertIsNone(self.total(**whole), whole)


class TestTheInvoice(DBTestCase):
    def setUp(self):
        super().setUp()
        self.p = Purchasing(self.db, replace(config.load(), upload_dir=self.tmp / "u"))
        self.sup = cat.create_supplier(self.db, self.ctx, name="Alpha")
        self.item = cat.create_item(self.db, self.ctx, {"name_en": "Zantab 20 tab", "pack_size": 2, "public_price": 2000, "is_drug": 1, "vat_bp": 1400})

    def imported(self, head, *rows):
        wb = Workbook()
        for r in (["Item", "Exp", *head], *(["Zantab 20 tab", FAR, *r] for r in rows)):
            wb.active.append(r)
        out = io.BytesIO()
        wb.save(out)
        iid = self.p.import_file(self.ctx, out.getvalue(), "a.xlsx", self.sup)
        for ln in self.p.get(self.ctx, iid)["lines"]:
            self.p.update_line(self.ctx, iid, ln["id"], {"item_id": self.item}, None)
        self.p.update_header(self.ctx, iid, {"invoice_no": iid[-8:], "invoice_date": local_today().isoformat()}, None)
        return iid

    def test_the_supplier_is_owed_what_the_paper_says_and_a_box_costs_it(self):
        iid = self.imported(["Qty", "Public Price", "Net Price"], [10000, 20, 10.005])
        d = self.p.get(self.ctx, iid)
        self.assertEqual((d["lines"][0]["unit_net_price"], d["lines"][0]["line_total"], d["invoice"]["computed_total"]), (1001, 10_005_000, 10_005_000))
        self.assertEqual([i["code"] for i in d["issues"] if i["code"].startswith("line_total")], [])
        for i in d["issues"]:
            if i["level"] == "error":
                self.p.acknowledge(self.ctx, iid, i["code"], "a large order", i["line_id"], None)
        self.p.approve(self.ctx, iid, None)
        self.assertEqual(suppliers.balance(self.db, self.ctx.org_id, self.sup), 10_005_000)
        self.assertEqual(self.db.one("SELECT unit_cost FROM stock_movements")[0], "5.002500")                      # a strip of two

    def test_a_tax_stands_on_top_and_an_edit_works_it_out_again(self):
        iid = self.imported(["Qty", "Public Price", "Net Price", "VAT"], [1000, 20, 10.005, 1400.7], [1000, 20, 10.005, 0.03])
        lines = self.p.get(self.ctx, iid)["lines"]
        self.assertEqual([ln["line_total"] for ln in lines], [1_000_500 + 140_070, 1_001_003])                      # a tax under the rounding itself: as it was
        d = self.p.update_line(self.ctx, iid, lines[0]["id"], {"qty": 10}, None)
        self.assertEqual(d["lines"][0]["line_total"], 10 * 1001 + 140_070)
        entry_settings.save_vat_button(self.db, self.ctx, {"vat_button": True})
        again = self.imported(["Qty", "Public Price", "Net Price"], [1000, 20, 10.005])
        self.p.apply_vat(self.ctx, again, None)
        self.p.undo_vat(self.ctx, again, None)
        self.assertEqual(self.p.get(self.ctx, again)["invoice"]["computed_total"], 1_000_500)

    def test_a_tax_smaller_than_the_rounding_is_owed_once(self):
        """17.857142857% off 20.00 is 16.43 a box, and a thousand of them 43 piasters under a thousand times that: beside a tax of one pound the total looked like
        a total before its tax, and the pound was owed twice (Codex, 26/12/2026). It was asked before the net price of the line was worked out."""
        rnd, sheets, as_paper = random.Random(1857), [("Discount", [[1000, 20, 17.857142857, 1]])], []
        for _ in range(60):
            net = rnd.random() < 0.3
            sheets.append(("Net Price" if net else "Discount", [[rnd.randint(1, 5000), rnd.randint(5000, 90000) / 1000, rnd.randint(1_000_000, 4_999_999 if net else 45_000_000) / 1_000_000,
                                                                 rnd.randint(1, 400) / 100] for _ in range(rnd.randint(1, 6))]))
        for name, rows in sheets:
            d = self.p.get(self.ctx, self.imported(["Qty", "Public Price", name, "VAT"], *rows))
            self.assertEqual(d["invoice"]["computed_total"], sum(ln["line_total"] for ln in d["lines"]), (name, rows))      # the tax is in each total, and none is left to add
            for ln, (qty, price, figure, tax) in zip(d["lines"], rows, strict=True):
                paper = Fraction(str(figure)) * qty * 100 if name == "Net Price" else Fraction(str(price)) * qty * (100 - Fraction(str(figure)))
                before = Fraction(ln["unit_net_price"] * qty if name == "Net Price" else Fraction(ln["public_price"] * qty * (10000 - ln["discount_bp"]), 10000))
                alone = ln["line_total"] - round(tax * 100)
                as_paper.append(abs(alone - paper) <= Fraction(1, 2))
                self.assertTrue(as_paper[-1] or abs(alone - before) <= Fraction(1, 2), (name, rows))                        # where it cannot stand beside so small a tax: as it was worked out before
        self.assertGreater(sum(as_paper), len(as_paper) // 3)                                                               # of taxes this small: the others stay as on every line, below

    def test_random_sheets_add_up_to_their_paper(self):
        rnd = random.Random(1005)
        for n in range(40):
            net, rows, paper = rnd.random() < 0.5, [], []
            for _ in range(rnd.randint(1, 8)):
                qty, price = rnd.randint(1, 900), Decimal(rnd.randint(2000, 90000)) / 100
                figure = Decimal(rnd.randint(1_000_000, 19_999_999)) / 1_000_000 if net else Decimal(rnd.randint(5_000_000, 45_000_000)) / 1_000_000
                rows.append([qty, float(price), float(figure)])
                paper.append(Fraction(figure) * qty * 100 if net else Fraction(price) * qty * (100 - Fraction(figure)))
            d = self.p.get(self.ctx, self.imported(["Qty", "Public Price", "Net Price" if net else "Discount"], *rows))
            for ln, want in zip(d["lines"], paper, strict=True):
                self.assertLessEqual(abs(ln["line_total"] - want), Fraction(1, 2), (n, rows))
            self.assertEqual(d["invoice"]["computed_total"], sum(ln["line_total"] for ln in d["lines"]))


if __name__ == "__main__":
    unittest.main()
