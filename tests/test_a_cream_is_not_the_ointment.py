"""One brand, several boxes for the skin: the cream, the ointment, the gel and the lotion are four medicines (25/12/2026). A supplier's line of the ointment
was linked by itself, score 1.00 and no question, to the card of the cream when the ointment had none; and with both cards there it was asked about, for
the two were one to the matching. Invented names."""
import unittest

from app.catalog import matching, service as cat
from tests.test_api import APICase


class Skin(APICase):
    def card(self, name):
        return cat.create_item(self.db, self.ctx, {("name_en" if name.isascii() else "name_ar"): name, "public_price": 1000})

    def match(self, raw):
        return matching.match_line(self.db, self.ctx.org_id, raw_name=raw)


class TestEachIsItsOwn(Skin):
    def test_a_line_is_never_linked_by_itself_to_another_of_the_brand(self):
        cream = self.card("Zanfuc 2% cream 15 gm")
        m = self.match("ZANFUC 2% CREAM 15GM")
        self.assertEqual((m.item_id, m.status), (cream, "auto"))
        for raw in ("ZANFUC 2% OINT 15 GM", "ZANFUC 2% GEL 15 GM", "ZANFUC 2% LOTION 15 GM", "ZANFUC 2% SHAMPOO 15 GM", "ZANFUC OINTMENT 2% 15GM"):
            m = self.match(raw)
            self.assertEqual((m.item_id, m.status, m.candidates[0].reasons), (cream, "suggested", ["form_differs"]), raw)      # offered, and a person says
        self.assertEqual(self.match("ZANFUC 2%").candidates[0].reasons, ["form_missing", "content_missing"])                         # a line that names no form, as before

    def test_with_all_of_them_there_each_line_finds_its_own(self):
        made = {self.card(f"زانفوس {form} 30 جم"): form for form in ("كريم", "مرهم", "جل", "لوشن")}      # and none is refused as a double of the one before it
        self.assertEqual(len(made), 4)
        for item, form in made.items():
            for raw in (f"زانفوس {form} 30جم", f"زانفوس 30 جم {form}"):
                m = self.match(raw)
                self.assertEqual((m.item_id, m.status), (item, "auto"), raw)

    def test_the_words_that_many_write_for_one_box_are_still_one(self):
        """A capsule written «tab» and a suspension written «syrup» are the same box in many a file: these stay one shape, as before."""
        cap, susp = self.card("Zanomep 20 mg 14 cap"), self.card("Zanflag 125 mg/5ml susp 100 ml")
        self.assertEqual([(m.item_id, m.status) for m in map(self.match, ("ZANOMEP 20MG 14 TAB", "ZANFLAG 125MG/5ML SYRUP 100ML"))], [(cap, "auto"), (susp, "auto")])

    def test_the_quick_count_says_what_the_whole_one_says(self):
        """`_factor` leaves out items by the same rules as `score_item`, or a close one is cut unseen."""
        for name in ("Zanfuc 2% cream 15 gm", "Zanfuc 2% ointment 15 gm", "Zanfuc gel 15 gm", "Zanfuc shampoo 100 ml", "Zanfuc 20 tab", "Zanfuc 15 gm"):
            self.card(name)
        items = matching._index(self.db, self.ctx.org_id).items.values()
        for raw in ("ZANFUC 2% OINT 15 GM", "ZANFUC CREAM 15 GM", "ZANFUC LOTION", "ZANFUC 15 GM", "ZANFUC 20 CAP"):
            q = matching.parse_name(raw)
            for it in items:
                sim = max(matching.name_similarity(q, p) for p in it.parsed)
                self.assertAlmostEqual(matching.score_item(q, it).score, sim * matching._factor(matching._asked(q), it), places=3, msg=(raw, it.label))


if __name__ == "__main__":
    unittest.main()
