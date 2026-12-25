"""A new card made from a line of a supplier's file (25/12/2026): it took the price that he writes inside the name, and an Arabic name went into the English box.
The program made the very names that its own check of the items' data asks to correct. Invented names and prices."""
import unittest

from app.catalog import service as cat
from app.catalog.normalize import new_card_name
from app.purchasing.service import Purchasing
from tests.fixtures.make_invoices import excel_invoice
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

LINES = ("زانبين 5مجم 20قرص-640ج", "ZANROL 25MG 30TAB 45.5 L.E", "زانبين XR 10 مجم 20 قرص 700ج", "زانفوس كريم 30ج")


class FromAFile(APICase):
    def file(self):
        self.service = Purchasing(self.db)
        data = excel_invoice([(raw, 2, 0, 50, 20, 40, 80, f"B{n}", "12/2030", None) for n, raw in enumerate(LINES)])
        self.invoice = self.service.import_file(self.ctx, data, "invoice.xlsx", supplier_id=cat.create_supplier(self.db, self.ctx, name="Synthetic Supplier"))
        return self.service.get(self.ctx, self.invoice)["lines"]

    def names(self, line):
        item = next(l for l in self.service.get(self.ctx, self.invoice)["lines"] if l["id"] == line["id"])["item_id"]
        return tuple(self.db.one("SELECT name_en, name_ar FROM items WHERE id=?", (item,)))


class TestTheNameOfANewCard(FromAFile):
    def make(self, line, **item):
        self.service.create_item_from_line(self.ctx, self.invoice, line["id"], {"pack_size": 1, **item}, self.service.get(self.ctx, self.invoice)["invoice"]["version"], force=True)
        return self.names(line)

    def test_it_has_no_price_and_stands_in_its_own_box(self):
        lines = self.file()
        self.assertEqual([l["new_name"] for l in lines], ["زانبين 5مجم 20قرص", "ZANROL 25MG 30TAB", "زانبين XR 10 مجم 20 قرص", "زانفوس كريم 30ج"])      # thirty grams, or pounds: as it is
        self.assertEqual([self.make(l) for l in lines[:3]], [(None, "زانبين 5مجم 20قرص"), ("ZANROL 25MG 30TAB", None), (None, "زانبين XR 10 مجم 20 قرص")])

    def test_what_the_person_typed_is_the_name(self):
        lines = self.file()
        self.assertEqual(self.make(lines[0], name_en="ZANBEEN 5 MG 20 TAB"), ("ZANBEEN 5 MG 20 TAB", None))
        self.assertEqual(self.make(lines[1], name_en="زانرول 25 مجم 30 قرص"), (None, "زانرول 25 مجم 30 قرص"))
        self.assertEqual(self.make(lines[2], name_en="زانبين", name_ar="زانبين اكس ار 640ج"), ("زانبين", "زانبين اكس ار 640ج"))      # both given: as they are

    def test_only_the_price_is_taken_off(self):
        for raw, name in (("زانكلاف 1ج 14 قرص 640ج", "زانكلاف 1ج 14 قرص"), ("زانبين 640 مجم 640ج", "زانبين 640 مجم"), ("زانبين 20 قرص 1,250 ج.م لا يرتجع", "زانبين 20 قرص لا يرتجع"),
                          ("زانبين 20 قرص - ٦٤٠ ج", "زانبين 20 قرص"), ("زانجيل 20 قرص", "زانجيل 20 قرص")):
            self.assertEqual(new_card_name(raw), {"name_ar": name}, raw)


SCREEN = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, invoice] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async () => { const { organization, user } = await (await fetch('/api/me')).json(); localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); });
  await p.goto('about:blank'); await p.goto(base + '/#/purchases/' + invoice); await p.waitForSelector('[data-purchase-card]');
  await p.locator('[data-purchase-card]').first().click(); await p.click('dialog [data-card-new]');
  const out = { shown: await p.locator('dialog [name=name_en]').inputValue() };
  await p.click('dialog form button:not([type=button])');
  await p.waitForFunction(() => document.querySelector('[data-purchase-line] [data-line-item]'));
  out.linked = await p.locator('[data-line-item]').first().innerText();
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestOnTheScreen(FromAFile):
    def test_he_sees_the_name_as_the_card_will_have_it(self):
        line = self.file()[0]
        out = run_node(self, SCREEN, "owner", OWNER_PW, self.invoice)
        self.assertEqual(out["shown"], "زانبين 5مجم 20قرص")
        self.assertIn("زانبين 5مجم 20قرص", out["linked"])
        self.assertEqual(self.names(line), (None, "زانبين 5مجم 20قرص"))


if __name__ == "__main__":
    unittest.main()
