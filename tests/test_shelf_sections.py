"""The owner's notes 41 and 42: a section per dosage form, so injections do not stand with the tablets nor eye drops
with the oral drops; a guide to print; and the shelves that mix sections. A suggestion only: nothing is filed or moved
until a person applies it. Synthetic data only."""
import re
import unittest
from pathlib import Path

from app.catalog import card, service as cat, suggest_sections as sg
from app.core.errors import Forbidden
from tests.helpers import OWNER_PW, DBTestCase, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase, H

ROOT = Path(__file__).resolve().parent.parent
EYE, ORAL = "قطرات عين وأذن وأنف", "نقط بالفم"


class FormOfAName(unittest.TestCase):
    def test_each_form_has_its_shelf(self):
        for name, section in (("SAMPLE 500MG 20 TAB", "أقراص وكبسولات"), ("SAMPLE 100MG CAPS", "أقراص وكبسولات"),
                              ("SAMPLE 120ML SYRUP", "شراب ومعلق"), ("SAMPLE SUSP 60ML", "شراب ومعلق"),
                              ("SAMPLE EYE DROPS 5ML", EYE), ("SAMPLE EAR DROPS", EYE), ("SAMPLE NASAL SPRAY", EYE),
                              ("SAMPLE EYE OINTMENT 5GM", EYE), ("SAMPLE ORAL DROPS 15ML", ORAL),
                              ("SAMPLE CREAM 20GM", "كريمات ومراهم"), ("SAMPLE 6 SUPP", "لبوس"),
                              ("SAMPLE 12 EFF TAB", "فوار وأكياس"), ("SAMPLE 10 SACHETS", "فوار وأكياس"),
                              ("SAMPLE INHALER", "بخاخات واستنشاق"),
                              ("SAMPLE EYE VITAMINS 30 TAB", "أقراص وكبسولات"),       # taken by mouth, whatever it is for
                              ("SAMPLE DROPS 15ML", None), ("SAMPLE SOLUTION", None), ("SAMPLE", None)):
            self.assertEqual(sg.form_section(name, "", ""), section, name)

    def test_arabic_names_and_the_written_form(self):
        self.assertEqual(sg.form_section("", "عينة نقط للأنف", ""), EYE)
        self.assertEqual(sg.form_section("", "عينة نقط بالفم", ""), ORAL)
        self.assertIsNone(sg.form_section("", "عينة نقط انفلونزا", ""))            # «انف» inside a word is not the nose
        self.assertEqual(sg.form_section("SAMPLE", "", "eyedrops"), EYE)
        self.assertEqual(sg.form_section("SAMPLE", "", "syrup"), "شراب ومعلق")

    def test_the_screen_offers_the_same_sections(self):
        js = (ROOT / "app" / "web" / "app.js").read_text(encoding="utf-8")
        listed = re.findall(r'"([^"]+)"', re.search(r"const CAT_FORMS = \[(.*?)\];", js).group(1))
        self.assertEqual(listed, [n for n, _ in sg.FORM_SECTIONS])
        en = (ROOT / "app" / "web" / "i18n-en.js").read_text(encoding="utf-8")
        for text in [*listed, *sg.ABOUT.values()]:
            self.assertIn(f'\n"{text}": ', en)


