"""The purchase screen's memory keeps the item it is showing, not the one before it.

The quick-add picker is one model per screen: the item chosen, its boxes and the text in the search box. The
memory read the item id from the picker it captured when the screen was drawn and the boxes from whatever was
on the screen when it was left, so after adding one item and choosing another the id was the first item's and
the name and numbers were the second's. On the way back that saved line belongs to neither.

Owner's report, night sprint 06/12/2026 (app.js:2928). Synthetic data only.

Both tests are red on mgr/batch10-2026-12-06 (0af8664b).
"""
import json
import unittest

from app.catalog import service as cat
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase, H

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, mode, iid, first, second] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {};
  p.on('dialog', (d) => d.accept());
  await p.evaluate(async () => {
    const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 }));
  });
  const open = (hash) => p.goto(base + '/' + hash);
  const menu = async (nav) => {
    const a = p.locator(`a[data-nav="${nav}"]`);
    if (!(await a.isVisible())) await p.locator('#navMore summary').click();
    await a.click();
    await p.waitForTimeout(250);
  };
  const sel = (s) => p.waitForSelector(s, { timeout: 5000 }).catch(() => null);
  const val = (s) => p.locator(s).inputValue({ timeout: 3000 }).catch(() => null);
  const backTo = async (hash) => {
    await p.waitForFunction((h) => location.hash === h, hash, { timeout: 4000 }).catch(() => {});
    await p.waitForTimeout(400);
    return p.evaluate(() => location.hash);
  };
  const get = (path) => p.evaluate((u) => fetch(u).then((x) => x.json()), path);
  const pickItem = async (name) => {
    await p.locator('#qaQ').fill(name);
    await sel('#qaRes [data-qa]');
    await p.locator('#qaRes [data-qa]').first().click();
    await sel('#qaQty');
  };

  await open('#/purchases/' + iid);
  await sel('#qaQ');
  await pickItem(first);
  await p.locator('#qaQty').fill('3');
  await p.locator('#qaDisc').fill('0');                  // the box a line cannot do without
  await p.locator('#qaAdd').click();                     // the first item goes on the invoice and the screen redraws
  await p.waitForTimeout(900);
  out.linesAfterFirst = (await get('/api/purchases/' + iid)).lines.length;
  await pickItem(second);                                // a second item is chosen and not added
  await p.locator('#qaQty').fill('5');
  await p.locator('#qaDisc').fill('0');
  out.qtyBefore = await val('#qaQty');
  out.searchBefore = await val('#qaQ');
  await menu('customers');
  await sel('#cuQ');
  out.memory = await p.evaluate(() => {
    const k = Object.keys(localStorage).find((x) => x.startsWith('screen:') && x.endsWith(':purchases'));
    if (!k) return null;
    const m = JSON.parse(localStorage.getItem(k));
    return { hash: m.hash, qa: m.state && m.state.qa };
  });
  await menu('purchases');
  out.hash = await backTo('#/purchases/' + iid);
  out.qtyAfter = await val('#qaQty');
  out.searchAfter = await val('#qaQ');
  out.picked = await p.locator('#qaPicked').innerText({ timeout: 3000 }).catch(() => null);
  if (mode === 'add_after') {
    const resp = p.waitForResponse((r) => r.request().method() === 'POST' && r.url().includes('/lines'), { timeout: 8000 }).catch(() => null);
    await p.locator('#qaAdd').click();
    await resp;
    await p.waitForTimeout(800);
    const cur = await get('/api/purchases/' + iid);
    out.linesAfter = cur.lines.length;
    out.last = cur.lines[cur.lines.length - 1];
  }
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


class Base(APICase):
    def setUp(self):
        super().setUp()
        self.http_login()
        self.sup = cat.create_supplier(self.db, self.ctx, name="مورد تجربة")
        self.alpha = cat.create_item(self.db, self.ctx, {"name_en": "Alphamol 500mg tab", "pack_size": 1,
                                                         "public_price": 4000})
        self.beta = cat.create_item(self.db, self.ctx, {"name_en": "Betamol 200mg tab", "pack_size": 1,
                                                        "public_price": 3000})
        r = self.c.post("/api/purchases", json={"supplier_id": self.sup, "invoice_no": "PM-1"}, headers=H)
        self.assertEqual(r.status_code, 201, r.text)
        self.inv = r.json()["invoice"]

    def run_screen(self, mode):
        return run_node(self, SCRIPT, "owner", OWNER_PW, mode, self.inv["id"], "Alphamol", "Betamol")


@needs_browser
class ThePurchaseScreenMemory(Base):
    def test_the_memory_keeps_the_item_it_is_showing(self):
        out = self.run_screen("restore")
        self.assertEqual(out["linesAfterFirst"], 1, "the first item did not go on the invoice")
        mem = (out["memory"] or {}).get("qa") or {}
        self.assertEqual(mem.get("item_id"), self.beta,
                         "the memory kept another item's id: " + json.dumps(out["memory"], ensure_ascii=False))
        self.assertIn("BETAMOL", (mem.get("search") or "").upper(), "the memory kept another item's name")
        self.assertEqual((mem.get("fields") or {}).get("qaQty"), "5", "the memory kept another item's numbers")

    def test_adding_after_coming_back_adds_the_item_on_the_screen(self):
        out = self.run_screen("add_after")
        self.assertEqual(out["hash"], f"#/purchases/{self.inv['id']}", "the invoice did not come back")
        self.assertIn("BETAMOL", (out["searchAfter"] or "").upper(),
                      "the item on the screen after coming back is not the one that was chosen: " + str(out["searchAfter"]))
        self.assertEqual(out["linesAfter"], 2, "the line was not added from the restored screen")
        self.assertEqual(out["last"]["item_id"], self.beta,
                         f"the line added is item {out['last']['item_id']} instead of the one on the screen")
        self.assertEqual(str(out["last"]["qty"]), "5", "the line was added with another quantity")


if __name__ == "__main__":
    unittest.main()
