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


class TestTheLetters(Lines):
    """A box that is new to the pharmacy has no card of its own that could deny the one its barcode names: the letters have to."""

    def test_another_brand_is_asked_about(self):
        for n, (card, raw) in enumerate((("Zanivetel 1000 mg drops 60 ml", "TUVEVE 1000MG DROPS 60ML"), ("زانكسوزيم 20 كبسولة", "زانكويست 20 كبسولة"), ("زيت لوز زان 60 مل", "زيت جرجير زان 60 مل"),
                                         ("زان سيلوفين 30 قرص", "ZAN KORVADEX 30 TAB"), ("زانكور 5 مجم 30 قرص", "زانكور 5 مجم بلاس 30 قرص"), ("Zanlac 60 cap", "ZANLAC ADVANCE 60 CAP"))):
            code = f"62210250123{n:02}"
            item = self.card(card, code)
            cat.set_supplier_code(self.db, self.ctx, self.sup, f"C{n}", item)
            for more, method in (({"raw_barcode": code}, "barcode"), ({"raw_code": f"C{n}"}, "supplier_code")):
                m = self.match(raw, **more)
                self.assertEqual((m.item_id, m.status, m.warnings), (item, "suggested", [f"{method}_name_conflict"]), raw)

    def test_its_own_name_written_otherwise_is_linked(self):
        for n, (card, *lines) in enumerate((("زان فريش 10 مل قطرة", "زانفريش قطرة 10مل", "قطرة زان فريش 10 مللي"), ("زانبريل 20 مجم 30 قرص", "زانبيرل 20مجم 30قرص", "زانبريل 20 مجم 30 قرص الشركة العربية", "ZANBRIL 20 MG 30 TAB"),
                                            ("اي زانموكس 500 مجم 16 كبسولة", "E-ZANMOX 500MG 16CAP"), ("زانكور بلس 30 قرص", "زانكور بلاس 30 قرص", "ZANKOR PLUS 30TAB"), ("Zerozan 50 mg 28 cap", "ZEROZEN 50MG 28CAP"),
                                            ("زانسيبرو 500 مجم 10 قرص", "ZANCIPRO 500MG 10TAB"))):
            code = f"62210250124{n:02}"
            item = self.card(card, code)
            for raw in lines:
                m = self.match(raw, raw_barcode=code)
                self.assertEqual((m.item_id, m.status, m.method), (item, "auto", "barcode"), raw)

    def test_what_a_person_said_of_the_card_counts_as_its_name(self):
        """A supplier's odd name for the item, a little otherwise than last time: asked once, by a barcode as by his code."""
        item = self.card("Zanpin 5 mg 20 tab", BARCODE)
        self.assertEqual(self.match("KORLIX FIVE 20S", raw_barcode=BARCODE).status, "suggested")
        cat.add_alias(self.db, self.ctx, item, "KORLIX FIVE 20S", supplier_id=self.sup, source="learned")
        self.assertEqual((self.match("KORLIX FIVE 20 TAB", raw_barcode=BARCODE).item_id, self.match("KORLIX FIVE 20 TAB", raw_barcode=BARCODE).status), (item, "auto"))
        other = cat.create_supplier(self.db, self.ctx, name="Synthetic Supplier Two")
        self.assertEqual(matching.match_line(self.db, self.ctx.org_id, raw_name="KORLIX FIVE 20 TAB", raw_barcode=BARCODE, supplier_id=other).status, "suggested")     # his name, not another's


class TestATabletAndACapsule(Lines):
    def test_the_shape_on_the_paper_is_first_and_the_code_of_its_twin_is_asked_about(self):
        tab, cap = self.card("Zanpin 5 mg 20 tab", BARCODE), self.card("Zanpin 5 mg 20 cap", "6221025012352")
        for raw, own, twin, code in (("ZANPIN 5MG 20CAP", cap, tab, BARCODE), ("ZANPIN 5MG 20TAB", tab, cap, "6221025012352")):
            m = self.match(raw)
            self.assertEqual((m.item_id, m.status, m.warnings), (own, "suggested", ["ambiguous"]), raw)                  # by the name alone: the shape he wrote is first
            m = self.match(raw, raw_barcode="6221025012352" if code == BARCODE else BARCODE)
            self.assertEqual((m.item_id, m.status, m.method), (own, "auto", "barcode"), raw)                             # its own code and its own shape: nothing to ask
            m = self.match(raw, raw_barcode=code)
            self.assertEqual((m.item_id, m.status, [c.item_id for c in m.candidates]), (own, "suggested", [own, twin]), raw)
            cat.add_alias(self.db, self.ctx, own, raw, supplier_id=self.sup)
            self.assertEqual([(m.item_id, m.status) for m in (self.match(raw, raw_barcode=code), self.match(raw))], [(own, "auto")] * 2, raw)      # what a person said, and not the twin's code

    def test_with_no_twin_the_one_word_stands_for_the_other(self):
        tab = self.card("Zanpin 5 mg 20 tab", BARCODE)
        self.assertEqual([(m.item_id, m.status) for m in (self.match("ZANPIN 5MG 20CAP", raw_barcode=BARCODE), self.match("ZANPIN 5MG 20CAP"))], [(tab, "auto")] * 2)


