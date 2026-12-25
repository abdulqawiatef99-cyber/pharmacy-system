"""«.5 mg» is half a milligram (25/12/2026, found by a review of another request). The point was dropped before anything was compared: a supplier's
line «.5 MG» was linked by itself to the card of 5 mg, a line «25 MG» to the card «.25 mg», and the check of the items' data offered to write 25 in the
strength of a card of 0.25. Invented names only."""
import unittest
from unittest import mock

from app.catalog import matching, search as search_module, service as cat
from app.catalog.normalize import normalize_text, parse_name, point_unclear
from app.catalog.search import READING, READING_KEY, backfill_search_keys, search
from app.core.errors import Conflict
from app.db import new_id
from app.reports.item_health import item_health
from tests.test_api import APICase


class TestHowItIsRead(unittest.TestCase):
    def test_a_point_with_nothing_before_it(self):
        for text, norm, strength in ((".5 mg", "0.5 mg", "0.5mg"), ("Zan .25MG 30TAB", "zan 0.25 mg 30 tab", "0.25mg"), ("زان ٫٥ مجم", "زان 0.5 مجم", "0.5mg"),
                                     ("Zan (.05%) cream", "zan 0.05% cream", "0.05%"), ("Zan 80/.5 mg", "zan 80/0.5 mg", "80/0.5mg"), ("Zan F.C. .5 gm", "zan f c 0.5 gm", "500mg"),
                                     ("Zan .125 mg/5ml", "zan 0.125 mg/5 ml", "0.125mg/5ml"), ("Zan ,5 mg", "zan 0.5 mg", "0.5mg"),
                                     # thousands, as the sale reads them; a comma between two digits is a decimal otherwise
                                     ("Zan 1,000 mg", "zan 1000 mg", "1000mg"), ("زان ١٠٬٠٠٠ وحدة", "زان 10000 وحده", "10000iu"), ("Zan 1,200,000 IU", "zan 1200000 iu", "1200000iu"), ("Zan 0,125 mg", "zan 0.125 mg", "0.125mg"),
                                     ("Zan 2,5 mg", "zan 2.5 mg", "2.5mg"), ("Zan tab,5 mg", "zan tab 5 mg", "5mg"), ("Zan cream ,30", "zan cream 30", None), ("Zanopril.5mg", "zanopril 5 mg", "5mg"),
                                     # as it was: a point after a letter or a full stop ends a word, and a number before it makes a decimal
                                     ("Zan tab.20 mg", "zan tab 20 mg", "20mg"), ("زان قرص.20", "زان قرص 20", None), ("Zan 2.5 mg", "zan 2.5 mg", "2.5mg"), ("Zan 0.5mg", "zan 0.5 mg", "0.5mg"),
                                     ("Zan 0,5 mg", "zan 0.5 mg", "0.5mg"), ("Zan. 5 mg", "zan 5 mg", "5mg"), ("Zan ..5 mg", "zan 5 mg", "5mg"), ("Zan 5. mg", "zan 5 mg", "5mg")):
            self.assertEqual((normalize_text(text), parse_name(text).strength), (norm, strength), text)

    def test_a_point_between_the_name_and_its_strength_may_be_either(self):
        for text, unclear in (("Zanopril.5mg 20 tab", True), ("Zanopril.25 mg", True), ("زانوبريل.٥ مجم", True), ("Zanopril,5mg", True), ("Zancream.05% 15 gm", True),
                              ("Zanopril tab.20 mg", False), ("Zanopril F.C.Tab.20mg", False), ("زانوبريل قرص.20 مجم", False), ("Zanopril .5 mg", False), ("Zanopril 2.5 mg", False), ("Zanopril 10 mg.20 tab", False),
                              ("Zanvit B.12 1000 mcg", False), ("Zanopril S.R.100 mg", False), ("Zanvit C.500 mg", False), ("Zanopril.20 tab", False), ("Zanopril", False), (None, False)):
            self.assertEqual(point_unclear(text), unclear, text)


class Cards(APICase):
    def card(self, name, **more):
        return cat.create_item(self.db, self.ctx, {("name_en" if name.isascii() else "name_ar"): name, "public_price": 1000, **more}, force=True)

    def linked(self, raw, supplier=None):
        m = matching.match_line(self.db, self.ctx.org_id, supplier_id=supplier, raw_name=raw)
        return m.item_id if m.status == "auto" else None


