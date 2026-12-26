"""A barcode or a supplier's code that says one card, and a name on the paper that says another (25/12/2026). A barcode typed wrong in a supplier's file linked
«10 mg» to the card of 5 mg with no question, on every invoice of his, and again after a person had corrected it by hand. Invented names."""
import unittest

from app.catalog import matching, service as cat
from app.catalog.normalize import normalize_text
from app.catalog.search import READING_KEY, backfill_search_keys
from app.db import new_id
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

    def test_a_strength_that_is_no_number_breaks_nothing(self):
        """The strength's box of a card is typed by hand: one card with «1.2.3 mg» in it may not stop the search of the whole pharmacy."""
        for n, strength in enumerate(("1.2.3 mg", "5..10mg", "mg", "/5mg", "5/mg", "٥ مجم", "10%w/v", "0.5.mg", "5 mg/5 ml", ".mg", "1/2 tab", "5//10mg")):
            item = cat.create_item(self.db, self.ctx, {"name_en": f"Zanwild{'abcdefghijkl'[n]} 20 tab", "strength": strength, "public_price": 100}, force=True)
            self.assertEqual(self.match(f"ZANWILD{'ABCDEFGHIJKL'[n]} 20TAB").candidates[0].item_id, item, strength)
        self.assertEqual([matching._amount(s) for s in ("1.2.3mg", "5/mg", "0.5mg", "2.5/1000mg", "250mg/5ml", None)], ["1.2.3mg", "5/mg", "500mcg", "2500/1000000mcg", "250000mcg/5ml", None])


class TestAPointThatMayBeAHalf(Lines):
    def test_a_code_does_not_decide_it_either(self):
        """«Zanopril.5mg» may be five or a half. By its name alone it was asked about, and with the barcode of five it was five with no question."""
        five = self.card("Zanopril 5 mg 20 tab", BARCODE)
        cat.set_supplier_code(self.db, self.ctx, self.sup, "77", five)
        for more in ({"raw_barcode": BARCODE}, {"raw_code": "77"}):
            self.assertEqual([(m.item_id, m.status) for m in (self.match("Zanopril.5mg", **more), self.match("Zanopril.5 mg 20 tab", **more))], [(five, "suggested")] * 2, more)
            self.assertEqual([self.match(raw, **more).status for raw in ("Zanopril 5mg", "Zanopril 5 mg 20 tab.", "Zanopril tab.5 mg")], ["auto"] * 3, more)                             # the point of a word cut short is no doubt
        cat.add_alias(self.db, self.ctx, five, "Zanopril.5mg", supplier_id=self.sup)
        self.assertEqual((self.match("Zanopril.5mg", raw_barcode=BARCODE).item_id, self.match("Zanopril.5mg", raw_barcode=BARCODE).status), (five, "auto"))
        same = self.card("Zanotril.5mg", "6221025012369")                                                          # a card written the same way is its own
        self.assertEqual((self.match("Zanotril.5mg", raw_barcode="6221025012369").item_id, self.match("Zanotril.5mg", raw_barcode="6221025012369").status), (same, "auto"))


