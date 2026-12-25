"""A supplier who writes the price inside the name: «... 20 قرص 640ج» (25/12/2026). The price was read as the count of the box, so a box of 20 was one of 640:
of one supplier's 2,676 names no line was linked to its card, and 2,171 were answered with no item at all, though the card was there. Invented names."""
import unittest

from app.catalog import matching, service as cat
from app.catalog.normalize import parse_name
from app.catalog.search import READING_KEY, backfill_search_keys
from app.core.errors import Conflict
from tests.test_api import APICase


class TestHowItIsRead(unittest.TestCase):
    def test_the_price_is_the_price_and_the_count_is_the_count(self):
        for text, price, pack, content, core in (
                ("Zanpin 5 mg 20 tab 640ج", "640", 20, None, "zanpin"), ("زانبين 5مجم 20قرص-640ج", "640", 20, None, "زانبين"), ("زانبين 5 مجم 20 قرص 45.5 ج", "45.5", 20, None, "زانبين"),
                ("زانبين 5 مجم 20 قرص ٦٤٠ج", "640", 20, None, "زانبين"), ("زانبين 5 مجم 20 قرص 1,250 ج.م", "1250", 20, None, "زانبين"), ("زانبين 5 مجم 20 قرص 60 جنيه", "60", 20, None, "زانبين"),
                ("ZANPIN 5MG 20TAB 45.5 L.E", "45.5", 20, None, "zanpin"), ("ZANPIN 5MG 20 TAB 45LE", "45", 20, None, "zanpin"), ("ZANPIN 5MG 20 TAB 45 EGP", "45", 20, None, "zanpin"),
                ("زانبين 5 مجم 20 قرص -640ج لا يرتجع", "640", 20, None, "زانبين لا يرتجع"), ("زانفوس كريم 30 جم 85ج", "85", None, "30g", "زانفوس"), ("زانفوس كريم -85ج", "85", None, None, "زانفوس"), ("زانفوس كريم - ٨٥ ج", "85", None, None, "زانفوس"),
                # as before: grams or pounds, nobody can tell; a letter that ends or begins a word is no pound
                ("زانفوس كريم 30ج", None, 30, None, "زانفوس"), ("زان-فوس كريم 30ج", None, 30, None, "زان فوس"), ("زانكلاف 1ج 14 قرص", None, 14, None, "1 ج زانكلاف"), ("Zanle 20 tab", None, 20, None, "zanle"), ("Zan 20 lexa tab", None, 20, None, "lexa zan"),
                ("زانبين 5 مجم 20 قرص", None, 20, None, "زانبين"), ("زانبين 20 جديد", None, None, None, "20 زانبين")):
            p = parse_name(text)
            self.assertEqual((p.price, p.pack_count, p.content, p.core), (price, pack, content, core), text)


class Cards(APICase):
    def card(self, name, twin=None):
        return cat.create_item(self.db, self.ctx, {("name_en" if name.isascii() else "name_ar"): name, "public_price": 1000}, force=True, dedupe_suffix=twin)

    def match(self, raw):
        m = matching.match_line(self.db, self.ctx.org_id, raw_name=raw)
        return m.item_id, m.status


class TestALineFindsItsCard(Cards):
    def test_whatever_its_price(self):
        twenty, thirty, ten = self.card("زانبين 5 مجم 20 قرص"), self.card("زانبين 5 مجم 30 قرص"), self.card("زانبين 10 مجم 20 قرص")
        for price in ("640ج", "-655 ج", "60ج لا يرتجع"):
            self.assertEqual([self.match(f"زانبين {box} {price}") for box in ("5مجم 20قرص", "5 مجم 30 قرص", "10 مجم 20 قرص")], [(twenty, "auto"), (thirty, "auto"), (ten, "auto")]
                             if "لا" not in price else [(twenty, "suggested"), (thirty, "suggested"), (ten, "suggested")], price)
        self.assertNotEqual(self.match("زانبين 5 مجم 640 قرص 20ج")[1], "auto")                      # and a count is not taken for the price beside it

    def test_two_cards_that_carry_their_prices(self):
        """One item that the old program had twice for its two prices: the line's own price first, by itself; at a third one a person says."""
        old = self.card("زانبين 5 مجم 20 قرص 610ج")
        with self.assertRaises(Conflict):                                                          # a new card of it is a near one: a person is asked
            cat.create_item(self.db, self.ctx, {"name_ar": "زانبين 5 مجم 20 قرص 640ج", "public_price": 1000})
        new = self.card("زانبين 5 مجم 20 قرص 640ج")                                                 # and he may have it: «400ج» and «800ج» of a milk are grams
        self.assertEqual([self.match("زانبين 5مجم 20 قرص " + p) for p in ("610ج", "640ج")], [(old, "auto"), (new, "auto")])
        near = lambda name, but=None: {d["item_id"] for d in cat.find_duplicates(self.db, self.ctx, name, exclude_id=but)}      # noqa: E731
        self.assertEqual([near("زانبين 5 مجم 20 قرص 610ج"), near("زانبين 5 مجم 20 قرص 610ج", old), near("زانبين 5 مجم 20 قرص", old)], [{old, new}, {new}, {new}])
        self.assertEqual(self.match("زانبين 5مجم 20 قرص 660ج")[1], "suggested")
        self.assertEqual(self.match("زانبين 5مجم 20 قرص")[1], "suggested")

    def test_the_quick_count_says_what_the_whole_one_says(self):
        for n, name in enumerate(("Zanpin 5 mg 20 tab 610LE", "Zanpin 5 mg 20 tab 640LE", "Zanpin 5 mg 20 tab", "Zanpin cream 30 gm 60LE")):
            self.card(name, twin=str(n))
        items = matching._index(self.db, self.ctx.org_id).items.values()
        for raw in ("ZANPIN 5MG 20TAB 640LE", "ZANPIN 5MG 20TAB 660LE", "ZANPIN 5MG 20TAB", "ZANPIN CREAM 30GM 75LE"):
            q = parse_name(raw)
            for it in items:
                sim = max(matching.name_similarity(q, p) for p in it.parsed)
                self.assertAlmostEqual(matching.score_item(q, it).score, sim * matching._factor(matching._asked(q), it), places=3, msg=(raw, it.label))


class TestWhatWasKeptBefore(Cards):
    def test_the_key_of_such_a_card_is_read_again_once(self):
        priced, plain = self.card("زانبين 5 مجم 20 قرص 640ج"), self.card("زانبلين 5 مجم 20 قرص")
        key = lambda i: self.db.one("SELECT dedupe_key k FROM items WHERE id=?", (i,))["k"]      # noqa: E731
        right, kept = key(priced), key(plain)
        with self.db.transaction():
            self.db.execute("UPDATE items SET dedupe_key='20 ج زانبين|5mg|tab||640|1' WHERE id=?", (priced,))
            self.db.execute("UPDATE items SET dedupe_key='left' WHERE id=?", (plain,))
            self.db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?,?,'2') ON CONFLICT (org_id, key) DO UPDATE SET value='2'", (self.ctx.org_id, READING_KEY))
        backfill_search_keys(self.db)
        self.assertEqual((key(priced), key(plain)), (right, "left"))                                # only a name that reads otherwise is looked at
        self.assertNotEqual(right, kept)


if __name__ == "__main__":
    unittest.main()