class TestWhatALineIsLinkedTo(Cards):
    def test_ten_times_the_strength_is_another_medicine(self):
        five, half = self.card("Zanpin 5 mg 20 tab"), self.card("Zanpin 0.5 mg 20 tab")
        quarter = self.card("Zanrol .25 mg 30 tab")
        self.assertEqual({raw: self.linked(raw) for raw in ("ZANPIN .5 MG 20 TAB", "ZANPIN 0.5MG 20TAB", "ZANPIN 5 MG 20 TAB", "ZANROL .25 MG 30 TAB", "ZANROL 0.25 MG 30 TAB", "ZANROL 25 MG 30 TAB")},
                         {"ZANPIN .5 MG 20 TAB": half, "ZANPIN 0.5MG 20TAB": half, "ZANPIN 5 MG 20 TAB": five, "ZANROL .25 MG 30 TAB": quarter, "ZANROL 0.25 MG 30 TAB": quarter, "ZANROL 25 MG 30 TAB": None})

    def test_where_the_writing_may_be_either_a_person_says(self):
        five = self.card("Zanpin 5 mg 20 tab")
        m = matching.match_line(self.db, self.ctx.org_id, raw_name="ZANPIN.5MG 20 TAB")
        self.assertEqual((m.item_id, m.status, m.warnings), (five, "suggested", ["strength_unclear"]))           # offered, and not linked by itself
        cat.add_alias(self.db, self.ctx, five, "ZANPIN.5MG 20 TAB")
        self.assertEqual(self.linked("ZANPIN.5MG 20 TAB"), five)                                                  # he said it once
        same = self.card("Zanrex.5mg 20 tab")
        self.assertEqual((self.linked("ZANREX.5MG 20 TAB"), self.linked("ZANREX 5 MG 20 TAB"), self.linked("ZANREX TAB.5 MG 20")), (same, None, None))
        thousand = self.card("Zanmet 1000 mg 30 tab")
        self.card("Zanmet 1 mg 30 tab")
        self.assertEqual(self.linked("ZANMET 1,000 MG 30 TAB"), thousand)

    def test_a_card_of_a_half_is_no_double_of_five_and_is_one_of_a_half(self):
        self.card("Zanpin 5 mg 20 tab")
        cat.create_item(self.db, self.ctx, {"name_en": "Zanpin .5 mg 20 tab", "public_price": 1000})          # it was «a very similar item»
        with self.assertRaises(Conflict):
            cat.create_item(self.db, self.ctx, {"name_en": "Zanpin 0.5 mg 20 tab", "public_price": 1000})

    def test_the_check_of_the_data_says_nothing_false_of_it(self):
        ids = {self.card("Zanrol .25 mg 30 tab", strength="0.25 mg"), cat.create_item(self.db, self.ctx, {"name_en": "Zanpin .5mg 20tab", "name_ar": "زانبين 0.5 مجم 20 قرص", "public_price": 1000})}
        self.assertEqual([r["text"] for r in item_health(self.db, self.ctx, limit=100)["rows"] if r["item_id"] in ids and r["key"] in ("strength_field", "names_differ")], [])


