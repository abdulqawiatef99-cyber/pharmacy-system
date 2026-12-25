"""The ways a pharmacy and its suppliers write one name (25/12/2026). On 195 names of a real supplier whose card is known to be there, 30 were answered with no item: the
strengths of a combined tablet joined by a dash («40-12.5 مجم»), the strips written beside the count («24 قرص #2شريط»), «30قراص», «#وحدة» read as a unit of strength, and a
strength with its unit left out («كونكور 5 بلاس»). A second card is then made of an item that is there. Invented names and prices."""
import unittest

from app.catalog import alternatives, matching, service as cat
from app.catalog.normalize import dedupe_key, normalize_text, parse_name
from app.catalog.search import _READ_OTHERWISE, READING_KEY, backfill_search_keys, search
from app.procurement import supplier_lists as sl
from tests.test_api import APICase
from tests.test_supplier_lists import TODAY, xlsx


class Names(APICase):
    def card(self, name, **kw):
        return cat.create_item(self.db, self.ctx, {("name_en" if name.isascii() else "name_ar"): name, "public_price": 9000}, force=True, **kw)

    def match(self, raw, **more):
        return matching.match_line(self.db, self.ctx.org_id, raw_name=raw, **more)

    def own(self, item, *lines):
        self.assertEqual([(raw, self.match(raw).item_id == item, self.match(raw).status) for raw in lines], [(raw, True, "auto") for raw in lines])


class TestCombinedStrengths(Names):
    def test_a_dash_joins_them_as_a_slash_does(self):
        plain, dashed, both = self.card("زانفورج 5/160 مجم 28 قرص"), self.card("زانتريو بلس 40-10-25 مجم 30 قرص"), self.card("زانفيت 10 مج / 20 مج 30 قرص")
        self.own(plain, "زانفورج 5-160 مجم 28 قرص -640ج", "زانفورج 5 ÷160 م 28 قرص", "زانفورج٥-١٦٠مجم 28 قرص", "زانفورج 5 – 160 مجم 28 قرص", "زانفورج 5/160 مجم 28 قرص")
        self.own(dashed, "زانتريو بلس 40/10/25 مجم 30 قرص", "زانتريو بلس40-10-25مجم 30 قرص")
        self.own(both, "زانفيت 10/20 مجم 30 قرص", "زانفيت 10-20 مجم 30 قرص")
        half = self.card("ZANDIOL 80-12.5 MG 28 TAB")
        self.own(half, "ZANDIOL 80/12.5MG 28TAB", "ZANDIOL 80 - 12,5 MG 28 TAB")
        for raw in ("زانفورج 10-160 مجم 28 قرص", "زانفورج 5-80 مجم 28 قرص", "زانفورج 160 مجم 28 قرص", "ZANDIOL 80-25 MG 28 TAB"):
            self.assertNotEqual(self.match(raw).status, "auto", raw)

    def test_the_other_order_is_offered_and_asked_about(self):
        """In a real brand 5/10 and 10/5 are two medicines; in another they are two writings of one."""
        item = self.card("زانفيرام 5/10 مجم 30 قرص", barcodes=["6221025012345"])
        for more in ({}, {"raw_barcode": "6221025012345"}):
            m = self.match("زانفيرام 10-5 مجم 30 قرص", **more)
            self.assertEqual((m.item_id, m.status), (item, "suggested"), more)
        self.assertEqual(self.match("زانفيرام 10-5 مجم 30 قرص").candidates[0].reasons, ["strength_order"])
        other = self.card("زانفيرام 10/5 مجم 30 قرص")
        self.assertEqual((self.match("زانفيرام 10-5 مجم 30 قرص").item_id, self.match("زانفيرام 5-10 مجم 30 قرص").item_id), (other, item))

    def test_a_weaker_combined_tablet_is_no_equal_of_a_stronger_one(self):
        """At the counter, «the same strength» beside an item that ran out: of «5-160» and «10-160» only the 160 was kept, and the one stood for the other."""
        made = {name: self.card(name) for name in ("زانفورج 5-160 مجم 28 قرص", "زانكارد 10-160 مجم 28 قرص", "زانفال 5/160 مجم 28 قرص", "زانسارت 160 مجم 28 قرص")}
        for item in made.values():
            cat.update_item(self.db, self.ctx, item, {"active_ingredient": "Zanlodipine + Zansartan"})
        found = alternatives.for_item(self.db, self.ctx, made["زانفورج 5-160 مجم 28 قرص"])
        self.assertEqual(({x["id"] for x in found["similar"]}, {x["id"] for x in found["other_strength"]}), ({made["زانفال 5/160 مجم 28 قرص"]}, {made["زانكارد 10-160 مجم 28 قرص"], made["زانسارت 160 مجم 28 قرص"]}))

    def test_a_number_of_the_name_is_no_strength(self):
        for raw, strength in (("زان كيو10-100 مجم 30 كبسولة", "100mg"), ("زانفيت د3-1000 مجم 30 قرص", "1000mg"), ("زان اوميجا3-1000 مجم 30 كبسولة", "1000mg"), ("ZAN COQ10-100 MG 30 CAP", "100mg"),
                              ("ZAN OMEGA3-1000 MG 30 CAP", "1000mg"), ("زانبين 20 قرص 5 مجم -640ج", "5mg"), ("زانشاش 5-10 سم", None), ("زانبين بى12 -30 قرص", None)):
            self.assertEqual(parse_name(raw).strength, strength, raw)
        for raw, strength, number in (("زان أوميجا 3-1000 مجم 30 كبسولة", "1000mg", "3"), ("ZAN OMEGA-3-1000 MG 30 CAP", "1000mg", "3"), ("زان كو كيو 10-100 مجم 30 كبسولة", "100mg", "10"), ("ZAN CO Q 10-100 MG 30 CAP", "100mg", "q10"),
                                      ("ZAN B 12-1000 MCG 30 TAB", "1000mcg", "b12"), ("زانفيت ب 12-1000 مكجم 30 قرص", "1000mcg", "12"), ("زانفيت بي 6-50 مجم 30 قرص", "50mg", "6"), ("ZANVIT D 3-125 MCG 30 CAP", "125mcg", "d3"),
                                      ("زانكو 5-160 مجم 28 قرص", "5/160mg", None), ("ZAN CO 10-160 MG 28 TAB", "10/160mg", None),
                                      ("زانتان د 40-12.5 مجم 28 قرص", "40/12.5mg", None)):
            p = parse_name(raw)
            self.assertEqual((p.strength, number is None or number in p.core_tokens, "/" in p.core), (strength, True, False), raw)


