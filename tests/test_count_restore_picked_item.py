"""Count screen (ب), review P2 on PR 716 (08/12/2026):

An item picked from the count's own list, or by «التالي الذي لم يُجرَد بعد», did not come back when the cashier
left the screen and came back through the top menu before saving: the item panel was empty and the quantity typed
for it was gone. The screen came back by re-running the search box, and that box is empty in both of those ways of
picking, so the item was never found again. The search box keeps working as it did; the item's own id brings it
back whichever way it was picked.

The browser tests are the owner's own steps on a real Chromium: pick, type, leave, come back. Synthetic data only.
"""
import unittest
from pathlib import Path

from app.catalog import service as cat
from app.inventory.counting import Counting
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase, H

APP_JS = Path(__file__).resolve().parents[1] / "app" / "web" / "app.js"


class CountRestoreCase(APICase):
    def setUp(self):
        super().setUp()
        self.http_login()

    def count_of(self, n=3, place="A1"):
        """A count over `n` items in one place, named so the list's order is the names' order."""
        ids = [cat.create_item(self.db, self.ctx, {"name_en": f"Restore {i:04d} 30 tab", "pack_size": 2,
                                                   "public_price": 2500, "location": place}) for i in range(n)]
        return Counting(self.db).create(self.ctx, title="جرد رف", scope="items", item_ids=ids), ids

    def call_entry(self, sid, item):
        r = self.c.post(f"/api/counts/{sid}/entries", json={"item_id": item, "qty": 1}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)


SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, mode, cid] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {};
  const posts = [];
  p.on('request', (r) => { if (r.method() === 'POST' && r.url().includes('/entries')) posts.push(r.url()); });
  p.on('dialog', (d) => d.accept());
  await p.evaluate(async () => {
    const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 }));
  });
  const menu = async (nav) => {
    const a = p.locator(`a[data-nav="${nav}"]`);
    if (!(await a.isVisible())) await p.locator('#navMore summary').click();
    await a.click();
    await p.waitForTimeout(250);
  };
  const backTo = async (hash) => {
    await p.waitForFunction((h) => location.hash === h, hash, { timeout: 4000 }).catch(() => {});
    await p.waitForTimeout(400);
    return p.evaluate(() => location.hash);
  };
  await p.goto(base + '/#/counts/' + cid);
  await p.waitForFunction(() => document.querySelectorAll('#cntList tr[data-ci]').length > 0);
  if (mode === 'list') await p.locator('#cntList tr[data-ci]').nth(20).click();
  if (mode === 'next') {
    await p.waitForSelector('#cntNext', { state: 'visible' });
    await p.locator('#cntNext').click();
  }
  await p.waitForSelector('#cntQty');
  await p.locator('#cntQty').fill('7');
  out.itemBefore = (await p.locator('#cntItem b').innerText()).trim();
  await menu('customers');
  await p.waitForSelector('#cuQ');
  await menu('counts');
  out.hash = await backTo('#/counts/' + cid);
  out.qty = await p.locator('#cntQty').inputValue({ timeout: 3000 }).catch(() => null);
  out.item = await p.locator('#cntItem b').innerText({ timeout: 3000 }).catch(() => null);
  out.posts = posts.length;
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestAnItemPickedFromTheCountsList(CountRestoreCase):
    def test_the_picked_row_and_its_quantity_come_back(self):
        sid, _ = self.count_of(30)
        out = run_node(self, SCRIPT, "owner", OWNER_PW, "list", sid)
        self.assertEqual(out["itemBefore"], "RESTORE 0020 30 TAB")     # a row past the first search results
        self.assertEqual(out["hash"], f"#/counts/{sid}")               # the top menu brought the count back
        self.assertEqual(out["item"], out["itemBefore"], "the item picked from the list did not come back")
        self.assertEqual(out["qty"], "7", "the quantity typed for the item did not come back")
        self.assertEqual(out["posts"], 0, "coming back to the screen saved an entry by itself")


@needs_browser
class TestAnItemPickedByTheNextButton(CountRestoreCase):
    def test_the_item_next_chose_and_its_quantity_come_back(self):
        sid, ids = self.count_of(30)
        for i in ids[:20]:
            self.call_entry(sid, i)
        out = run_node(self, SCRIPT, "owner", OWNER_PW, "next", sid)
        self.assertEqual(out["itemBefore"], "RESTORE 0020 30 TAB")     # the first item not counted yet
        self.assertEqual(out["hash"], f"#/counts/{sid}")
        self.assertEqual(out["item"], out["itemBefore"], "the item «التالي» chose did not come back")
        self.assertEqual(out["qty"], "7", "the quantity typed for it did not come back")
        self.assertEqual(out["posts"], 0, "coming back to the screen saved an entry by itself")


class TestTheRestorePath(unittest.TestCase):
    """The screen test above runs where a browser exists; this one holds the path itself on every run."""

    def test_the_saved_item_comes_back_by_its_id_not_by_the_search_box(self):
        js = APP_JS.read_text(encoding="utf-8")
        block = js[js.index("const applyCount = async (saved) => {"):]
        block = block[:block.index("applyCount(restore?.state);")]
        self.assertIn("saved.item_id", block)
        self.assertIn("/api/items/${encodeURIComponent(saved.item_id)}`", block,
                      "the item is looked up by its own id, so a row or «التالي» pick comes back too")
