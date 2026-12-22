"""The count screen, in real Chromium: the first page of its list answers after the cashier moved on.

viewCountSession reads the count's own status with the first page of its list, the page it needs anyway, before it
draws anything (review closed-report P2-3). That read is an `await`, so its answer can land after the cashier has gone
to another count, back to the counts list, or to the login screen: the old answer would then draw the count it left
over the screen he is on, and the controls it drew target that count, so an entry typed there is recorded on a count
nobody is looking at.

Codex P2 on app.js: the view remembers the screen it was opened for before the request (`onThisScreen()`) and draws
nothing when that screen is no longer the one in front. The held answer writes nothing at all: no form, no list, no
row of the count it left, and no entry. The count the cashier moved to keeps its own screen and records its own entry
on its own session.

The third case is the one that changes an answer the screen already gave before this guard: a read that comes back
401 (the session ended while it was held) makes `api()` move the screen to the login screen, and the count screen was
drawn over it on the way.

Real Chromium, synthetic data only; no pharmacy's own names, amounts or quantities.
"""
import unittest
from pathlib import Path

from app.catalog import service as cat
from app.inventory.counting import Counting
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "app" / "web" / "app.js").read_text(encoding="utf-8")

# the cashier opens a count, its first page is held, and he moves to the second count: the held answer is released
# while the second count's screen is the one in front
MOVED = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, sid1, sid2, code2] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {};
  const posts = [];
  p.on('request', (r) => { if (r.method() === 'POST' && r.url().includes('/entries')) posts.push(r.url()); });
  let release = null;
  const gate = new Promise((r) => { release = r; });
  let held = null;
  await p.route('**/api/counts/*/items?*', async (route) => {
    if (!held && route.request().url().includes(sid1)) { held = route.request().url(); await gate; }
    return route.continue();
  });
  await p.goto(base + '/#/counts/' + sid1);
  for (let i = 0; i < 200 && !held; i++) await p.waitForTimeout(50);
  out.held = !!held;
  // the cashier goes to the second count while the first read is still held
  await p.evaluate((sid) => { location.hash = '#/counts/' + sid; }, sid2);
  await p.waitForSelector('#cntQ');
  await p.waitForFunction(() => { const el = document.querySelector('#cntProg'); return el && !el.hidden; });
  const look = async () => ({
    hash: await p.evaluate(() => location.hash),
    search: await p.locator('#cntQ').count(),
    rows: await p.locator('#cntList tr[data-ci]').count(),
    list: (await p.evaluate(() => document.querySelector('#cntList').innerText || '')).replace(/\s+/g, ' ').trim(),
    prog: await p.evaluate(() => document.querySelector('#cntProg').textContent),
  });
  out.before = await look();
  // every write to the screen from here is the held answer's: there must be none
  await p.evaluate(() => {
    window.__writes = 0;
    new MutationObserver((ms) => { window.__writes += ms.length; })
      .observe(document.querySelector('#app'), { childList: true, subtree: true, characterData: true, attributes: true });
  });
  release();
  await p.waitForTimeout(1200);
  out.writes = await p.evaluate(() => window.__writes);
  out.after = await look();
  out.posts_after_release = posts.length;
  // the count the cashier is on still works: its own item, its own save, its own session
  await p.locator('#cntQ').fill(code2);
  await p.keyboard.press('Enter');
  await p.waitForSelector('#cntQty');
  await p.locator('#cntQty').fill('3');
  const answered = p.waitForResponse((r) => r.url().includes('/entries') && r.request().method() === 'POST');
  await p.locator('#cntQty').press('Enter');
  out.save_status = (await answered).status();
  out.save_url = posts[posts.length - 1] || '';
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""

