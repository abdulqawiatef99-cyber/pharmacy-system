"""Count screen: the typed line comes back after a first read that failed (Codex P2 on PR 731 v4, 09/12/2026).

The screen reads the count's own status with the first page of its list before it draws anything (review
closed-report P2-3), and it draws the entry form only for a count known to be open. When the cashier comes back to an
open count through the top menu, the item he picked, the quantity, the place and the lot he typed are in the screen's
memory. A first read that failed drew no form, and the memory was taken and dropped on the way, so the draw that
answered (the automatic one, or the press on «إعادة المحاولة») came back with an empty panel and the typed line gone.

The memory is taken only by a draw that knows the count is open: both ways out of a failed read put the line back, and
the draw that takes it clears it once, so a visit that did not come back through the menu starts empty.

Real Chromium, synthetic data only; no pharmacy's own names, amounts or quantities.
"""
import unittest
from pathlib import Path

from app.catalog import service as cat
from app.inventory.counting import Counting
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

APP_JS = Path(__file__).resolve().parents[1] / "app" / "web" / "app.js"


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
  const look = async () => ({
    hash: await p.evaluate(() => location.hash),
    item: await p.locator('#cntItem b').innerText({ timeout: 800 }).catch(() => null),
    panels: await p.locator('#cntItem b').count(),
    qty: await p.locator('#cntQty').inputValue({ timeout: 800 }).catch(() => null),
    qtyP: await p.locator('#cntQtyP').inputValue({ timeout: 800 }).catch(() => null),
    loc: await p.locator('#cntLoc').inputValue({ timeout: 800 }).catch(() => null),
    batch: await p.locator('#cntBatch').inputValue({ timeout: 800 }).catch(() => null),
    exp: await p.locator('#cntExp').inputValue({ timeout: 800 }).catch(() => null),
    form: await p.locator('#cntQ').count(),
    retry: await p.locator('#cntRetry').count(),
  });
  // the cashier opens the count, picks a row from its list, and types a place, a lot, an expiry and a quantity on it
  await p.goto(base + '/#/counts/' + cid);
  await p.waitForFunction(() => document.querySelectorAll('#cntList tr[data-ci]').length > 0);
  await p.locator('#cntList tr[data-ci]').nth(1).click();
  await p.waitForSelector('#cntQty');
  await p.locator('#cntFound').click();
  await p.locator('#cntBatch').fill('B77');
  await p.locator('#cntExp').fill('1128');
  await p.locator('#cntQtyP').fill('2');
  await p.locator('#cntQty').fill('7');
  await p.locator('#cntLoc').fill('R3');
  out.before = await look();
  // he leaves the screen and comes back to the open count through the top menu, with that line in the memory
  await menu('customers');
  await p.waitForSelector('#cuQ');
  // the count's first read fails: once, so the screen's own second read answers, or twice so «إعادة المحاولة» is the
  // only way out of it
  const fail = mode === 'retry' ? 2 : 1;
  let failed = 0;
  await p.route('**/api/counts/*/items?*', async (route) => {
    if (failed < fail) {
      failed++;
      return route.fulfill({ status: 503, contentType: 'application/json',
        body: JSON.stringify({ error: { code: 'server_busy', message: 'الخادم مشغول، جرّب تاني' } }) });
    }
    return route.continue();
  });
  await menu('counts');
  await p.waitForFunction((h) => location.hash === h, '#/counts/' + cid, { timeout: 5000 }).catch(() => {});
  if (mode === 'retry') {
    await p.waitForSelector('#cntRetry', { timeout: 5000 });
    out.failedRead = await look();          // no form on a count whose state is unknown, and the read offered again
    await p.locator('#cntRetry').click();
  }
  await p.waitForSelector('#cntQ', { timeout: 8000 });
  // the restored line is the item panel and its boxes, which only a restore draws on an open count
  await p.waitForSelector('#cntQty', { timeout: 4000 }).catch(() => {});
  await p.waitForTimeout(300);
  out.after = await look();
  out.failed = failed;
  out.posts = posts.length;
  // the memory is used once: a visit that did not come back through the menu starts with an empty panel
  await menu('customers');
  await p.waitForSelector('#cuQ');
  await p.evaluate((h) => { location.hash = h; }, '#/counts/' + cid);
  await p.waitForSelector('#cntQ', { timeout: 5000 });
  await p.waitForTimeout(600);
  out.plain = await look();
  out.postsAfter = posts.length;
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


