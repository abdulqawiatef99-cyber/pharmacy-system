"""A supplier who writes the price inside every name (25/12/2026): what a person said of a line was kept with that price in it, and the next list, a little dearer, asked again as
if nobody had said anything, or said that the item is not there. The card he said is offered first now, and is never linked by itself: the price may be all that tells 5 mg from
10 mg. Invented names and prices."""
import unittest

from app.catalog import matching, service as cat
from app.catalog.normalize import parse_name
from app.procurement import supplier_lists as sl
from app.purchasing.service import Purchasing
from tests.fixtures.make_invoices import excel_invoice
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase
from tests.test_supplier_lists import TODAY, xlsx


class Said(APICase):
    def setUp(self):
        super().setUp()
        self.sup = cat.create_supplier(self.db, self.ctx, name="Synthetic Supplier")

    def card(self, name):
        return cat.create_item(self.db, self.ctx, {("name_en" if name.isascii() else "name_ar"): name, "public_price": 9000}, force=True)

    def say(self, item, raw, **kw):
        cat.add_alias(self.db, self.ctx, item, raw, supplier_id=self.sup, **kw)

    def match(self, raw, **more):
        return matching.match_line(self.db, self.ctx.org_id, raw_name=raw, **{"supplier_id": self.sup, **more})


class TestTheOffer(Said):
    def test_his_odd_name_at_a_new_price_is_offered_and_never_linked(self):
        item, near = self.card("زانبين 5 مجم 20 قرص"), self.card("كورليكساب 20 قرص")
        self.say(item, "كورليكس 20 قرص -640ج")
        m = self.match("كورليكس 20 قرص - 640 ج")
        self.assertEqual((m.item_id, m.status), (item, "suggested"))                                                  # the very writing: its card, and far from its name
        for raw in ("كورليكس 20 قرص -700ج", "كورليكس 20 قرص 610 ج.م", "كورليكس 20 قرص 700ج"):
            m = self.match(raw)
            self.assertEqual((m.item_id, m.status, m.method, m.warnings), (item, "suggested", "alias", ["said_at_another_price"]), raw)
            self.assertEqual(([c.item_id for c in m.candidates], m.candidates[0].reasons), ([item, near], ["alias"]), raw)
            self.assertLess(m.score, 0.7, raw)                                                                         # with its true likeness, and not as a sure one
        self.assertEqual([self.match(raw).method for raw in ("كورليكس 30 قرص -700ج", "كورليكس 20 قرص", "كورليكس 20 قرص لا يرتجع -700ج")].count("alias"), 0)      # each is another writing

    def test_it_is_offered_though_no_name_is_near(self):
        item = self.card("Zanpin 5 mg 20 tab")
        self.say(item, "KORLIX 20 TAB 640 LE")
        m = self.match("KORLIX 20 TAB 700 LE")
        self.assertEqual((m.item_id, m.status, [c.item_id for c in m.candidates]), (item, "suggested", [item]))        # it was «not there»

    def test_the_price_alone_tells_two_strengths_apart(self):
        five, ten = self.card("زانكور 5 مجم 20 قرص"), self.card("زانكور 10 مجم 20 قرص")
        self.say(five, "زانكور 20 قرص -45ج"), self.say(ten, "زانكور 20 قرص -60ج")
        for price, first, second in ((49, five, ten), (66, ten, five)):
            m = self.match(f"زانكور 20 قرص -{price}ج")
            self.assertEqual((m.item_id, m.status, [c.item_id for c in m.candidates]), (first, "suggested", [first, second]), price)
        self.assertEqual(self.match("زانكور 20 قرص -100ج").method, "fuzzy")                                            # far from both: another box, and nothing is said of it
        self.assertEqual(self.match("زانكور 20 قرص -20ج").method, "fuzzy")

    def test_the_bound_is_counted_in_piasters(self):
        """15.30 is one and a half times 10.20 to the piaster; asked of numbers with a point in them, it was more."""
        self.say(self.card("Zanpin 5 mg 20 tab"), "KORLIX 20 TAB 10.20 LE")
        self.assertEqual([self.match(f"KORLIX 20 TAB {price} LE").status for price in ("15.30", "15.31", "6.80", "6.79")], ["suggested", "unmatched"] * 2)
        self.assertEqual([parse_name(f"KORLIX 20 TAB {price} LE").around_price()[2] for price in ("15.30", "640", "6.8")], [1530, 64000, 680])

    def test_whose_word_it_is(self):
        item, other = self.card("Zanpin 5 mg 20 tab"), cat.create_supplier(self.db, self.ctx, name="Synthetic Supplier Two")
        self.say(item, "KORLIX 20 TAB 640 LE")
        self.assertEqual(self.match("KORLIX 20 TAB 700 LE", supplier_id=other).status, "unmatched")
        cat.add_alias(self.db, self.ctx, item, "KORLIX 20 TAB 650 LE")                                                 # said for every supplier
        self.assertEqual(self.match("KORLIX 20 TAB 700 LE", supplier_id=other).item_id, item)
        with self.db.transaction():
            self.db.execute("UPDATE items SET status='inactive' WHERE id=?", (item,))
        self.assertEqual(self.match("KORLIX 20 TAB 700 LE").status, "unmatched")

    def test_a_name_that_says_it_all_is_linked_unless_a_person_said_another(self):
        item, other = self.card("زانبين 5 مجم 20 قرص"), self.card("زانرول 5 مجم 20 قرص")
        self.say(item, "زانبين 5 مجم 20 قرص -640ج")
        self.assertEqual([(m.item_id, m.status) for m in [self.match("زانبين 5 مجم 20 قرص -700ج")]], [(item, "auto")])
        self.say(other, "زانبين 5 مجم 20 قرص -640ج")                                                                  # he says now that it is the other one
        m = self.match("زانبين 5 مجم 20 قرص -700ج")
        self.assertEqual((m.item_id, m.status, m.candidates[1].item_id), (other, "suggested", item))

    def test_the_whole_writing_around_the_price_is_the_same(self):
        item = self.card("Zanpin 5 mg 20 tab")
        self.say(item, "KORLIX 640 LE 20 TAB"), self.say(item, "VEXADOR PLAIN 640 LE")
        self.assertEqual([self.match(raw).method for raw in ("KORLIX 700 LE 20 TAB", "KORLIX 700 LE 30 TAB", "KORLIX 700 LE", "VEXADOR PLAIN 700 LE", "VEXADOR 700 LE")], ["alias", None, None, "alias", None])

    def test_grams_are_no_price(self):
        item, thirty = self.card("Zanpin 5 mg 20 tab"), self.card("زانفوس كريم 30 جم")
        self.say(item, "زانفوس كريم 30ج")
        self.assertEqual(self.match("زانفوس كريم 35ج").item_id, thirty)