class TestWhatStandsBesideTheCount(Names):
    def test_the_strips_count_nothing_more(self):
        two, four, long = self.card("زانادول اكسترا 24 قرص #2شريط"), self.card("زانادول ادفانس 48 قرص #4شرايط"), self.card("زانوجاست 40مجم 28كبسول #4شرررريط")
        self.own(two, "زانادول اكسترا 24 قرص -58ج", "زانادول اكسترا 24 قرص 2 شريط")
        self.own(self.card("Zanfen 30 tab 3 strips"), "ZANFEN 30TAB")
        self.own(four, "زانادول ادفانس 48 قرص"), self.own(long, "زانوجاست 40 مجم 28 كبسولة")
        self.assertNotEqual(self.match("زانادول اكسترا 48 قرص").status, "auto")
        self.assertEqual([(p.pack_count, p.core) for p in map(parse_name, ("زانفاج 500 #50 شريط", "زان اوميجا 3 كبسول 2 شريط", "زانبرين 50 مجم 10 قرص* 10 شريط"))],
                         [(None, "50 500 زانفاج"), (2, "3 اوميجا زان"), (10, "10 زانبرين")])                          # they are all it says; no count beside its form; ten times ten

    def test_a_remark_is_no_part_of_the_name(self):
        for n, (card, *lines) in enumerate((("زانروفين 400 مجم 30 قرص #وحدة", "زانروفين 400 مجم 30 قرص - 78ج"), ("زانتوس سولو 100وحدة 5قلم #ثلاجة", "زانتوس سولو 100 وحدة 5 قلم", "زانتوس سولو 100 وحدة 5 قلم تلاجة لا يرتجع -900ج"),
                                            ("زانوبرال 40 مجم  14قراص", "زانوبرال 40 مجم 14 قرص - 126ج"), ("زانجاموكس 1 ج 14 قرص", "زانجاموكس 1 جم 14 قرص - 178ج", "زانجاموكس 1000 مجم 14 قرص"))):
            self.own(self.card(card), *lines)
        self.assertEqual([parse_name(n).strength for n in ("زانسولين 100 وحدة فيال", "زانسيرنجة 3 سم -2ج")], ["100iu", None])          # a strength, and a price of two pounds
        slow, plain = self.card("Zanrelin SR 75 mg 20 tab"), self.card("Zanplax 5 mg 20 tab")
        self.own(slow, "ZANRELIN S.R.75MG 20TAB", "ZANRELIN S.R. 75 MG 20 TAB"), self.own(plain, "ZANPLAX 5MG F.C.20TAB", "ZANPLAX 5 MG 20 F.C. TAB")
        self.assertNotEqual(self.match("ZANRELIN 75MG 20TAB").status, "auto")
        for name, key in (("Zanrelin S.R.75mg 20 tab", "sr zanrelin|75mg|tab||20|1"), ("Zanplax 5 mg f.c.20 tab", "zanplax|5mg|tab||20|1")):
            self.assertEqual((dedupe_key(name, None, None, 1), bool(_READ_OTHERWISE.search(name))), (key, True))                          # and a card kept before is read again


