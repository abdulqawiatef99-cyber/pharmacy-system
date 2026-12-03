"""Review h8 (h-ux item 8): correcting the pack size is one in-page form, not three browser prompt() windows and a
long confirm(). The form has the count, the unit name (pack-size-1 question) and the reason, shows what will change
inside it, Enter submits and Esc cancels; the server call and its checks stay the same."""
import json
from decimal import Decimal

from app.catalog import service as catalog
from app.inventory import service as inventory
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

BROWSER = r"""
const { chromium } = require("playwright");
(async () => {
  const [base, user, pw, tab, other, boxed, namesJson] = process.argv.slice(1);
  const names = JSON.parse(namesJson);
""" + LOGIN + r"""
  await p.addInitScript(() => {
    window.__native = [];
    for (const k of ["prompt", "confirm", "alert"]) window[k] = (...a) => { window.__native.push([k, ...a]); return null; };
  });
  await p.reload();
  const browserDialogs = [];
  p.on("dialog", async (d) => { browserDialogs.push([d.type(), d.message()]); await d.dismiss(); });
  const posts = [];
  p.on("request", (r) => { if (r.url().includes("/pack-fix") && r.method() === "POST") posts.push(r.url()); });
  const open = async (id) => {
    await p.evaluate(i => { location.hash = "#/items/" + i; }, id);
    await p.waitForFunction(n => document.querySelector("h1.ltr-name")?.textContent === n, names[id]);
    await p.locator("#cardPackFix").click();
    await p.waitForSelector("dialog[open] form input[name=pack]");
  };
  // Esc cancels: nothing is sent
  await open(other);
  await p.keyboard.press("Escape");
  await p.waitForFunction(() => !document.querySelector("dialog[open]"));
  const postsAfterEsc = posts.length;
  // fill the one form and press Enter
  await open(tab);
  const dlg = p.locator("dialog[open]");
  const title = (await dlg.locator("h2").innerText()).trim();
  const unitDefault = await dlg.locator("input[name=unit]").inputValue();
  await dlg.locator("input[name=pack]").fill("20");
  await p.waitForFunction(() => /العبوة هتتغير من 1 لـ 20/.test(document.querySelector("dialog[open] [data-preview]")?.textContent || ""));
  const preview = await dlg.locator("[data-preview]").innerText();
  await dlg.locator("input[name=reason]").fill("Fixture check");
  const saved = p.waitForResponse(r => r.url().includes("/pack-fix") && r.request().method() === "POST");
  await dlg.locator("input[name=reason]").press("Enter");
  const status = (await saved).status();
  await p.waitForFunction(() => !document.querySelector("dialog[open]"));
  // an item already sold by the unit (pack 6 → 12) from its edit screen: no unit field, same form
  await p.evaluate(i => { location.hash = "#/items/" + i + "/edit"; }, boxed);
  await p.locator("#packFixBtn").click();
  await p.waitForSelector("dialog[open] form input[name=pack]");
  const hasUnit = await p.locator("dialog[open] input[name=unit]").count();
  await p.locator("dialog[open] input[name=pack]").fill("12");
  await p.locator("dialog[open] input[name=pack]").press("Enter");     // the first Enter shows what will change
  await p.waitForFunction(() => /العبوة هتتغير من 6 لـ 12/.test(document.querySelector("dialog[open] [data-preview]")?.textContent || ""));
  const saved2 = p.waitForResponse(r => r.url().includes("/pack-fix") && r.request().method() === "POST");
  await p.locator("dialog[open] input[name=pack]").press("Enter");
  const status2 = (await saved2).status();
  const native = await p.evaluate(() => window.__native);
  console.log(JSON.stringify({ title, unitDefault, preview, status, postsAfterEsc, hasUnit, status2, native, browserDialogs }));
  await b.close();
})().catch(e => { console.error(e); process.exit(1); });
"""


@needs_browser
class PackFixForm(APICase):
    def setUp(self):
        super().setUp()
        self.http_login()

    def make(self, name, pack=1):
        item = catalog.create_item(self.db, self.ctx, {"name_en": name, "pack_size": pack, "public_price": 1000})
        with self.db.transaction():
            inventory.post_movement(self.db, self.ctx, item_id=item, qty_delta=3, movement_type="opening",
                                    unit_cost=Decimal("5"))
        return item

    def test_one_form_saves_the_pack_without_browser_prompts(self):
        tab = self.make("Synthetic Rose 20 tab")
        other = self.make("Synthetic Sage 30 caps")
        boxed = self.make("Synthetic Fern 12 tab", pack=6)
        names = {i: catalog.get_item(self.db, self.ctx, i)["name_en"] for i in (tab, other)}
        r = run_node(self, BROWSER, "owner", OWNER_PW, tab, other, boxed, json.dumps(names))
        self.assertEqual(r["native"], [], r)               # no window.prompt / confirm / alert
        self.assertEqual(r["browserDialogs"], [], r)
        self.assertEqual(r["postsAfterEsc"], 0, r)          # Esc cancelled without saving
        self.assertEqual(r["title"], "العلبة فيها كام شريط؟", r)
        self.assertEqual(r["unitDefault"], "شريط", r)
        self.assertIn("فواتير البيع اللي قبل التصحيح", r["preview"])   # the confirmation text is inside the form
        self.assertEqual(r["status"], 200, r)
        item = catalog.get_item(self.db, self.ctx, tab)
        self.assertEqual((item["pack_size"], item["base_unit_name"]), (20, "شريط"))
        self.assertEqual(catalog.get_item(self.db, self.ctx, other)["pack_size"], 1)
        self.assertEqual((r["hasUnit"], r["status2"]), (0, 200), r)
        self.assertEqual(catalog.get_item(self.db, self.ctx, boxed)["pack_size"], 12)


if __name__ == "__main__":
    import unittest
    unittest.main()