# the same held first page, but the cashier goes back to the counts list
LIST = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, sid1] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {};
  let release = null;
  const gate = new Promise((r) => { release = r; });
  let held = null;
  await p.route('**/api/counts/*/items?*', async (route) => {
    if (!held && route.request().url().includes(sid1)) { held = route.request().url(); await gate; }
    return route.continue();
  });
  await p.goto(base + '/#/counts/' + sid1);
  for (let i = 0; i < 200 && !held; i++) await p.waitForTimeout(50);
  out.held = !!held;
  await p.evaluate(() => { location.hash = '#/counts'; });
  await p.waitForSelector('#cntForm');
  // the list's own second read (today's suggested items) writes one line when it lands: it is not the held answer
  await p.waitForFunction(() => document.querySelector('#cntPick')?.textContent.trim());
  out.before = await p.evaluate(() => location.hash);
  await p.evaluate(() => {
    window.__writes = 0;
    new MutationObserver((ms) => { window.__writes += ms.length; })
      .observe(document.querySelector('#app'), { childList: true, subtree: true, characterData: true, attributes: true });
  });
  release();
  await p.waitForTimeout(1200);
  out.writes = await p.evaluate(() => window.__writes);
  out.after = {
    hash: await p.evaluate(() => location.hash),
    form: await p.locator('#cntForm').count(),
    count_screen: await p.locator('#cntQ').count(),
  };
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""

# the held first page comes back 401 (the session ended while it was held): the screen moves to the login screen, and
# the count screen must not be drawn over it
LOGIN_SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, sid1] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {};
  let release = null;
  const gate = new Promise((r) => { release = r; });
  let held = null;
  await p.route('**/api/counts/*/items?*', async (route) => {
    if (!held && route.request().url().includes(sid1)) {
      held = route.request().url(); await gate;
      return route.fulfill({ status: 401, contentType: 'application/json',
        body: JSON.stringify({ error: { message: 'انتهت الجلسة' } }) });
    }
    return route.continue();
  });
  await p.goto(base + '/#/counts/' + sid1);
  for (let i = 0; i < 200 && !held; i++) await p.waitForTimeout(50);
  out.held = !!held;
  // the count screen is the marker: its search box or its «إعادة المحاولة» button appeared at any point
  await p.evaluate(() => {
    window.__cntSeen = false;
    new MutationObserver(() => {
      if (document.querySelector('#cntQ') || document.querySelector('#cntRetry')) window.__cntSeen = true;
    }).observe(document.querySelector('#app'), { childList: true, subtree: true, characterData: true, attributes: true });
  });
  release();
  await p.waitForTimeout(2000);
  out.cnt_seen = await p.evaluate(() => window.__cntSeen);
  out.hash = await p.evaluate(() => location.hash);
  out.login = await p.locator('#loginForm').count();
  out.search = await p.locator('#cntQ').count();
  out.retry = await p.locator('#cntRetry').count();
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


class TwoCounts(APICase):
    """One pharmacy, one item per count, and two open counts: the cashier's first one and the one he moves to."""

    def setUp(self):
        super().setUp()
        self.cnt = Counting(self.db)
        self.it1 = cat.create_item(self.db, self.ctx, {"name_en": "First Count Item", "public_price": 1000})
        cat.add_barcode(self.db, self.ctx, self.it1, "6221043010397")
        self.it2 = cat.create_item(self.db, self.ctx, {"name_en": "Second Count Item", "public_price": 1000})
        cat.add_barcode(self.db, self.ctx, self.it2, "6221043010398")
        self.first = self.cnt.create(self.ctx, title="جرد أول", scope="items", item_ids=[self.it1])
        self.second = self.cnt.create(self.ctx, title="جرد ثان", scope="items", item_ids=[self.it2])

    def entries(self, sid):
        return [(r["item_id"], r["qty"]) for r in self.db.all(
            "SELECT item_id, qty FROM count_entries WHERE session_id=? AND superseded_by IS NULL", (sid,))]


