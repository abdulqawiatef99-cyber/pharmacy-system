"""Review h-ux item 1: the pack question of a pack-size-1 item follows its dosage form (owner decision).
Tablets/capsules: «العلبة فيها كام شريط؟»; sachets: «كام كيس في العلبة؟» with the unit «كيس»; syrup, cream,
drops, injection, effervescent, spray, suppository, gel, lotion, shampoo, solution, powder: no question."""
import json
import unittest
from decimal import Decimal

from app.catalog import service as catalog
from app.catalog.normalize import pack_question
from app.inventory import service as inventory
from app.sales.service import Sales
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase


class PackQuestionRule(unittest.TestCase):
    def test_form_from_saved_form_or_name(self):
        for name in ("Synthetic 500 mg 20 tab", "Synthetic 30 caps", "صنف تجريبي 20 قرص", "Synthetic Plain"):
            self.assertEqual(pack_question(None, name), "strips", name)
        for name in ("Synthetic 3 gm 10 sachets", "صنف تجريبي 1 جم 10 كيس"):
            self.assertEqual(pack_question(None, name), "sachets", name)
        for name in ("شراب تجريبي 120 مل", "Synthetic 120 ml syrup", "Synthetic cream 15 gm", "Synthetic eye drops",
                     "Synthetic 75 mg amp", "Synthetic eff tabs", "Synthetic spray", "لبوس تجريبي",
                     "Synthetic gel", "Synthetic lotion", "Synthetic shampoo", "Synthetic solution",
                     "Synthetic powder"):
            self.assertIsNone(pack_question(None, name), name)
        self.assertIsNone(pack_question("syrup", "Synthetic 20 tab"))      # the saved form wins over the name
        self.assertEqual(pack_question(None, None, "صنف تجريبي 10 كيس"), "sachets")   # the Arabic name too


class _Case(APICase):
    def setUp(self):
        super().setUp()
        self.http_login()

    def make(self, name, qty=5, form=None):
        item = catalog.create_item(self.db, self.ctx, {"name_en": name, "pack_size": 1, "public_price": 1000})
        if form is not None:      # an imported item: no saved form, only the name tells
            with self.db.transaction():
                self.db.execute("UPDATE items SET dosage_form=? WHERE id=?", (form or None, item))
        with self.db.transaction():
            inventory.post_movement(self.db, self.ctx, item_id=item, qty_delta=qty, movement_type="opening",
                                    unit_cost=Decimal("5"))
        return item


class PackQuestionApi(_Case):
    def test_item_search_card_and_sale_line(self):
        cases = {self.make("Synthetic Amber 120 ml syrup", form=""): None,
                 self.make("Synthetic Teal 3 gm 10 sachets", form=""): "sachets",
                 self.make("Synthetic Rose 20 tab"): "strips"}
        sales = Sales(self.db)
        sid = sales.create(self.ctx)
        for item in cases:
            sales.add_line(self.ctx, sid, item, packs=1)
        found = {r["id"]: r for r in self.c.get("/api/items", params={"q": "Synthetic", "meta": 1}).json()["items"]}
        lines = {l["item_id"]: l["item"] for l in sales.get(self.ctx, sid)["lines"]}
        for item, want in cases.items():
            self.assertEqual(self.c.get(f"/api/items/{item}/card").json()["pack_question"], want)
            self.assertEqual(self.c.get(f"/api/items/{item}").json()["pack_question"], want)
            self.assertEqual(found[item]["pack_question"], want)
            self.assertEqual(lines[item]["pack_question"], want)


BROWSER = r"""
const { chromium } = require("playwright");
(async () => {
  const [base, user, pw, syrup, sachet, tab, namesJson] = process.argv.slice(1);
  const names = JSON.parse(namesJson);
""" + LOGIN + r"""
  const cardButton = async (id) => {
    await p.evaluate(i => { location.hash = "#/items/" + i; }, id);
    await p.waitForFunction(n => document.querySelector("h1.ltr-name")?.textContent === n, names[id]);
    const b = p.locator("#cardPackFix");
    return (await b.count()) ? (await b.innerText()).trim() : null;
  };
  const cards = { syrup: await cardButton(syrup), sachet: await cardButton(sachet), tab: await cardButton(tab) };
  await cardButton(sachet);
  await p.locator("#cardPackFix").click();
  const dlg = p.locator("dialog[open]");
  await dlg.locator("input[name=pack]").waitFor();
  const question = (await dlg.locator("h2").innerText()).trim();
  const unitDefault = await dlg.locator("input[name=unit]").inputValue();
  await dlg.locator("input[name=pack]").fill("10");
  await p.waitForFunction(() => /العبوة هتتغير/.test(document.querySelector("dialog[open] [data-preview]")?.textContent || ""));
  await dlg.locator("input[name=reason]").fill("Fixture check");
  const saved = p.waitForResponse(r => r.url().includes("/pack-fix") && r.request().method() === "POST");
  await dlg.locator("input[name=reason]").press("Enter");
  const status = (await saved).status();
  console.log(JSON.stringify({cards, question, unitDefault, status}));
  await b.close();
})().catch(e => { console.error(e); process.exit(1); });
"""


@needs_browser
class PackQuestionBrowser(_Case):
    def test_card_button_follows_the_form(self):
        syrup = self.make("Synthetic Amber 120 ml syrup", form="")
        sachet = self.make("Synthetic Teal 3 gm 10 sachets", form="")
        tab = self.make("Synthetic Rose 20 tab")
        names = {i: catalog.get_item(self.db, self.ctx, i)["name_en"] for i in (syrup, sachet, tab)}
        result = run_node(self, BROWSER, "owner", OWNER_PW, syrup, sachet, tab, json.dumps(names))
        self.assertEqual(result["cards"], {"syrup": None, "sachet": "كام كيس في العلبة؟",
                                           "tab": "العلبة فيها كام شريط؟"}, result)
        self.assertEqual(result["status"], 200, result)
        self.assertEqual(result["question"], "كام كيس في العلبة؟", result)
        self.assertEqual(result["unitDefault"], "كيس", result)          # the unit the sachet box is sold by
        item = catalog.get_item(self.db, self.ctx, sachet)
        self.assertEqual((item["pack_size"], item["base_unit_name"]), (10, "كيس"), result)


if __name__ == "__main__":
    unittest.main()
