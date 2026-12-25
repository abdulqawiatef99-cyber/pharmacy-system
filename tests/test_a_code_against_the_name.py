"""A barcode or a supplier's code that says one card, and a name on the paper that says another (25/12/2026). A barcode typed wrong in a supplier's file linked
«10 mg» to the card of 5 mg with no question, on every invoice of his, and again after a person had corrected it by hand. Invented names."""
import unittest

from app.catalog import matching, service as cat
from app.procurement import supplier_lists
from app.purchasing.service import Purchasing
from tests.fixtures.make_invoices import excel_invoice
from tests.test_api import APICase

BARCODE = "6221025012345"


class Lines(APICase):
    def setUp(self):
        super().setUp()
        self.sup = cat.create_supplier(self.db, self.ctx, name="Synthetic Supplier")

    def card(self, name, *barcodes):
        return cat.create_item(self.db, self.ctx, {("name_en" if name.isascii() else "name_ar"): name, "public_price": 9000}, force=True, barcodes=list(barcodes))

    def match(self, raw, **more):
        return matching.match_line(self.db, self.ctx.org_id, raw_name=raw, supplier_id=self.sup, **more)


class TestInAPurchase(Lines):
    def invoice(self, n, raw="ZANPIN 10MG 20TAB"):
        self.service = Purchasing(self.db)
        inv = self.service.import_file(self.ctx, excel_invoice([(raw, 2 + n, 0, 90, 20, 72, 72 * (2 + n), "B1", "12/2030", BARCODE)], invoice_no=f"Z-{n}"), "z.xlsx", supplier_id=self.sup)
        return inv, self.service.get(self.ctx, inv)["lines"][0]

    def test_a_wrong_barcode_is_asked_about_once_and_never_wins_again(self):
        five, ten = self.card("Zanpin 5 mg 20 tab", BARCODE), self.card("Zanpin 10 mg 20 tab")
        inv, line = self.invoice(1)
        self.assertEqual((line["item_id"], line["match_status"]), (ten, "suggested"))                              # the name on the paper first, and a person says
        self.assertEqual([(c["item_id"], c["score"]) for c in line["candidates"][:2]], [(ten, 1.0), (five, 0.35)])
        self.service.update_line(self.ctx, inv, line["id"], {"item_id": ten}, self.service.get(self.ctx, inv)["invoice"]["version"])
        self.service.approve(self.ctx, inv, self.service.get(self.ctx, inv)["invoice"]["version"])
        line = self.invoice(2)[1]
        self.assertEqual((line["item_id"], line["match_status"], line["match_method"]), (ten, "auto", "alias"))      # it said five, by itself, every time

    def test_the_code_s_card_shows_how_far_it_is(self):
        """No card is the paper's own name: the barcode's stands in the list with its strength counted, so that one press does not take it."""
        five = self.card("Zanpin 5 mg 20 tab", BARCODE)
        for n in range(5):
            self.card(f"Zanpin{'abcde'[n]} 10 mg 20 tab")
        line = self.invoice(1)[1]
        self.assertEqual((line["item_id"], line["match_status"]), (five, "suggested"))
        self.assertEqual([(c["score"], c["reasons"]) for c in line["candidates"] if c["item_id"] == five], [(0.35, ["barcode"])])


class TestWhatDeniesACard(Lines):
    def test_each_thing_the_paper_says_of_the_box(self):
        for n, (card, raw) in enumerate((("Zanpin 5 mg 20 tab", "ZANPIN 10 MG 20 TAB"), ("Zanfuc 2% cream 15 gm", "ZANFUC 2% OINT 15 GM"), ("Zanflag syrup 100 ml", "ZANFLAG DROPS"),
                                         ("Zanflor syrup 100 ml", "ZANFLOR SYRUP 60 ML"), ("Zanrex 20 mg 20 tab", "ZANREX 20 MG 30 TAB"), ("Zancet 20 tab", "ZANCET EXTRA 20 TAB"), ("Zanvit B12 30 tab", "ZANVIT B6 30 TAB"),
                                         ("Zanmet 500 mg 20 tab", "KORLIX 500 MG 20 TAB"))):
            code = f"62210250123{n:02}"
            item = self.card(card, code)
            cat.set_supplier_code(self.db, self.ctx, self.sup, f"C{n}", item)
            for more, method in (({"raw_barcode": code}, "barcode"), ({"raw_code": f"C{n}"}, "supplier_code")):
                m = self.match(raw, **more)
                self.assertEqual((m.item_id, m.status, m.warnings), (item, "suggested", [f"{method}_name_conflict"]), raw)
                self.assertLess(m.score, 0.95, raw)
                cat.add_alias(self.db, self.ctx, item, raw, supplier_id=self.sup)                                   # a person says that it is this card after all
                self.assertEqual((self.match(raw, **more).status, self.match(raw, **more).method), ("auto", method), raw)
                with self.db.transaction():
                    self.db.execute("DELETE FROM item_aliases")

    def test_what_is_only_left_out_or_written_otherwise_denies_nothing(self):
        item = self.card("زانبريل بلس 20 مجم 30 قرص", BARCODE)
        cat.set_supplier_code(self.db, self.ctx, self.sup, "77", item)
        for raw in ("زانبريل بلس20مجم 30قرص", "زانبريل بلس", "30 قرص زانبريل بلس 20 مجم", "زانبرل بلس 20 مجم 30 قرص", "زانبريل بلس 20 مجم 30 قرص 640ج", "زانبريل بلس 20 مجم 30 كبسولة", "ZANBRIL PLUS 20 MG 30 TAB"):
            self.assertEqual([(m.item_id, m.status) for m in (self.match(raw, raw_barcode=BARCODE), self.match(raw, raw_code="77"))], [(item, "auto")] * 2, raw)

    def test_a_code_used_again_for_another_item(self):
        old = self.card("Zanpin 5 mg 20 tab")
        cat.set_supplier_code(self.db, self.ctx, self.sup, "77", old), cat.add_alias(self.db, self.ctx, old, "ZNP-FIVE 20S", supplier_id=self.sup, source="learned")
        m = self.match("ZNP-FIVE 20 TAB", raw_code="77")
        self.assertEqual((m.item_id, m.status, m.method), (old, "auto", "supplier_code"))                          # his own odd name for it, a little otherwise
        self.assertEqual(self.match("ZANPLEX 5 MG 20 TAB", raw_code="77").status, "suggested")                      # near enough for a barcode, not for his code
        new = self.card("Zanplex 5 mg 20 tab")
        m = self.match("ZANPLEX 5MG 20TAB", raw_code="77")
        self.assertEqual((m.item_id, m.status, [c.item_id for c in m.candidates]), (new, "suggested", [new, old]))

    def test_the_name_of_another_card_denies_the_nearest_of_twins(self):
        men, women = self.card("Zanmega man 30 cap"), self.card("Zanmega woman 30 cap", BARCODE)
        m = self.match("ZANMEGA MAN 30CAP", raw_barcode=BARCODE)
        self.assertEqual((m.item_id, m.status, m.candidates[1].item_id), (men, "suggested", women))


class TestInASupplierList(Lines):
    def test_a_list_asks_the_same(self):
        five = self.card("Zanpin 5 mg 20 tab", BARCODE)
        self.assertEqual([self.match(raw, raw_barcode=BARCODE).status for raw in ("ZANPIN 5MG 20TAB", "ZANPIN 10MG 20TAB")], ["auto", "suggested"])
        self.assertIs(supplier_lists.matching.match_line, matching.match_line)                                     # one rule for the lists and the invoices
        self.assertTrue(five)


if __name__ == "__main__":
    unittest.main()
