"""«40 م» for milligrams, «60 ملل» for millilitres, «30 ق» for tablets, «جيل» for a gel: the short words of a supplier (25/12/2026). None of the 220 names that carry
one, in a list of 2,751, was linked to a card that writes them whole, and 134 were answered with another item or with none. Invented names."""
import unittest

from app.catalog import matching, service as cat
from app.catalog.normalize import parse_name
from app.catalog.search import READING_KEY, backfill_search_keys
from tests.test_api import APICase


class TestHowTheyAreRead(unittest.TestCase):
    def test_each_word(self):
        for text, whole in (("زانبين 40 م 14 ق", "زانبين 40 مجم 14 قرص"), ("زانبين 20م 14ق", "زانبين 20 مجم 14 قرص"), ("زانبين 50÷1000 م 30 قرص", "زانبين 50÷1000 مجم 30 قرص"),
                            ("زانفلاج معلق 60 ملل", "زانفلاج معلق 60 مل"), ("زانفلاج 125 مجم/5 ملل شراب", "زانفلاج 125 مجم/5 مل شراب"), ("زانفلاج شراب 100ملى", "زانفلاج شراب 100 مل"),
                            ("زانفوس 3% جيل 30 جرام", "زانفوس 3% جل 30 جرام"), ("زانفا 1مكجم 30 كبسولة", "زانفا 1 ميكروجرام 30 كبسولة"), ("زانفا 50 ميكروجم 30 قرص", "زانفا 50 mcg 30 قرص"),
                            ("زانكورت 8 مجم 3 امبولة", "زانكورت 8 مجم 3 امبول")):
            p, w = parse_name(text), parse_name(whole)
            self.assertEqual((p.strength, p.form, p.pack_count, p.content, p.core), (w.strength, w.form, w.pack_count, w.content, w.core), text)
            self.assertTrue(p.strength or p.content, text)

    def test_a_letter_of_the_name_is_no_word_of_the_box(self):
        self.assertEqual([(p.form, p.pack_count, p.core) for p in map(parse_name, ("زان ق 20 كبسولة", "زان م 20 كبسولة", "زانجيل 20 قرص"))], [("cap", 20, "زان ق"), ("cap", 20, "زان م"), ("tab", 20, "زانجيل")])


class TestALineFindsItsCard(APICase):
    def card(self, name):
        return cat.create_item(self.db, self.ctx, {"name_ar": name, "public_price": 1000})

    def test_that_writes_them_whole_and_no_other(self):
        forty, twenty, sixty, gel = map(self.card, ("زانبين 40 مجم 14 قرص", "زانبين 20 مجم 14 قرص", "زانفلاج معلق 60 مل", "زانفوس 3% جل 30 جم"))
        for raw, item in (("زانبين 40 م 14 ق 120ج", forty), ("زانبين 20م 14ق", twenty), ("زانفلاج معلق 60ملل -45ج", sixty), ("زانفوس 3% جيل 30 جرام", gel)):
            m = matching.match_line(self.db, self.ctx.org_id, raw_name=raw)
            self.assertEqual((m.item_id, m.status), (item, "auto"), raw)
        for raw in ("زانبين 80 م 14 ق", "زانبين 40 م 28 ق", "زانفلاج معلق 100 ملل", "زانفوس 3% جيل 60 جرام"):
            self.assertNotEqual(matching.match_line(self.db, self.ctx.org_id, raw_name=raw).status, "auto", raw)

    def test_the_men_s_and_the_women_s_are_two(self):
        """One letter stands between them in a long name: 0.97 and more, so the one was linked to the other's card."""
        women = self.card("زانترافيتا برو ومان 20 قرص")
        self.assertEqual([(m.item_id, m.status) for m in (matching.match_line(self.db, self.ctx.org_id, raw_name=n) for n in ("زانترافيتا برو ومان 20 ق", "زانترافيتا برو مان 20 ق"))], [(women, "auto"), (women, "suggested")])
        men = self.card("زانترافيتا برو مان 20 قرص")                                                       # and it is no double of the other
        for raw, item in (("زانترافيتا برو مان 20ق", men), ("زانترافيتا برو ومان 20ق", women)):
            m = matching.match_line(self.db, self.ctx.org_id, raw_name=raw)
            self.assertEqual((m.item_id, m.status), (item, "auto"), raw)
        for ours, theirs in (("للرجال", "رجالى"), ("للسيدات", "حريمى"), ("للنساء", "women"), ("مان", "MEN")):
            self.assertEqual(parse_name(f"زانكير {ours} 15 كبسولة").modifiers, parse_name(f"زانكير {theirs} 15 كبسولة").modifiers, ours)

    def test_the_keys_kept_before_are_read_again(self):
        ids = {self.card(n): n for n in ("زانبين 40 م 14 ق", "زانفلاج معلق 60 ملل", "زانفوس 3% جيل 30 جرام", "زانفا 1مكجم 30 كبسولة", "زانكورت 8 مجم 3 امبولة", "زانسيب شراب 100ملى", "زانلوب جيل")}
        rows = lambda: {r["id"]: (r["strength_norm"], r["dedupe_key"]) for r in self.db.all("SELECT id, strength_norm, dedupe_key FROM items") if r["id"] in ids}      # noqa: E731
        right = rows()
        with self.db.transaction():
            for n, i in enumerate(ids):
                self.db.execute("UPDATE items SET strength_norm=NULL, dedupe_key=? WHERE id=?", (f"old{n}", i))
            self.db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?,?,'3') ON CONFLICT (org_id, key) DO UPDATE SET value='3'", (self.ctx.org_id, READING_KEY))
        backfill_search_keys(self.db)
        self.assertEqual(rows(), right)


if __name__ == "__main__":
    unittest.main()