class TestWhatWasKeptBefore(Cards):
    """A database of the program before it: the keys as they were written then."""

    def old(self, table, row, **keys):
        with self.db.transaction():
            self.db.execute(f"UPDATE {table} SET {', '.join(f'{k}=?' for k in keys)} WHERE id=?", (*keys.values(), row))

    def start(self):
        backfill_search_keys(self.db)                            # as the program does each time it starts

    def setUp(self):
        super().setUp()
        self.sup = self.db.one("SELECT id FROM suppliers")["id"]
        self.quarter = self.card("Zanrol .25 mg 30 tab", name_ar="زانرول ٫٢٥ مجم 30 قرص")
        self.old("items", self.quarter, name_norm="zanrol 25 mg 30 tab", name_ar_norm="زانرول 25 مجم 30 قرص", strength_norm="25mg", dedupe_key="zanrol|25mg|tab||30|1")
        with self.db.transaction():
            self.db.execute("DELETE FROM org_settings WHERE key=?", (READING_KEY,))
        matching.invalidate(self.ctx.org_id)

    def row(self, item):
        return dict(self.db.one("SELECT * FROM items WHERE id=?", (item,)))

    def test_a_card_is_read_again_once_and_nothing_else_of_it_changes(self):
        other = self.card("Zanplain 2.5 mg 10 tab")
        before, plain = self.row(self.quarter), self.row(other)
        self.assertEqual(self.linked("ZANROL 25 MG 30 TAB"), self.quarter)                     # what it did
        self.start()
        after = self.row(self.quarter)
        self.assertEqual({k: after[k] for k in after if after[k] != before[k]}, {"name_norm": "zanrol 0.25 mg 30 tab", "name_ar_norm": "زانرول 0.25 مجم 30 قرص", "strength_norm": "0.25mg", "dedupe_key": "zanrol|0.25mg|tab||30|1"})
        self.assertEqual(self.row(other), plain)
        matching.invalidate(self.ctx.org_id)                                                   # a program that starts has no index yet
        self.assertEqual((self.linked("ZANROL 25 MG 30 TAB"), self.linked("ZANROL .25 MG 30 TAB")), (None, self.quarter))
        self.assertEqual([[i["id"] for i in search(self.db, self.ctx, q)["items"]] for q in ("zanrol .25", "zanrol 0.25", "زانرول ٫٢٥")], [[self.quarter]] * 3)
        self.assertEqual(self.db.one("SELECT value v FROM org_settings WHERE key=?", (READING_KEY,))["v"], str(READING))
        self.old("items", self.quarter, name_norm="again")
        with self.assertNoLogs("pharm.search"):
            self.start()
        self.assertEqual(self.row(self.quarter)["name_norm"], "again")                         # once
        with mock.patch.object(search_module, "READING", READING + 1):                          # and once more after the next change of the reading
            self.start()
        self.assertEqual((self.row(self.quarter)["name_norm"], self.db.one("SELECT value v FROM org_settings WHERE key=?", (READING_KEY,))["v"]), ("zanrol 0.25 mg 30 tab", str(READING + 1)))

    def test_a_program_that_read_the_points_alone_reads_the_commas_after_it(self):
        """Release 43 read «.25» again and wrote that it had; «1,000 mg» was still one milligram to it."""
        thousand, twin = self.card("Zanmet 1,000 mg 30 tab"), self.card("Zanrol 0.25 mg 30 tab")
        cat.add_alias(self.db, self.ctx, thousand, "ZNMT 1,000MG"), cat.add_alias(self.db, self.ctx, twin, "ZNRL 0.25 MG"), cat.add_alias(self.db, self.ctx, twin, "ZNRL 0.25MG X")
        alias = {r["alias_raw"]: r["id"] for r in self.db.all("SELECT id, alias_raw FROM item_aliases")}
        doubled = {"dedupe_key": f"zanrol|0.25mg|tab||30|1|dup:{self.quarter}", "name_norm": "zanrol 0.25 mg 30 tab", "name_ar_norm": "زانرول 0.25 مجم 30 قرص", "strength_norm": "0.25mg"}
        self.old("items", self.quarter, **doubled)                                             # two cards of one name, as it left them
        self.old("items", thousand, name_norm="zanmet 1.000 mg 30 tab", strength_norm="1mg", dedupe_key="zanmet|1mg|tab||30|1")
        self.old("item_aliases", alias["ZNMT 1,000MG"], alias_norm="znmt 1.000 mg")
        self.old("item_aliases", alias["ZNRL 0.25MG X"], alias_raw="ZNRL .25MG", alias_norm=f"znrl 0.25 mg|{alias['ZNRL 0.25MG X']}")
        with self.db.transaction():
            self.db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?,'names_read_with_their_point','1')", (self.ctx.org_id,))
        self.start()
        self.assertEqual([self.row(thousand)[k] for k in ("name_en", "name_norm", "strength_norm", "dedupe_key")], ["Zanmet 1,000 mg 30 tab", "zanmet 1000 mg 30 tab", "1000mg", "zanmet|1000mg|tab||30|1"])
        self.assertEqual({k: self.row(self.quarter)[k] for k in doubled}, doubled)
        self.assertEqual({r["id"]: r["alias_norm"] for r in self.db.all("SELECT id, alias_norm FROM item_aliases")},
                         {alias["ZNMT 1,000MG"]: "znmt 1000 mg", alias["ZNRL 0.25 MG"]: "znrl 0.25 mg", alias["ZNRL 0.25MG X"]: f"znrl 0.25 mg|{alias['ZNRL 0.25MG X']}"})
        matching.invalidate(self.ctx.org_id)
        self.assertEqual((self.linked("ZANMET 1000 MG 30 TAB"), self.linked("ZANMET 1 MG 30 TAB")), (thousand, None))

    def test_a_strength_written_in_its_own_box(self):
        said = self.card("Zanfield 30 tab", strength="٫٥ مجم")
        self.old("items", said, strength_norm="5mg", dedupe_key="zanfield|5mg|tab||30|1")
        self.start()
        self.assertEqual([self.row(said)[k] for k in ("strength", "strength_norm", "dedupe_key")], ["٫٥ مجم", "0.5mg", "zanfield|0.5mg|tab||30|1"])

    def test_it_never_keeps_the_program_from_starting(self):
        before = self.row(self.quarter)
        with mock.patch.object(cat, "read_from_names", side_effect=ValueError("a name nobody can read")), self.assertLogs("pharm.search", "ERROR"):
            self.start()
        self.assertEqual((self.row(self.quarter), self.db.one("SELECT 1 FROM org_settings WHERE key=?", (READING_KEY,))), (before, None))
        self.start()                                                                           # the next start asks again
        self.assertEqual(self.row(self.quarter)["strength_norm"], "0.25mg")

    def test_two_cards_of_one_name_stay_two(self):
        twin = self.card("Zanrol 0.25 mg 30 tab")
        self.start()
        self.assertEqual((self.row(twin)["dedupe_key"], self.row(self.quarter)["dedupe_key"]), ("zanrol|0.25mg|tab||30|1", f"zanrol|0.25mg|tab||30|1|dup:{self.quarter}"))

    def test_the_spellings_and_the_lists_too(self):
        cat.add_alias(self.db, self.ctx, self.quarter, "ZANRL .25MG", supplier_id=self.sup), cat.add_alias(self.db, self.ctx, self.quarter, "ZNRL .25MG", supplier_id=self.sup)
        mine = lambda: {r["alias_raw"]: r["id"] for r in self.db.all("SELECT id, alias_raw FROM item_aliases")}      # noqa: E731
        self.old("item_aliases", mine()["ZANRL .25MG"], alias_norm="zanrl 25 mg"), self.old("item_aliases", mine()["ZNRL .25MG"], alias_norm="znrl 25 mg")
        cat.add_alias(self.db, self.ctx, self.quarter, "ZNRL 0.25 MG", supplier_id=self.sup)   # the right writing of the second is known too
        mine, plain = mine(), self.card("Zanplain 2.5 mg")
        with self.db.transaction():
            lst = new_id()
            self.db.execute("INSERT INTO supplier_lists (id, org_id, supplier_id, list_date, file_sha256) VALUES (?,?,?,'2026-12-20','x')", (lst, self.ctx.org_id, self.sup))
            for n, (raw, norm, status) in enumerate((("ZANROL .25 MG", "zanrol 25 mg", "auto"), ("ZANROL .25 MG X", "zanrol 25 mg x", "confirmed"), ("ZANPLAIN 2.5 MG", "zanplain 2.5 mg", "auto"), ("ZANPLAIN 1,000 MG", "zanplain 1.000 mg", "auto"))):
                self.db.execute("INSERT INTO supplier_list_lines (id, org_id, list_id, line_no, raw_name, name_norm, match_status, match_method, match_score, item_id) VALUES (?,?,?,?,?,?,?,'fuzzy',1.0,?)",
                                (new_id(), self.ctx.org_id, lst, n, raw, norm, status, plain if n == 2 else self.quarter))
        self.start()
        self.assertEqual({r["id"]: r["alias_norm"] for r in self.db.all("SELECT id, alias_norm FROM item_aliases")},
                         {mine["ZANRL .25MG"]: "zanrl 0.25 mg", mine["ZNRL .25MG"]: f"znrl 0.25 mg|{mine['ZNRL .25MG']}", mine["ZNRL 0.25 MG"]: "znrl 0.25 mg"})
        self.assertEqual([(r["name_norm"], r["match_status"], r["item_id"]) for r in self.db.all("SELECT * FROM supplier_list_lines ORDER BY line_no")],
                         [("zanrol 0.25 mg", "new", None), ("zanrol 0.25 mg x", "confirmed", self.quarter), ("zanplain 2.5 mg", "auto", plain), ("zanplain 1000 mg", "new", None)])      # linked by the program: looked at again; by a person: his


if __name__ == "__main__":
    unittest.main()