class CountRestoreAfterFailedReadCase(APICase):
    def setUp(self):
        super().setUp()
        self.http_login()

    def count_of(self, n=3, place="A1"):
        """A count over `n` items in one place, named so the list's order is the names' order."""
        ids = [cat.create_item(self.db, self.ctx, {"name_en": f"Restore Fail {i:04d} 30 tab", "pack_size": 2,
                                                   "public_price": 2500, "location": place}) for i in range(n)]
        return Counting(self.db).create(self.ctx, title="جرد رف", scope="items", item_ids=ids), ids

    def assertTheLineCameBack(self, out):
        before, after = out["before"], out["after"]
        self.assertTrue(before["item"], "the item was not on the screen before he left")
        self.assertEqual(after["hash"], before["hash"])
        self.assertEqual(after["panels"], 1, "the item panel did not come back, or came back twice")
        self.assertEqual(after["item"], before["item"], "the item picked from the list did not come back")
        self.assertEqual(after["qty"], "7", "the quantity typed in the unit box did not come back")
        self.assertEqual(after["qtyP"], "2", "the quantity typed in the pack box did not come back")
        self.assertEqual(after["loc"], "R3", "the place typed for the item did not come back")
        self.assertEqual(after["batch"], "B77", "the lot typed for the item did not come back")
        self.assertEqual(after["exp"], "1128", "the expiry typed for the item did not come back")
        self.assertEqual(after["form"], 1, "the entry form is not on the screen")
        self.assertEqual(after["retry"], 0, "the screen still offers the read again after it answered")
        self.assertEqual(out["posts"], 0, "coming back to the screen saved an entry by itself")
        # used once: the same line is not handed to a visit that did not come back through the menu
        self.assertEqual(out["plain"]["panels"], 0, "the saved line was restored again on an unrelated visit")
        self.assertEqual(out["postsAfter"], 0, "an entry was saved by itself")


@needs_browser
class TestTheAutomaticRedrawPutsTheLineBack(CountRestoreAfterFailedReadCase):
    def test_the_item_place_lot_and_quantity_come_back(self):
        sid, _ = self.count_of()
        out = run_node(self, SCRIPT, "owner", OWNER_PW, "auto", sid)
        self.assertEqual(out["failed"], 1, "the first read of the count's list did not fail")
        self.assertTheLineCameBack(out)


@needs_browser
class TestTheRetryPressPutsTheLineBack(CountRestoreAfterFailedReadCase):
    def test_the_item_place_lot_and_quantity_come_back(self):
        sid, _ = self.count_of()
        out = run_node(self, SCRIPT, "owner", OWNER_PW, "retry", sid)
        self.assertEqual(out["failed"], 2, "the read and the screen's own second read did not both fail")
        # the guard of v4 stays: a count whose state could not be read draws no form, and offers the read again
        self.assertEqual(out["failedRead"]["form"], 0, "an entry form was drawn while the count's state was unknown")
        self.assertEqual(out["failedRead"]["retry"], 1, "the failed read did not offer «إعادة المحاولة»")
        self.assertTheLineCameBack(out)


class TestTheMemoryIsTakenOnlyWhenTheCountIsOpen(unittest.TestCase):
    """The browser tests above run where a browser exists; this holds the guard itself on every run."""

    def test_a_screen_that_draws_no_form_takes_no_saved_state(self):
        js = APP_JS.read_text(encoding="utf-8")
        at = js.index('screenRestoreFor("counts"')
        line = js[js.rindex("\n", 0, at) + 1:js.index("\n", at)]
        self.assertRegex(line, r'const restore = entry \? screenRestoreFor\("counts"',
                         "the saved state is taken only by a draw that knows the count is open: a first read that "
                         "failed draws no form, so taking it there threw the typed line away")