class TestWhereHeSeesIt(Said):
    def test_on_an_invoice_and_in_a_list(self):
        item, near = self.card("زانبين 5 مجم 20 قرص"), self.card("كورليكس 20 قرص")
        self.say(item, "كورليكس بلس 20 قرص -640ج")
        raw = "كورليكس بلس 20 قرص -700ج"
        service = Purchasing(self.db)
        inv = service.import_file(self.ctx, excel_invoice([(raw, 2, 0, 700, 20, 560, 1120, "B1", "12/2030", None)]), "z.xlsx", supplier_id=self.sup)
        line = service.get(self.ctx, inv)["lines"][0]
        self.assertEqual((line["item_id"], line["match_status"], line["match_method"]), (item, "suggested", "alias"))
        self.assertEqual([(c["item_id"], c["reasons"]) for c in line["candidates"]], [(item, ["alias"]), (near, ["modifier_mismatch"])])
        sl.set_enabled(self.db, self.ctx, True)
        kept = sl.save(self.db, self.ctx, supplier_id=self.sup, data=xlsx([[1, raw, 700, 20]]), file_name="l.xlsx", list_date=TODAY.isoformat(), today=TODAY)["id"]
        self.assertEqual(sl.match_next(self.db, self.ctx, kept)["suggested"], 1)
        row = sl.lines(self.db, self.ctx, kept)["rows"][0]
        self.assertEqual((row["item_id"], [c["item_id"] for c in row["candidates"]]), (item, [item, near]))
        sl.decide(self.db, self.ctx, kept, row["id"], item_id=item)                                                    # one press, and the new writing is known
        self.assertEqual((self.match(raw).item_id, self.match(raw).status), (item, "suggested"))                       # far from its card's name: said, and still shown on an invoice

    def test_the_word_said_before_stands_on_the_invoice_though_its_card_is_near(self):
        """The card he said is among the near ones too: it stands first all the same, and says why."""
        five, ten = self.card("زانكور 5 مجم 20 قرص"), self.card("زانكور 10 مجم 20 قرص")
        self.say(ten, "زانكور 20 قرص -60ج")
        service = Purchasing(self.db)
        inv = service.import_file(self.ctx, excel_invoice([("زانكور 20 قرص -66ج", 2, 0, 66, 20, 52.8, 105.6, "B1", "12/2030", None)]), "z.xlsx", supplier_id=self.sup)
        line = service.get(self.ctx, inv)["lines"][0]
        self.assertEqual((line["item_id"], [(c["item_id"], c["reasons"]) for c in line["candidates"]]), (ten, [(ten, ["alias"]), (five, ["strength_missing"])]))


SCREEN = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, invoice] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async () => { const { organization, user } = await (await fetch('/api/me')).json(); localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); });
  await p.goto('about:blank'); await p.goto(base + '/#/purchases/' + invoice); await p.waitForSelector('[data-pick]');
  const read = () => p.$eval('[data-pick]', (x) => [...x.options].map((o) => (o.selected ? '* ' : '') + o.textContent.trim()));
  const out = { said: await read() };
  await p.click('[data-link]');
  out.asked = await p.$eval('[data-link]', (x) => !!x.dataset.armed);
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestOnTheScreen(Said):
    def test_the_reason_stands_beside_the_card(self):
        item = self.card("زانبين 5 مجم 20 قرص")
        self.card("كورليكس 20 قرص")
        self.say(item, "كورليكس بلس 20 قرص -640ج")
        inv = Purchasing(self.db).import_file(self.ctx, excel_invoice([("كورليكس بلس 20 قرص -700ج", 2, 0, 700, 20, 560, 1120, "B1", "12/2030", None)]), "z.xlsx", supplier_id=self.sup)
        out = run_node(self, SCREEN, "owner", OWNER_PW, inv)
        self.assertRegex(out["said"][1], r"^\* زانبين 5 مجم 20 قرص \(\d+%، قلت عليه قبل كده\)$")
        self.assertRegex(out["said"][2], r"^كورليكس 20 قرص \(\d+%\)$")
        self.assertTrue(out["asked"])                                        # his card's name is far from the paper's: one press more, as for every far one


if __name__ == "__main__":
    unittest.main()