class TestTheNumbers(Lines):
    def test_a_number_that_no_word_explains_is_compared(self):
        """«كريم 15 ج» was read as a count and «شراب 100 م» as milligrams, and the size on the card was never asked."""
        for n, (card, wrong, right) in enumerate((("زانفوس كريم 60 جم", ("زانفوس كريم 15 ج", "زانفوس كريم 15"), ("زانفوس كريم 60 ج", "زانفوس كريم 60", "زانفوس كريم")),
                                                  ("زانلزو شراب 60 مل", ("زانلزو شراب 100 م", "زانلزو شراب 100"), ("زانلزو شراب 60 م", "زانلزو شراب")), ("Zanpin 5 mg 20 tab", ("ZANPIN 10", "ZANPIN 48"), ("ZANPIN 5", "ZANPIN 5 20", "ZANPIN 20")),
                                                  ("زانكوتك 300 مجم 20 كبسولة", ("زانكوتك 600 20 كبسولة",), ("زانكوتك 300مجم 2شريط", "زانكوتك 2 شريط")), ("بانزان 5% كريم 20 جم", ("بانزان كريم 50",), ("بانزان 5 كريم",)),
                                                  ("زانسوفت كريم", (), ("زانسوفت كريم 15",)), ("Zanmox 1 gm 14 tab", ("ZANMOX 500 14 TAB",), ("ZANMOX 1000 14 TAB",)), ("Zanrel 5 mg tab", ("ZANREL 10",), ("ZANREL 20 TAB",)),
                                                  ("زانلاك بودرة 800 جم", ("زانلاك بودرة 400ج",), ("زانلاك بودرة 800ج", "زانلاك بودرة -395 ج", "زانلاك بودرة 800 جم 395ج")), ("زانميلك 1 لبن 400 جم", ("زانميلك 1 لبن 800ج",), ("زانميلك 1 لبن 400ج",)),
                                                  ("زانادول 500 مجم 24 قرص", (), ("زانادول 45ج",)), ("زانيول 500 مجم", ("زانيول 45",), ("زانيول 45ج",)))):
            code = f"62210250125{n:02}"
            item = self.card(card, code)
            for raws, status in ((wrong, "suggested"), (right, "auto")):
                for raw in raws:
                    self.assertEqual((self.match(raw, raw_barcode=code).item_id, self.match(raw, raw_barcode=code).status), (item, status), raw)

    def test_one_amount_in_two_units_is_one_strength(self):
        for n, (card, raw, other) in enumerate((("Zanpin 5 mg 20 tab", "ZANPIN 5000 MCG 20 TAB", "ZANPIN 500 MCG 20 TAB"), ("Zanmet 1000 mg 20 tab", "ZANMET 1 G 20 TAB", "ZANMET 2 G 20 TAB"), ("Zanrox 0.05 mg 30 tab", "ZANROX 50MCG 30TAB", "ZANROX 5 MCG 30 TAB"),
                                                ("Zanfort 0.5/1 mg 30 tab", "ZANFORT 500/1000 MCG 30 TAB", "ZANFORT 500/100 MCG 30 TAB"))):
            code = f"62210250126{n:02}"
            item = self.card(card, code)
            self.assertEqual([(m.item_id, m.status) for m in (self.match(raw), self.match(raw, raw_barcode=code))], [(item, "auto")] * 2, raw)
            self.assertEqual(self.match(other, raw_barcode=code).status, "suggested", other)


class TestInASupplierList(Lines):
    def test_a_list_asks_the_same(self):
        five = self.card("Zanpin 5 mg 20 tab", BARCODE)
        self.assertEqual([self.match(raw, raw_barcode=BARCODE).status for raw in ("ZANPIN 5MG 20TAB", "ZANPIN 10MG 20TAB")], ["auto", "suggested"])
        self.assertIs(supplier_lists.matching.match_line, matching.match_line)                                     # one rule for the lists and the invoices
        self.assertTrue(five)


if __name__ == "__main__":
    unittest.main()