class TestAStrengthWithNoUnit(Names):
    def test_its_card_is_offered_first_and_asked_about(self):
        bare, other = self.card("زانكور 5 بلاس 30 قرص"), self.card("زانكور 10 بلاس 30 قرص")
        pair = self.card("زانفازيت 10-20 30قرص")
        for raw, item in (("زانكور 5مجم بلاس 30 قرص - 72ج", bare), ("زانكور 10 مجم بلاس 30 قرص", other), ("زانفازيت 10-20 مجم 30 قرص", pair)):
            m = self.match(raw)
            self.assertEqual((m.item_id, m.status, m.candidates[0].reasons), (item, "suggested", ["strength_missing"]), raw)
        full = self.card("زانميز 40 مجم 20 كبسولة")
        self.assertEqual((self.match("زانميز 40 20 كبسوله").item_id, self.match("زانميز 20 20 كبسوله").item_id), (full, None))
        vit = self.card("زانفيت ب12 30 قرص")
        self.assertEqual((self.match("زانفيت ب6 30 قرص").item_id, self.match("زانفيت 12 مجم 30 قرص").status == "auto"), (None, False))
        self.assertTrue(vit)

    def test_the_quick_count_says_what_the_whole_one_says(self):
        """`_factor` leaves items out by the same rules as `score_item`, or a close one is cut unseen."""
        for name in ("زانكور 5 بلاس 30 قرص", "زانكور 5 مجم بلاس 30 قرص", "زانكور 5/10 مجم 30 قرص", "زانكور 5 10 30 قرص", "زانكور ب12 30 قرص", "Zankor 500 mcg 30 tab"):
            self.card(name)
        items = matching._index(self.db, self.ctx.org_id).items.values()
        for raw in ("زانكور 5 مجم بلاس 30 قرص", "زانكور 5 30 قرص", "زانكور 10-5 مجم 30 قرص", "زانكور 5-10 مجم 30 قرص", "زانكور 12 مجم 30 قرص", "ZANKOR 0.5 MG 30 TAB", "ZANKOR 500 30 TAB"):
            q = matching.parse_name(raw)
            for it in items:
                sim = max(matching.name_similarity(q, p) for p in it.parsed)
                self.assertAlmostEqual(matching.score_item(q, it).score, sim * matching._factor(matching._asked(q), it), places=3, msg=(raw, it.label))

    def test_the_proof_that_nothing_close_was_cut_knows_it(self):
        """`_complete` looks through what the shortlist of a long catalogue left out: it may not pass over a card for a number that is its strength."""
        bare, six = self.card("زانكورفالسارتان هيدروكلوروثيازيد 5 30 قرص"), self.card("زانكورفالسارتان هيدروكلوروثيازيد 6 30 قرص")
        found = matching._complete(matching._index(self.db, self.ctx.org_id), parse_name("زانكورفالسارتان هيدروكلوروثيازيد 5 مجم 30 قرص"), {bare, six}, matching.SURE_FROM)
        self.assertEqual([c.item_id for c in found], [bare])