class TestWhatWasLinkedBefore(Lines):
    """A list, or an open invoice, that was matched by the release before: a line that the program itself linked against today's rules is asked about once more, and nothing else moves."""

    def kept(self, status, *lines):
        with self.db.transaction():
            lst = new_id()
            self.db.execute("INSERT INTO supplier_lists (id, org_id, supplier_id, list_date, file_sha256, status) VALUES (?,?,?,'2026-12-20',?,?)", (lst, self.ctx.org_id, self.sup, lst, status))
            for n, (raw, state, method, item) in enumerate(lines):
                self.db.execute("INSERT INTO supplier_list_lines (id, org_id, list_id, line_no, raw_name, name_norm, match_status, match_method, match_score, item_id) VALUES (?,?,?,?,?,?,?,?,1.0,?)",
                                (new_id(), self.ctx.org_id, lst, n, raw, normalize_text(raw), state, method, item))
        return lst

    def states(self, lst):
        return [(r["match_status"], r["item_id"]) for r in self.db.all("SELECT match_status, item_id FROM supplier_list_lines WHERE list_id=? ORDER BY line_no", (lst,))]

    def start(self, before=None):
        with self.db.transaction():                                                                                 # release 43 wrote no such number; the program between it and this one wrote 4
            self.db.execute("DELETE FROM org_settings WHERE key=?", (READING_KEY,))
            if before:
                self.db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?,?,?)", (self.ctx.org_id, READING_KEY, before))
        matching.forget(self.ctx.org_id)
        backfill_search_keys(self.db)

    def test_what_today_s_rules_deny_is_asked_again(self):
        cream, five, drops = self.card("Zanfuc 2% cream 15 gm"), self.card("Zanpin 5 mg 20 tab", BARCODE), self.card("Zanivetel 1000 mg drops 60 ml")
        wrong = [("ZANFUC 2% OINT 15 GM", "auto", "fuzzy", cream), ("TUVEVE 1000MG DROPS 60ML", "auto", "barcode", drops), ("ZANPIN 10 MG 20 TAB", "auto", "supplier_code", five), ("ZANPIN.5MG", "auto", "barcode", five)]
        right = [("ZANFUC 2% CREAM 15GM", "auto", "fuzzy", cream), ("ZANPIN 5000 MCG 20TAB", "auto", "barcode", five), ("KORLIX 20S", "auto", "alias", five), ("ZANPIN 10 MG 30 TAB", "confirmed", "manual", five), ("ZANFUC 2% OINT 30 GM", "none", None, None),
                 ("ZANPIN 5 MG 20 TAB", "suggested", "fuzzy", five)]
        cat.add_alias(self.db, self.ctx, five, "KORLIX 20S", supplier_id=self.sup)
        lst, old = self.kept("current", *wrong, *right), self.kept("replaced", *wrong)
        stay = [(state, item) for _raw, state, _method, item in right]
        self.start()
        self.assertEqual(self.states(lst), [("new", None)] * 4 + stay)
        self.assertEqual(self.states(old), [(state, item) for _raw, state, _method, item in wrong])                 # a list he replaced is nobody's any more
        supplier_lists.set_enabled(self.db, self.ctx, True)
        supplier_lists.match_next(self.db, self.ctx, lst)
        self.assertEqual({state for state, _item in self.states(lst)[:4]} & {"auto", "new"}, set())                 # a person says
        after = self.states(lst)
        backfill_search_keys(self.db)
        self.assertEqual(self.states(lst), after)                                                                   # once

    def test_another_card_that_is_the_very_name_is_asked_about_too(self):
        """A wrong barcode whose card says nothing against the paper, while the paper's own card stands beside it: the capsule of the tablet, «gold» of the plain one."""
        code = "6221025054321"
        tab, cap = self.card("Zanpin 5 mg 20 tab", BARCODE), self.card("Zanpin 5 mg 20 cap")
        plain, gold = self.card("Zanvit 30 tab", code), self.card("Zanvit gold 30 tab")
        right = [("ZANPIN 5MG 20TAB", "auto", "barcode", tab), ("ZANVIT 30TAB", "auto", "barcode", plain), ("ZANVIT GOLD 30TAB", "auto", "supplier_code", gold), ("زانفيت 30 قرص", "auto", "barcode", plain)]
        for before in (None, "4"):
            lst = self.kept("current", ("ZANPIN 5MG 20CAP", "auto", "barcode", tab), ("ZANVIT GOLD 30TAB", "auto", "barcode", plain), *right)
            self.assertEqual([self.match(raw, raw_barcode=c).status for raw, c in (("ZANPIN 5MG 20CAP", BARCODE), ("ZANVIT GOLD 30TAB", code))], ["suggested"] * 2)      # as a line read today
            self.start(before)
            self.assertEqual(self.states(lst), [("new", None)] * 2 + [(state, item) for _raw, state, _method, item in right], before)
            with self.db.transaction():
                self.db.execute("UPDATE supplier_lists SET status='replaced'")
        self.assertTrue(cap)

    def test_a_link_by_the_name_stands_while_no_other_card_is_as_near(self):
        """«0.5 mg» and «500 mcg» are one strength since, and here are two cards of it. A line read today is asked about, and so is one that an earlier release
        had linked by itself; and so where the brand is one letter otherwise on this card, and to the letter on another that leaves its count out."""
        cards = {n: self.card(n) for n in ("Zanpin 0.5 mg 20 tab", "Zanpin 500 mcg 20 tab", "Zanrox 0.5 mg 20 tab", "Zanlorentinopramol 10 mg 20 tab", "Zanlorentinopramo 10 mg tab", "Zanbrosil 10 mg 20 tab", "Zanbrosil 10 mg tab")}
        lines = [("ZANPIN 0.5MG 20TAB", "Zanpin 0.5 mg 20 tab", "suggested"), ("ZANROX 500MCG 20TAB", "Zanrox 0.5 mg 20 tab", "auto"),
                 ("ZANLORENTINOPRAMO 10MG 20TAB", "Zanlorentinopramol 10 mg 20 tab", "suggested"), ("ZANBROSIL 10MG 20TAB", "Zanbrosil 10 mg 20 tab", "auto")]
        self.assertEqual([(m.item_id, m.status) for m in (self.match(raw) for raw, _card, _status in lines)], [(cards[card], status) for _raw, card, status in lines])
        lst = self.kept("current", *((raw, "auto", "fuzzy", cards[card]) for raw, card, _status in lines))
        self.start()
        self.assertEqual(self.states(lst), [("auto", cards[card]) if status == "auto" else ("new", None) for _raw, card, status in lines])

    def test_of_two_that_are_as_near_the_one_in_his_unit_is_first_and_then_one_order_at_every_start(self):
        """It was another one at each start of the program: the order of a set."""
        half, micro = self.card("Zanpin 0.5 mg 20 tab"), self.card("Zanpin 500 mcg 20 tab")
        for raw, first in (("ZANPIN 0.5MG 20TAB", half), ("ZANPIN 500 MCG 20TAB", micro), ("ZANPIN 20TAB", min(half, micro))):
            m = self.match(raw)
            self.assertEqual((m.status, [c.item_id for c in m.candidates[:2]]), ("suggested", [first, micro if first == half else half]), raw)

    def test_an_invoice_that_is_not_approved_yet_waits_for_his_word(self):
        """The boxes would have gone on the card of the wrong barcode with one press on «اعتمد», though the program knows better since the update."""
        five, ten = self.card("Zanpin 5 mg 20 tab", BARCODE), self.card("Zanpin 10 mg 20 tab")
        service, names = Purchasing(self.db), ("ZANPIN 10MG 20TAB", "ZANPIN 5MG 20TAB", "ZANPIN.5MG 20TAB", "KORLIX 7 GM", "ZANPIN 10MG 20TAB X")
        made = [service.import_file(self.ctx, excel_invoice([(raw, 2 + k, 0, 90, 20, 72, 72 * (2 + k), "B1", "12/2030", BARCODE if "ZAN" in raw else "") for k, raw in enumerate(names)], invoice_no=f"Q-{n}"),
                                    "z.xlsx", supplier_id=self.sup) for n in range(2)]
        with self.db.transaction():                                                                                 # as the release before left them; the last line was said by a person
            self.db.execute("UPDATE purchase_invoice_lines SET item_id=?, match_method=CASE WHEN raw_name LIKE 'K%' THEN 'fuzzy' ELSE 'barcode' END, match_score=1.0,"
                            " match_status=CASE WHEN raw_name LIKE '% X' THEN 'confirmed' ELSE 'auto' END", (five,))
            self.db.execute("UPDATE purchase_invoices SET status='cancelled' WHERE id=?", (made[1],))
        self.start()
        kept = lambda inv: [(r["match_status"], r["item_id"]) for r in self.db.all("SELECT match_status, item_id FROM purchase_invoice_lines WHERE invoice_id=? ORDER BY line_no", (inv,))]      # noqa: E731
        # the card that the paper names, and a person says; the right one stays; five or a half; nothing better is known of it, and it keeps its card; what a person said
        self.assertEqual(kept(made[0]), [("suggested", ten), ("auto", five), ("suggested", five), ("suggested", five), ("confirmed", five)])
        self.assertEqual(kept(made[1]), [("auto", five)] * 4 + [("confirmed", five)])                               # nobody approves that one
        seen = service.get(self.ctx, made[0])
        self.assertEqual([c["item_id"] for c in seen["lines"][0]["candidates"][:2]], [ten, five])
        self.assertEqual([i["line_id"] for i in seen["issues"] if i["code"] == "match_unconfirmed"], [seen["lines"][k]["id"] for k in (0, 2, 3)])
        service.update_line(self.ctx, made[0], seen["lines"][0]["id"], {"item_id": ten}, seen["invoice"]["version"])
        backfill_search_keys(self.db)
        self.assertEqual(kept(made[0])[0], ("confirmed", ten))

    def test_a_writing_that_a_person_has_said_since_is_another(self):
        five, ten = self.card("Zanpin 5 mg 20 tab", BARCODE), self.card("Zanpin 10 mg 20 tab")
        lst = self.kept("current", ("ZANPIN 20 TAB X", "auto", "barcode", five), ("ZANPIN 20 TAB", "auto", "barcode", five))
        cat.add_alias(self.db, self.ctx, ten, "ZANPIN 20 TAB", supplier_id=self.sup), cat.add_alias(self.db, self.ctx, five, "ZANPIN 20 TAB X", supplier_id=self.sup)
        self.start()
        self.assertEqual(self.states(lst), [("auto", five), ("new", None)])

    def test_a_card_that_was_stopped_since(self):
        five = self.card("Zanpin 5 mg 20 tab")
        lst = self.kept("current", ("ZANPIN 5 MG 20 TAB", "auto", "fuzzy", five))
        with self.db.transaction():
            self.db.execute("UPDATE items SET status='inactive' WHERE id=?", (five,))
        self.start()
        self.assertEqual(self.states(lst), [("new", None)])


class TestInASupplierList(Lines):
    def test_a_list_asks_the_same(self):
        five = self.card("Zanpin 5 mg 20 tab", BARCODE)
        self.assertEqual([self.match(raw, raw_barcode=BARCODE).status for raw in ("ZANPIN 5MG 20TAB", "ZANPIN 10MG 20TAB")], ["auto", "suggested"])
        self.assertIs(supplier_lists.matching.match_line, matching.match_line)                                     # one rule for the lists and the invoices
        self.assertTrue(five)


if __name__ == "__main__":
    unittest.main()
