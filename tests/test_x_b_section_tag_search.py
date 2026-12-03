"""Owner request 30 (2/12): the item's section works as a tag in search: «#تلاجة» or «#برطمان» finds the
items of that section, alone or with a piece of the name after it. Reuses the sections (categories)."""
import re
from pathlib import Path

from app.catalog import card
from app.catalog import service as cat
from app.catalog.search import search
from app.core import unified_search
from tests.helpers import DBTestCase

ROOT = Path(__file__).resolve().parent.parent


class TestSectionTagSearch(DBTestCase):
    def setUp(self):
        super().setUp()
        self.fridge = card.save_category(self.db, self.ctx, {"name": "تلاجة", "mark": "fridge"})["id"]
        self.jar = card.save_category(self.db, self.ctx, {"name": "برطمان"})["id"]
        self.care = card.save_category(self.db, self.ctx, {"name": "عناية بالبشرة"})["id"]
        mk = lambda en, ar: cat.create_item(self.db, self.ctx, {"name_en": en, "name_ar": ar, "public_price": 1000})  # noqa: E731
        self.lantus, self.mixtard = mk("LANTUS 100 IU PEN", "لانتوس قلم"), mk("MIXTARD 30 VIAL", "ميكستارد")
        self.vitc, self.cream = mk("VITAMIN C JAR 100 TAB", "فيتامين سي"), mk("PANTHENOL CREAM 50 GM", "بانثينول كريم")
        self.plain = mk("LANTERN SYRUP 120 ML", "لانترن شراب")
        card.set_category(self.db, self.ctx, [self.lantus, self.mixtard], self.fridge)
        card.set_category(self.db, self.ctx, [self.vitc], self.jar)
        card.set_category(self.db, self.ctx, [self.cream], self.care)

    def ids(self, q, **kw):
        return {i["id"] for i in search(self.db, self.ctx, q, **kw)["items"]}

    def test_tag_alone_lists_the_section(self):
        r = search(self.db, self.ctx, "#تلاجة")
        self.assertEqual({i["id"] for i in r["items"]}, {self.lantus, self.mixtard})
        self.assertEqual(r["hint"], {"kind": "section", "section": "تلاجة"})
        self.assertEqual(self.ids("#برطمان"), {self.vitc})

    def test_tag_with_a_piece_of_the_name(self):
        self.assertEqual(self.ids("#تلاجة lan"), {self.lantus})         # LANTERN is not in the fridge section
        self.assertEqual(self.ids("#تلاجة ميكس"), {self.mixtard})
        self.assertEqual(self.ids("lan"), {self.lantus, self.plain})      # without the tag: as before

    def test_a_code_after_the_tag_stays_inside_the_section(self):
        other = cat.create_item(self.db, self.ctx, {"name_en": "CETAL 500 MG 20 TAB", "code": "4411", "public_price": 2000},
                                barcodes=["6221025012345"])
        self.assertEqual(self.ids("4411"), {other})
        self.assertEqual(self.ids("#تلاجة 4411"), set())
        self.assertEqual(self.ids("#تلاجة 6221025012345"), set())

    def test_an_outside_item_with_that_code_takes_no_place_in_the_limit(self):
        cat.create_item(self.db, self.ctx, {"name_en": "ZINC 20 TAB", "code": "LAN", "public_price": 2000})
        cat.create_item(self.db, self.ctx, {"name_en": "IRON 30 CAP", "code": "ELAN", "public_price": 2000})
        self.assertEqual(self.ids("#تلاجة lan", limit=1), {self.lantus})

    def test_spelling_and_start_of_the_name(self):
        self.assertEqual(self.ids("#ثلاجة"), {self.lantus, self.mixtard})   # ث / ت
        self.assertEqual(self.ids("#تلاجه"), {self.lantus, self.mixtard})   # ة / ه
        self.assertEqual(self.ids("#برط"), {self.vitc})                      # the start of the name is enough
        self.assertEqual(self.ids("#عناية_بالبشرة"), {self.cream})           # a name of two words: _ for the space
        self.assertEqual(self.ids("#عناية"), {self.cream})

    def test_unknown_section_finds_nothing_and_says_so(self):
        r = search(self.db, self.ctx, "#مفيش")
        self.assertEqual(r["items"], [])
        self.assertEqual(r["hint"], {"kind": "section_unknown"})
        self.assertEqual(search(self.db, self.ctx, "#")["hint"], {"kind": "section_unknown"})

    def test_inactive_section_and_other_org_are_not_tags(self):
        card.save_category(self.db, self.ctx, {"name": "برطمان", "is_active": 0}, self.jar)
        self.assertEqual(search(self.db, self.ctx, "#برطمان")["hint"], {"kind": "section_unknown"})
        with self.db.transaction():
            self.db.execute("INSERT INTO organizations (id, org_type, name) VALUES ('org2', 'pharmacy', 'other')")
            self.db.execute("INSERT INTO categories (id, org_id, name) VALUES ('c2', 'org2', 'سري')")
        self.assertEqual(search(self.db, self.ctx, "#سري")["hint"], {"kind": "section_unknown"})

    def test_the_top_bar_search_takes_the_tag(self):
        r = unified_search.search(self.db, self.ctx, "#تلاجة")
        self.assertEqual({i["id"] for i in r["groups"]["items"]}, {self.lantus, self.mixtard})

    def test_screens_explain_the_tag(self):
        js = (ROOT / "app" / "web" / "app.js").read_text(encoding="utf-8")
        self.assertRegex(js, r'h\.kind === "section"')
        self.assertRegex(js, r'h\.kind === "section_unknown"')
        self.assertTrue(re.search(r"#تلاجة", js), "the items screen tells how to search by section")