class TestWhatWasKept(Names):
    def test_the_name_itself_and_the_search_stay(self):
        for name in ("زانفورج 5-160 مجم 28 قرص", "زانادول اكسترا 24 قرص #2شريط", "زانوبرال 40 مجم 14قراص #ثلاجة"):
            item = self.card(name)
            row = self.db.one("SELECT name_norm, name_ar FROM items WHERE id=?", (item,))
            self.assertEqual((row["name_norm"], row["name_ar"]), (normalize_text(name), name))
            self.assertEqual([[i["id"] for i in search(self.db, self.ctx, q)["items"]] for q in (name, " ".join(normalize_text(name).split()[:3]))], [[item]] * 2)

    def test_the_first_start_reads_the_cards_and_asks_again_what_nobody_answered(self):
        backfill_search_keys(self.db)                                                          # a program that is there already
        cards = {name: self.card(name) for name in ("زانفورج 5-160 مجم 28 قرص", "زانادول اكسترا 24 قرص #2شريط", "زانروفين 400 مجم 30 قرص #وحدة", "زانوبرال 40 مجم 14قراص", "زانبلين 5 مجم 10 قرص")}
        right = {i: tuple(self.db.one("SELECT strength_norm, dedupe_key, name_norm FROM items WHERE id=?", (i,))) for i in cards.values()}
        old = dict(zip(cards.values(), (("160mg", "5 زانفورج|160mg|tab||28|1"), (None, "24 اكسترا زانادول||tab||2|1"), ("400mg+30iu", "زانروفين|400mg+30iu|tab|||1"), ("40mg", "14 زانوبرال قراص|40mg||||1"), right[cards["زانبلين 5 مجم 10 قرص"]][:2])))
        sl.set_enabled(self.db, self.ctx, True)
        sup = self.db.one("SELECT id FROM suppliers")["id"]
        lid = sl.save(self.db, self.ctx, supplier_id=sup, data=xlsx([[n, name, 100, 20] for n, name in enumerate(("زانروفين 400 مجم 30 قرص", "زانوبرال 40 مجم 14 قرص", "زانبلين 5 مجم 10 قرص", "كورليكس 10 مجم"))]), file_name="l.xlsx", list_date=TODAY.isoformat(), today=TODAY)["id"]
        with self.db.transaction():
            for i, (strength, key) in old.items():
                self.db.execute("UPDATE items SET strength_norm=?, dedupe_key=? WHERE id=?", (strength, key, i))
            for n, (state, item) in enumerate((("unmatched", None), ("suggested", cards["زانبلين 5 مجم 10 قرص"]), ("confirmed", cards["زانبلين 5 مجم 10 قرص"]), ("none", None)), 1):
                self.db.execute("UPDATE supplier_list_lines SET match_status=?, item_id=? WHERE list_id=? AND line_no=(SELECT min(line_no) + ? FROM supplier_list_lines WHERE list_id=?)", (state, item, lid, n - 1, lid))
            self.db.execute("UPDATE org_settings SET value='4' WHERE key=?", (READING_KEY,))             # what the reading before this one wrote
        backfill_search_keys(self.db)
        self.assertEqual({i: tuple(self.db.one("SELECT strength_norm, dedupe_key, name_norm FROM items WHERE id=?", (i,))) for i in right}, right)
        state = lambda: [(r["match_status"], r["item_id"]) for r in self.db.all("SELECT match_status, item_id FROM supplier_list_lines WHERE list_id=? ORDER BY line_no", (lid,))]      # noqa: E731
        self.assertEqual(state(), [("new", None), ("new", None), ("confirmed", cards["زانبلين 5 مجم 10 قرص"]), ("none", None)])      # what a person said stays
        matching.invalidate(self.ctx.org_id)
        sl.match_next(self.db, self.ctx, lid)
        self.assertEqual(state()[:2], [("auto", cards["زانروفين 400 مجم 30 قرص #وحدة"]), ("auto", cards["زانوبرال 40 مجم 14قراص"])])
        backfill_search_keys(self.db)
        self.assertEqual(state()[:2], [("auto", cards["زانروفين 400 مجم 30 قرص #وحدة"]), ("auto", cards["زانوبرال 40 مجم 14قراص"])])      # once


if __name__ == "__main__":
    unittest.main()