@needs_browser
class TestTheReadThatAnsweredAfterTheMove(TwoCounts):
    def test_the_held_first_page_writes_nothing_and_records_nothing_on_the_count_it_left(self):
        out = run_node(self, MOVED, "owner", OWNER_PW, self.first, self.second, "6221043010398")
        self.assertTrue(out["held"], "the first page was not held: nothing was tested")
        # the answer landed while the second count was in front, and it wrote nothing at all
        self.assertEqual(out["writes"], 0, f"the held answer drew on the screen: {out['after']}")
        self.assertEqual(out["after"], out["before"], "the screen changed when the held answer landed")
        self.assertEqual(out["after"]["hash"], f"#/counts/{self.second}")
        self.assertEqual(out["after"]["rows"], 1)
        self.assertIn("SECOND COUNT ITEM", out["after"]["list"].upper())
        self.assertNotIn("FIRST COUNT ITEM", out["after"]["list"].upper())
        self.assertEqual(out["posts_after_release"], 0, "an entry was sent for a count nobody was looking at")
        # the count he moved to still works, and its entry lands on its own session
        self.assertEqual(out["save_status"], 200)
        self.assertIn(f"/api/counts/{self.second}/entries", out["save_url"])
        self.assertEqual(self.entries(self.first), [], "the count the cashier left was written to")
        self.assertEqual(self.entries(self.second), [(self.it2, 3)])

    def test_the_held_first_page_writes_nothing_after_the_cashier_went_back_to_the_list(self):
        out = run_node(self, LIST, "owner", OWNER_PW, self.first)
        self.assertTrue(out["held"], "the first page was not held: nothing was tested")
        self.assertEqual(out["writes"], 0, f"the held answer drew over the counts list: {out['after']}")
        self.assertEqual(out["after"]["hash"], "#/counts")
        self.assertEqual(out["after"]["form"], 1, "the counts list was replaced")
        self.assertEqual(out["after"]["count_screen"], 0, "a count's screen was drawn over the list")

    def test_a_first_page_that_answers_401_draws_no_count_screen_over_the_login_screen(self):
        out = run_node(self, LOGIN_SCRIPT, "owner", OWNER_PW, self.first)
        self.assertTrue(out["held"], "the first page was not held: nothing was tested")
        self.assertEqual(out["hash"], "#/login")
        self.assertEqual(out["login"], 1, "the login screen was not drawn")
        self.assertFalse(out["cnt_seen"], "the count screen was drawn over the login screen")
        self.assertEqual(out["search"], 0)
        self.assertEqual(out["retry"], 0)


class TestTheGuardIsWrittenWhereItIsNeeded(unittest.TestCase):
    """The owner's words: `current = onThisScreen()` before the request, and a return on `!current()` before any
    drawing. The browser cases above cannot tell this apart from `api()`'s own drop of a late GET answer, so the
    shape of the guard is checked here as well."""

    def test_the_view_remembers_its_screen_before_the_read_and_checks_it_before_it_draws(self):
        start = JS.index("async function viewCountSession(")
        rest = JS[start:]
        ends = [i for i in (rest.find("\nfunction "), rest.find("\nasync function ")) if i > 0]
        body = rest[:min(ends)]
        self.assertEqual([n for n in ("const current = onThisScreen();", "/items?offset=0&limit=${COUNT_PAGE}",
                                       "if (!current()) return;", "app.innerHTML") if n not in body], [],
                         "viewCountSession no longer carries the guard's own lines")
        capture = body.index("const current = onThisScreen();")
        request = body.index("/items?offset=0&limit=${COUNT_PAGE}")
        guard = body.index("if (!current()) return;")
        draw = body.index("app.innerHTML")
        self.assertLess(capture, request, "the screen is remembered after the read, not before it")
        self.assertLess(request, guard, "the check is not after the read it guards")
        self.assertLess(guard, draw, "the answer draws the screen before it checks that the screen is still in front")


if __name__ == "__main__":
    unittest.main()
