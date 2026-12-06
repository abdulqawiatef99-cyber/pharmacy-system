"""The stocktake screen keeps a «ملوش رصيد» line: its batch and its expiry come back with the quantity.

A line entered through «ملوش رصيد؟ سجّله بتشغيلة» is a lot the shelf has and the books do not. The screen's
memory kept the item, the quantity and the location but not that mode, the batch or the expiry, so the line
came back as a bare quantity and, saved again from the restored screen, was recorded without its lot.

Manager's report, night sprint 06/12/2026 (Codex P2 on the stocktake screen). Synthetic data only.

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
  const [base, user, pw, mode, cid, itemName] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {};
  const bodies = [];                      // what the screen posts to the count, not what the server does with it
  p.on('request', (r) => { if (r.method() === 'POST' && r.url().includes('/entries')) bodies.push(r.postData()); });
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
    await p.waitForTimeout(350);
    return p.evaluate(() => location.hash);
  };

  await open('#/counts/' + cid);
  await sel('#cntQ');
  await p.locator('#cntQ').fill(itemName);
  await p.locator('#cntQ').press('Enter');
  await sel('#cntQty');
  await p.locator('#cntQty').fill('4');
  await p.locator('#cntFound').click();                  // «ملوش رصيد؟ سجّله بتشغيلة»
  await sel('#cntFoundBox:not([hidden])');
  await p.locator('#cntBatch').fill('B9X');
  await p.locator('#cntExp').fill('1128');
  out.postsBefore = bodies.length;
  await menu('customers');
  await sel('#cuQ');
  await menu('counts');
  out.hash = await backTo('#/counts/' + cid);
  out.item = await p.locator('#cntItem b').innerText({ timeout: 3000 }).catch(() => null);
  out.qty = await val('#cntQty');
  out.batch = await val('#cntBatch');
  out.exp = await val('#cntExp');
  out.foundOpen = await p.evaluate(() => { const b = document.querySelector('#cntFoundBox'); return !!b && !b.hidden; });
  out.addDisabled = await p.evaluate(() => !!document.querySelector('#cntAdd') && document.querySelector('#cntAdd').disabled);
  out.postsAfter = bodies.length;
  if (mode === 'save_after') {
    const resp = p.waitForResponse((r) => r.url().includes('/entries'), { timeout: 8000 }).catch(() => null);
    await p.locator('#cntSave').click();
    await resp;
    await p.waitForTimeout(500);
    out.saved = bodies.length > out.postsAfter ? JSON.parse(bodies[bodies.length - 1]) : null;
  }
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


class Base(APICase):
    def setUp(self):
        super().setUp()
        self.http_login()
        self.item = cat.create_item(self.db, self.ctx, {"name_en": "Stockamol 500mg tab", "pack_size": 1,
                                                        "public_price": 4000})
        r = self.c.post("/api/counts", json={"title": "جرد الرف", "scope": "items", "item_ids": [self.item]}, headers=H)
        self.assertEqual(r.status_code, 201, r.text)
        self.count = r.json()["id"]

    def run_screen(self, mode):
        return run_node(self, SCRIPT, "owner", OWNER_PW, mode, self.count, "Stockamol")


@needs_browser
class TheFoundLine(Base):
    def test_the_found_line_keeps_its_batch_and_its_expiry(self):
        out = self.run_screen("restore")
        self.assertEqual(out["hash"], f"#/counts/{self.count}", "the top menu opened the count list instead of the count")
        self.assertIn("STOCKAMOL", (out["item"] or "").upper(), "the item that was chosen did not come back")
        self.assertEqual(out["qty"], "4", "the quantity still in the box did not come back")
        self.assertEqual(out["batch"], "B9X", "the batch of a «ملوش رصيد» line did not come back")
        self.assertEqual(out["exp"], "1128", "the expiry of a «ملوش رصيد» line did not come back")
        self.assertTrue(out["foundOpen"], "the «ملوش رصيد» box came back closed, so the line reads as a plain quantity")
        self.assertTrue(out["addDisabled"], "«إضافة على السابق» was usable again on a lot line")
        self.assertEqual(out["postsAfter"], out["postsBefore"], "coming back saved a quantity nobody saved")

    def test_saving_the_line_after_coming_back_still_records_its_lot(self):
        out = self.run_screen("save_after")
        self.assertEqual(out["batch"], "B9X", "the batch of a «ملوش رصيد» line did not come back")
        saved = out["saved"] or {}
        self.assertEqual(saved.get("batch_no"), "B9X",
                         "saving the restored line sent no batch: " + json.dumps(saved, ensure_ascii=False))
        self.assertEqual(saved.get("expiry"), "1128",
                         "saving the restored line sent no expiry: " + json.dumps(saved, ensure_ascii=False))
        self.assertEqual(saved.get("mode"), "set", "a lot line was saved as an addition")


if __name__ == "__main__":
    unittest.main()
