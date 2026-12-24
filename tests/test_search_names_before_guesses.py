"""What was typed names the item before anything guesses (24/12/2026). «vexal 5,5» is in the shop in 500 only and was answered with
«لومكس 5»: the other keyboard's reading of it kept a 5, and the 5 was enough. «كونكورد» was answered with a cream, by the k and the v that
its keys leave on the English layout. A guess needs its letters to be found, never its digits alone, and the item he named in another
strength comes before every guess. Synthetic names only."""
from app.catalog import card, matching, service as cat
from app.catalog.search import layout_variants, search
from tests.helpers import DBTestCase

GUESS = {"kind": "fuzzy"}


class TestNamesBeforeGuesses(DBTestCase):
    def setUp(self):
        super().setUp()
        matching.forget(self.ctx.org_id)
        self.addCleanup(matching.forget, self.ctx.org_id)
        mk = lambda en=None, ar=None, **d: cat.create_item(     # noqa: E731
            self.db, self.ctx, {"public_price": 1000, "name_en": en, "name_ar": ar, **d}, force=True)
        self.vexal = mk("Vexal 500 tab", "فيكسال 500")
        self.lumex = mk("Lumex 5 tab", "لومكس 5")
        self.kavar = mk("Kavar cream 20 g", "كافار كريم")
        self.five, self.ten = mk("Concorix 5mg 30 tab", "كونكوريكس 5"), mk("Concorix 10mg 30 tab", "كونكوريكس 10")
        self.conventra = mk("Conventra 7.5")
        self.vial = mk("Cefolex 1gm vial im/iv")
        self.solo = mk("Panadol 500mg 24 tab")

    def find(self, q, **kw):
        r = search(self.db, self.ctx, q, **kw)
        return [i["id"] for i in r["items"]], r["hint"]

    def test_the_other_keyboard_never_answers_by_a_digit_alone(self):
        for q in ("vexal 5,5", "vexal 5.5", "VEXAL 5,5"):
            self.assertEqual(self.find(q), ([self.vexal], GUESS), q)             # the item he named, in the strength there is
        for q in ("nothing 5,5", "zzorb 5", "نننن 5"):
            self.assertNotIn(self.lumex, self.find(q)[0], q)
        self.assertEqual(self.find("nothing 5,5"), ([], None))

    def test_a_number_typed_does_not_bring_another_name_that_has_it(self):
        # «concor 7.5» was answered with Conventra 7.5 alone, and Concorix 5 and 10 were nowhere
        for q in ("concor 7.5", "Concorix 7.5mg", "كونكور 7,5", "كونكوريكس ٧٫٥"):
            ids, hint = self.find(q)
            self.assertEqual((set(ids), hint), ({self.five, self.ten}, GUESS), q)
        self.assertEqual(self.find("concorix 5")[1], None)                         # there: no guess at all
        self.assertEqual(self.find("concorix 5")[0], [self.five])

    def test_the_same_on_the_wrong_keyboard(self):
        ids, hint = self.find("ؤخىؤخق 7ز5")                                       # "concor 7.5"
        self.assertEqual((set(ids), hint), ({self.five, self.ten}, {"kind": "layout", "query": "concor 7.5", "guess": True}))
        self.assertEqual(self.find("td;shg 7.5"),                                  # «فيكسال 7.5»
                         ([self.vexal], {"kind": "layout", "query": "فيكسال 7.5", "guess": True}))
        self.assertEqual(self.find("tdaslg 7.5"), ([], None))                       # «فيشسمل 7.5»: no such name

    def test_what_is_left_of_an_arabic_word_on_the_english_keys_names_nothing(self):
        # «كونكورد» is ";,k;,v]": a k and a v. One letter too many, and the near names of what he typed are the answer
        ids, hint = self.find("كونكورد")
        self.assertEqual((set(ids), hint), ({self.five, self.ten}, GUESS))
        self.assertNotIn(self.kavar, ids)
        self.assertEqual(self.find("ظهر"), ([], None))                            # "/iv" is in «im/iv»

    def test_a_sign_between_two_digits_is_a_sign_on_both_keyboards(self):
        self.assertEqual(layout_variants("tdhg 7.5"), ["فيال 7.5"])
        self.assertEqual(layout_variants("tdhg 5/160"), ["فيال 5/160"])
        self.assertEqual(layout_variants("ؤخ 2ز5"), ["co 2.5"])
        self.assertEqual(layout_variants("f,g 5."), ["بول 5ز"])                    # not between two digits: the letter of its key

    def test_a_form_or_two_letters_name_nothing(self):
        # «cream 17» would list every cream, and «c 17» every name with a c
        self.assertEqual(self.find("cream 17"), ([], None))
        self.assertEqual(self.find("vx 17"), ([], None))

    def test_the_section_still_holds(self):
        section = card.save_category(self.db, self.ctx, {"name": "قسم تجربة"})["id"]
        card.set_category(self.db, self.ctx, [self.five], section)
        self.assertEqual(self.find("concor 7.5", category=section), ([self.five], GUESS))
        self.assertEqual(self.find("concor 7.5", category="none"), ([self.ten], GUESS))


if __name__ == "__main__":
    import unittest
    unittest.main()
