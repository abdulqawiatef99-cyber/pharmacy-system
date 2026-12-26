"""A brand typed in full, when a longer brand begins with the same letters (25/12/2026): «زوكا كريم» was answered with «زوكاهيل كريم» first, only because that card's name is
shorter, and at the sale Enter takes the first item he named; and when «زوكا» was finished the other stood alone, with no word that his own is finished. Words of five letters and
more were told apart already (`WHOLE_WORD`); a short brand was not. Invented names."""
import unittest
from datetime import timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.catalog.search import search
from app.core.clock import local_today
from app.inventory import service as inv
from app.sales.named import Typed
from tests.test_api import H, APICase

SHELF = ("Zoka hydrating 2% cream 100 gm tube", "Zokahel cream 15 gm", "زوكا مرطب للبشرة كريم 100 جم", "زوكاهيل كريم 15 جم", "Zok forte 500 mg 10 tab", "Zokam 10 tab", "Zokam night 10 tab")


class TestTheOrder(APICase):
    def setUp(self):
        super().setUp()
        self.boxes = {}
        self.shelve(*SHELF)
        self.http_login()

    def shelve(self, *names):
        for name in names:
            item = cat.create_item(self.db, self.ctx, {("name_en" if name.isascii() else "name_ar"): name, "public_price": 1000}, force=True)
            with self.db.transaction():
                lot = inv.get_or_create_batch(self.db, self.ctx, item, "B1", (local_today() + timedelta(days=400)).isoformat())
                inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=5, batch_id=lot, movement_type="purchase", unit_cost=Decimal("5"))
            self.boxes[name] = item, lot

    def first(self, q):
        rows = self.c.get("/api/items", params={"q": q, "limit": 8, "meta": 1, "stock": "first"}, headers=H).json()["items"]
        return rows[0]["name_en"] or rows[0]["name_ar"], rows[0]["guess"]

    def test_enter_takes_the_brand_he_typed_and_not_a_longer_one(self):
        for q, name in (("zoka cream", SHELF[0]), ("cream zoka", SHELF[0]), ("ZOKA", SHELF[0]), ("زوكا كريم", SHELF[2]), ("زوكا", SHELF[2]), ("zok", SHELF[4]), ("zok tab", SHELF[4]), ("zok 500", SHELF[4]),
                        ("zok 10", SHELF[5]), ("zokahel", SHELF[1]), ("زوكاهيل كريم", SHELF[3]), ("zokam", SHELF[5]), ("zokam 10", SHELF[5]), ("zokam night", SHELF[6])):
            self.assertEqual(self.first(q), (name, False), q)

    def finish(self, *names):
        for item, lot in map(self.boxes.get, names):
            with self.db.transaction():
                inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=-5, batch_id=lot, movement_type="sale", unit_cost=Decimal("5"))

    def test_when_his_own_is_finished_he_is_told_and_enter_takes_no_other(self):
        """`gone` is the item he named: the screen says «نفد» beside it and marks nothing for Enter, as it did for a name of five letters."""
        self.finish(SHELF[0], SHELF[2], SHELF[4])
        name = lambda r: r and (r["name_en"] or r["name_ar"])                                                                     # noqa: E731
        for stock in ("only", "first"):
            for q, gone, there in (("zoka cream", SHELF[0], SHELF[1]), ("cream zoka", SHELF[0], SHELF[1]), ("zoka", SHELF[0], SHELF[5]), ("زوكا كريم", SHELF[2], SHELF[3]), ("زوكا", SHELF[2], SHELF[3]), ("zok", SHELF[4], SHELF[5]),
                                   ("zokah", None, SHELF[1]), ("zo", None, SHELF[5]), ("zoka 15", None, SHELF[1]), ("زوكاهيل", None, SHELF[3]), ("zokam", None, SHELF[5])):
                got = self.c.get("/api/items", params={"q": q, "limit": 8, "meta": 1, "stock": stock}, headers=H).json()
                self.assertEqual((name(got["gone"]), name(got["items"][0]), got["items"][0]["guess"]), (gone, there, False), (stock, q))

    def test_every_word_of_his_name_and_not_its_first_alone(self):
        """A name that begins with its shape or with another word, a second word, one letter, two letters beside a shape: his own first, and said when it is finished."""
        pairs = (("Cream vexa hydrating 100 gm", "Cream vexahel 15 gm", "vexa", "vexa cream", "cream vexa"), ("Co-zoka 5 mg 20 cap", "Co-zokahel 5 mg cap", "co-zoka", "co zoka", "zoka co", "co zoka cap", "cap co zoka 5"),
                 ("فيكسوميل بلس 30 كبسولة", "فيكسوميل بلسم 200 مل", "فيكسوميل بلس", "بلس فيكسوميل"), ("Vexomil K cap", "Vexomil kids", "vexomil k", "k vexomil"), ("Vexomil D 1000 iu cap", "Vexomil duo cap", "vexomil d", "cap vexomil d"),
                 ("فيكسوميل سي 20 كبسولة", "فيكسوميل سيرين كبسول", "فيكسوميل سي", "كبسول فيكسوميل سي"), ("دو فيكسا نقط 10 مل", "دوكساميل نقط", "دو نقط", "نقط دو"),
                 ("Vexor plus", "Vexor plusidol", "vexor plus", "رثءخق حمعس"))                                                    # and with the keyboard left on Arabic
        self.his_own_first_and_said_when_finished(pairs)

    def test_a_letter_that_its_card_writes_before_a_number(self):
        """The program keeps «M 2/500» as «m2/500» (b12 is not b6), and he types «vexaryl m»: his letter stood whole in no name, and the shorter name of the two went on
        the bill, Vexaryl max (26/12/2026). In each pair the other card has the shorter name."""
        self.his_own_first_and_said_when_finished((
            ("Vexaryl M 2/500 mg 30 tab", "Vexaryl max 500 mg tab", "vexaryl m", "m vexaryl", "vexaryl m tab", "tab vexaryl m", "رثءشقغم ة"),
            ("Razol K 80/12.5 mg cream", "Razol kids cream", "razol k", "cream razol k", "k razol cream"), ("Syrup kobarel D 5 mg 120 ml", "Syrup kobarel duo", "kobarel d", "syrup kobarel d"),
            ("Vexomil K-10 capsules 30 pieces", "Vexomil kids cap", "vexomil k", "vexomil k cap"), ("Vexorin B 12 ampoules 5 pieces", "Vexorin baby amp", "vexorin b", "vexorin b amp"),
            ("فيكسوران K 10 اقراص 30 قرص", "فيكسوران kids قرص", "فيكسوران k", "k فيكسوران")))

    def his_own_first_and_said_when_finished(self, pairs):
        self.shelve(*(name for own, longer, *_ in pairs for name in (longer, own)))
        for finished in (False, True):
            if finished:
                self.finish(*(own for own, *_ in pairs))
            for own, longer, *asked in pairs:
                for q in asked:
                    row = search(self.db, self.ctx, q)["items"][0]                                                              # as a purchase and the items' list ask
                    self.assertEqual(row["name_en"] or row["name_ar"], own, q)
                    got = self.c.get("/api/items", params={"q": q, "limit": 8, "meta": 1, "stock": "first"}, headers=H).json()
                    first = got["gone"] if finished else got["items"][0]
                    self.assertEqual((first and (first["name_en"] or first["name_ar"]), bool(got["gone"])), (own, finished), q)
                    self.assertIn(longer, [r["name_en"] or r["name_ar"] for r in got["items"] if not r["guess"]], q)

    def test_a_shape_a_unit_or_a_word_of_the_box_makes_no_other_item(self):
        """What is there under another spelling of them is what he asked for: nothing is said to be finished, and Enter takes it."""
        for own, there, *asked in (("فيكسوميل 40 مج 2 حقن", "فيكسوميل 40 مجم 5 حقنة", "فيكسوميل حقن", "فيكسوميل 40 مج", "حقن فيكسوميل 40"), ("Vexomil new 20 tab", "Vexomil newer 20 tablets", "vexomil tab", "vexomil new")):
            self.shelve(own, there)
            self.finish(own)
            for q in asked:
                got = self.c.get("/api/items", params={"q": q, "limit": 8, "meta": 1, "stock": "only"}, headers=H).json()
                self.assertEqual((got["gone"], got["items"][0]["name_en"] or got["items"][0]["name_ar"], got["items"][0]["guess"]), (None, there, False), q)

    def test_the_half_step_is_less_than_any_other(self):
        """It tells apart two that are named alike, and nothing else: his words as he typed them still come before it."""
        rank = lambda q, name, **more: Typed(q).rank({"id": "x" * 12, "name_en": name, **more})                                   # noqa: E731
        self.assertGreater(rank("zoka", "Zoka 5 mg"), rank("zoka", "Zokahel 5 mg"))
        self.assertGreater(rank("zok ext", "Zok extra 20 tab"), rank("zok ext", "Zok 20 tab extra"))                                # both begin with ZOK: the phrase
        self.assertGreater(rank("cor zoka", "Cor-zokamet 5 mg"), rank("cor zoka", "Zoka cor 5 mg"))                                 # as he typed them, though ZOKA stands whole there
        self.assertGreater(rank("corbac zok", "Zokam night corbac 5 mg"), rank("corbac zok", "Zok night corbacmol 5 mg"))               # and so does a long word that is whole
        self.assertGreater(rank("زوكا", "Zoka 5 mg", name_ar="زوكا 5 مجم"), rank("زوكا", "Zokahel 5 mg", name_ar="زوكاهيل 5 مجم"))
        self.assertEqual(rank("zoka", "Zokahel 5 mg"), rank("zoka", "Zokamet 5 mg"))
        self.assertEqual(rank("zo", "Zo 5 mg"), rank("zo", "Zokahel 5 mg"))                                                         # two letters are no whole name yet
        self.assertGreater(rank("corbac zok k", "Zokam night corbac kids"), rank("corbac zok k", "Zok k corbacmol"))                    # and more than two short ones
        self.assertEqual(rank("zokab nov", "Corbac", code="ZOKAB NOV"), rank("zokab nov", "Novam zokabel 5 mg"))                      # its code: as the least of the names
        whole, before_a_number, begins = (rank("zok b", name) for name in ("Zok B complex 30 cap", "Zok B 12 amp", "Zok baby"))                 # a letter before its number: between the two
        self.assertTrue(whole > before_a_number > begins)
        for q, *alike in (("zok k", "Zok K2 cap", "Zok kids"), ("g zok", "Zok 1 g 14 tab", "Zok gel"), ("c zok", "Zok F.C 20 tab", "Zok cold")):         # one word with its number; a gram; film coated
            self.assertEqual(*(rank(q, name) for name in alike), q)
        self.assertGreater(rank("zok k", "Zok kids"), rank("zok k", "Zokam K 10 tab"))                                                 # and less than any whole word
        self.assertGreater(rank("زوك k", "Zok 10 mg", name_ar="زوك K 10 مجم"), rank("زوك k", "Zok 5 mg", name_ar="زوك kids 5 مجم"))        # in either name
        self.assertGreater(rank("e3796", "Zoka", code="E3796"), 0)
        self.assertLess(rank("e3796", "Zoka", code="E3796"), rank("zoka", "Zokahel"))

    def test_a_card_with_both_names_and_a_number(self):
        for en, ar in (("Vexa moisturizing cream 100 gm tube", "فيكا مرطب للبشرة كريم 100 جم"), ("Vexahel cream 15 gm", "فيكاهيل كريم 15 جم"), ("Zorel 100 ml syrup", None), ("Zorel 10 mg 200 effervescent tab", None)):
            cat.create_item(self.db, self.ctx, {"name_en": en, "name_ar": ar, "public_price": 1000}, force=True)
        self.assertEqual([search(self.db, self.ctx, q)["items"][0]["name_en"] for q in ("فيكا كريم", "vexa cream", "zorel 10", "zorel 100", "zok tab", "zok")],              # as a purchase and the items' list ask
                         ["Vexa moisturizing cream 100 gm tube"] * 2 + ["Zorel 10 mg 200 effervescent tab", "Zorel 100 ml syrup", SHELF[4], SHELF[4]])

    def test_the_list_of_a_purchase_reads_a_letter_and_a_number_as_the_sale_does(self):
        order = lambda q: [i["name_en"] for i in search(self.db, self.ctx, q)["items"]]                                           # noqa: E731
        for name in ("Vexan baby", "Vexan B 12 ampoules", "Vexan B complex capsules", "Vexan 1 g 14 tablets with film", "Vexan gel 30 gm tube", "Zanil 100 mg tab", "Zanil 10 mg 200 effervescent tab"):
            cat.create_item(self.db, self.ctx, {"name_en": name, "public_price": 1000}, force=True)
        self.assertEqual(order("vexan b")[:3], ["Vexan B complex capsules", "Vexan B 12 ampoules", "Vexan baby"])                        # the longest first
        self.assertEqual(order("g vexan"), ["Vexan gel 30 gm tube", "Vexan 1 g 14 tablets with film"])                               # a gram is no letter of the name: the shorter
        cat.create_item(self.db, self.ctx, {"name_en": "Vexan forte 20 mg", "name_ar": "فيكسان K 20 مجم كبسول", "public_price": 1000}, force=True)      # the letter stands in its Arabic name alone
        for name in ("Vexanol K 500 mg", "Vexan K 10 effervescent tablets", "Vexan kids"):
            cat.create_item(self.db, self.ctx, {"name_en": name, "public_price": 1000}, force=True)
        self.assertEqual(order("k vexan"), ["Vexan forte 20 mg", "Vexan K 10 effervescent tablets", "Vexan kids", "Vexanol K 500 mg"])     # his brand and his letter, then one of the two: the shorter
        for q in ("zanil 10 tab", "tab zanil 10"):                                                                              # a number he typed is that number, with a shape beside it too
            self.assertEqual(order(q), ["Zanil 10 mg 200 effervescent tab", "Zanil 100 mg tab"], q)

    def test_what_he_has_not_finished_typing_is_as_it_was(self):
        """No word of it stands whole in any name: the shortest name first; and «%» stands for the letters he is not sure of."""
        order = lambda q: [SHELF.index(name) for i in search(self.db, self.ctx, q)["items"] if (name := i["name_en"] or i["name_ar"]) in SHELF]      # noqa: E731
        cat.create_item(self.db, self.ctx, {"name_en": "Zo complete 30 effervescent tab", "public_price": 1000}, force=True)      # two letters: still typing
        self.assertEqual(search(self.db, self.ctx, "zo")["items"][0]["name_en"], SHELF[5])
        self.assertEqual({q: order(q) for q in ("zokah", "zo", "zo cr", "z%m n", "زوك", "زو كر")}, {"zokah": [1], "zo": [5, 6, 1, 4, 0], "zo cr": [1, 0], "z%m n": [6, 0], "زوك": [3, 2], "زو كر": [3, 2]})


if __name__ == "__main__":
    unittest.main()