class Sections(DBTestCase):
    def setUp(self):
        super().setUp()
        card.ensure_default_categories(self.db)

    def item(self, en, section=None, **more):
        iid = cat.create_item(self.db, self.ctx, {"name_en": en, "public_price": 100, **more})
        if section:
            card.set_category(self.db, self.ctx, [iid], self.sections()[section]["id"])
        return iid

    def sections(self):
        return {c["name"]: c for c in card.list_categories(self.db, self.ctx)}

    def where(self):
        r = sg.suggest(self.db, self.ctx)
        return {i: g["category"] for g in r["groups"] for i in g["ids"]}, r

    def as_role(self, *perms):
        return type(self.ctx)(**{**self.ctx.__dict__, "permissions": frozenset(perms)})

    def test_nothing_changes_until_he_asks_for_the_sections(self):
        filed, loose = self.item("SAMPLE A 20 TAB", "أدوية"), self.item("SAMPLE B 20 TAB")
        where, r = self.where()
        self.assertEqual((where, r["by_form"]), ({loose: "أدوية"}, False))
        self.assertNotIn(filed, where)

    def test_the_big_medicines_section_is_spread_and_no_other(self):
        tab, amp = self.item("SAMPLE A 20 TAB", "أدوية"), self.item("SAMPLE B 5 AMP", "أدوية")
        eye, drops = self.item("SAMPLE C EYE DROPS", "أدوية"), self.item("SAMPLE D DROPS", "أدوية")
        plain, his = self.item("SAMPLE E 5MG", "أدوية"), self.item("SAMPLE F 20 TAB", "مستلزمات طبية")
        new = self.item("SAMPLE G SYRUP")
        self.item("SAMPLE B 5 AMP 2ML", "حقن")                                      # he put its other size there
        self.assertEqual(sg.add_form_sections(self.db, self.ctx), [n for n, _ in sg.FORM_SECTIONS])
        self.assertEqual(sg.add_form_sections(self.db, self.ctx), [])               # a second press adds nothing
        where, r = self.where()
        self.assertEqual(where, {tab: "أقراص وكبسولات", amp: "حقن", eye: EYE, new: "شراب ومعلق"})
        self.assertEqual((r["unclear_drops"], r["unmatched"]), (1, 0))
        for i in (drops, plain, his):
            self.assertNotIn(i, where)
        self.assertEqual({c["items"] for n, c in self.sections().items() if n in dict(sg.FORM_SECTIONS)}, {0})  # a suggestion

    def test_the_new_sections_take_the_return_rule_of_the_medicines(self):
        card.save_category(self.db, self.ctx, {"no_return": True}, self.sections()["أدوية"]["id"])
        with self.assertRaises(Forbidden):
            sg.add_form_sections(self.db, self.as_role("items.read", "items.write"))
        self.assertNotIn("لبوس", self.sections())                                   # refused before the first one
        sg.add_form_sections(self.db, self.ctx)
        self.assertEqual(self.sections()["لبوس"]["no_return"], 1)

    def test_a_section_he_closed_is_not_opened_again(self):
        c = card.save_category(self.db, self.ctx, {"name": "لبوس"})
        card.save_category(self.db, self.ctx, {"is_active": 0}, c["id"])
        self.assertNotIn("لبوس", sg.add_form_sections(self.db, self.ctx))
        self.assertEqual(self.sections()["لبوس"]["is_active"], 0)
        i = self.item("SAMPLE 6 SUPP")
        self.assertEqual(self.where()[0][i], "أدوية")

    def test_who_may(self):
        with self.assertRaises(Forbidden):
            sg.add_form_sections(self.db, self.as_role("items.read"))
        with self.assertRaises(Forbidden):
            sg.shelf_guide(self.db, self.as_role("sales.create"))

    def test_the_guide_and_the_mixed_shelves(self):
        for i in range(3):
            self.item(f"SAMPLE TAB {i}", "أدوية", location="A1")
        odd = self.item("SAMPLE AMP", "حقن", location=" A1 ")
        self.item("SAMPLE AMP 2", "حقن", location="B1")
        self.item("NO PLACE", "حقن")
        self.item("NO SECTION", location="A1")
        secret = self.item("SECRET AMP", "حقن", location="A1", hidden=True)
        g = sg.shelf_guide(self.db, self.as_role("items.read"))
        by = {s["name"]: s for s in g["sections"]}
        self.assertEqual(by["أدوية"]["places"], [{"place": "A1", "items": 3}])
        self.assertEqual((by["حقن"]["items"], by["حقن"]["places"]), (3, [{"place": "A1", "items": 1}, {"place": "B1", "items": 1}]))
        self.assertEqual((g["no_place"], g["no_section"]), (1, 1))
        self.assertEqual(len(g["mixed"]), 1)
        m = g["mixed"][0]
        self.assertEqual((m["place"], m["section"], m["items"]), ("A1", "أدوية", 3))
        self.assertEqual([(o["section"], o["items"], [n["id"] for n in o["names"]]) for o in m["odd"]], [("حقن", 1, [odd])])
        self.assertNotIn(secret, str(g))
        self.assertIn(secret, str(sg.shelf_guide(self.db, self.ctx)))               # the owner sees his hidden items


SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, shots] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {};
  await p.evaluate(async () => { const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); });
  await p.setViewportSize({ width: 1366, height: 768 });
  await p.goto(base + '/#/categories');
  await p.locator('#catFormsGo').click();
  await p.waitForSelector('#catForms', { state: 'detached' });
  await p.locator('#sugGo').click();
  await p.waitForSelector('#sugBox details');
  out.groups = await p.$$eval('#sugBox summary b', (b) => b.map((x) => x.textContent));
  out.unclear = await p.locator('#sugBox .b-warn').innerText();
  for (let i = await p.locator('#sugBox details').count(); i > 0; i--) {
    if (!(await p.locator('#sugBox details').count())) { await p.locator('#sugGo').click(); await p.waitForSelector('#sugBox details'); }
    await p.locator('#sugBox summary').first().click();
    await p.locator('#sugBox [data-apply]').first().click();
    await p.waitForSelector('#sugBox details', { state: 'detached' });
  }
  await p.locator('#shelfGo').click();
  await p.waitForSelector('#shelfRep table');
  out.guide = await p.locator('#shelfRep').innerText();
  if (shots) await p.screenshot({ path: shots + '/shelf-1366.png', fullPage: true });
  await p.setViewportSize({ width: 390, height: 844 });
  out.over = await p.locator('#shelfBox').evaluate((e) => e.scrollWidth - e.clientWidth);
  if (shots) await p.locator('#shelfBox').screenshot({ path: shots + '/shelf-390.png' });
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TheScreen(APICase):
    def test_add_suggest_apply_and_the_guide(self):
        import os
        card.ensure_default_categories(self.db)
        med = next(c["id"] for c in card.list_categories(self.db, self.ctx) if c["name"] == "أدوية")
        ids = [cat.create_item(self.db, self.ctx, {"name_en": n, "public_price": 100, "location": "A1"})
               for n in ("SAMPLE A 20 TAB", "SAMPLE B 10 TAB", "SAMPLE C 5 AMP", "SAMPLE D DROPS")]
        card.set_category(self.db, self.ctx, ids, med)
        inj = next(c["id"] for c in card.list_categories(self.db, self.ctx) if c["name"] == "حقن")
        card.set_category(self.db, self.ctx, [cat.create_item(self.db, self.ctx, {"name_en": "SAMPLE C 5 AMP 2ML", "public_price": 100})], inj)      # its other size, put there by him
        out = run_node(self, SCRIPT, "owner", OWNER_PW, os.environ.get("PHARM_SHOTS", ""))
        self.assertEqual(out["groups"], ["حقن", "أقراص وكبسولات"])
        self.assertIn("1 صنف نقط", out["unclear"])
        self.assertIn("A1: أغلبه أقراص وكبسولات (2)", out["guide"])
        self.assertIn("SAMPLE C 5 AMP", out["guide"])
        self.assertLessEqual(out["over"], 0)

    def test_the_routes_need_a_person(self):
        self.assertEqual(self.c.get("/api/categories/shelf-guide").status_code, 401)
        self.http_login()
        self.assertEqual(len(self.c.post("/api/categories/by-form", json={}, headers=H).json()["added"]), 8)
        self.assertEqual(self.c.get("/api/categories/shelf-guide").status_code, 200)
