"""Night 05/12 (د): a screen comes back the way it was left, and only when the server still agrees.

The top menu brings back the last draft purchase invoice and the last open count, with the scroll, the quick-add
text and the numbers still as typed; everything the server owns is read again, nothing is added to the invoice,
no count quantity is saved, and the variances box never comes back filled. A back link to the list clears that
memory. Synthetic data only.

Section 5 of the spec: tests 3 and 9 pass on the base by design (regression guards, they say so in their
docstrings). The rest are red on 4d8a72d.
"""
import json
import shutil
import subprocess
import unittest
from decimal import Decimal
from pathlib import Path

from app.catalog import service as cat
from app.core import people
from app.inventory import service as inv
from app.sales.service import Sales
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase, H

APP_JS = Path(__file__).resolve().parents[1] / "app" / "web" / "app.js"
PW2 = "Helper-Pass-2026"


# ------------------------------------------------------------------ 1. the memory itself, under node
HARNESS = r"""
const fs = require("fs");
const js = fs.readFileSync(process.argv[1], "utf8");
function cut(a, b) {
  const i = js.indexOf(a);
  if (i < 0) throw new Error("marker not found: " + a);
  const j = js.indexOf(b, i);
  if (j < 0) throw new Error("end marker not found: " + b);
  return js.slice(i, j);
}
const src = cut("const SCREEN_TTL = ", "let SCREEN_CAPTURE");
const store = new Map();
const localStorage = {
  getItem: (k) => (store.has(k) ? store.get(k) : null),
  setItem: (k, v) => store.set(k, String(v)),
  removeItem: (k) => store.delete(k),
  keys: () => [...store.keys()],
};
let NOW = 1700000000000;
Date.now = () => NOW;
const makeMem = (uid) => new Function("ME", "localStorage", src + "\nreturn screenMemory;")({ user: { id: uid } }, localStorage);
const out = {};
const a = makeMem("u1"), b = makeMem("u2");
out.saved = a.write("customers", "#/customers", { q: "عميل", only: "debt" });
out.keys = localStorage.keys();
out.a_read = a.read("customers");
out.b_read = b.read("customers");                       // another person on the same PC sees nothing
NOW += 12 * 60 * 60 * 1000 - 1000;
out.before_expiry = a.read("customers");
NOW += 2000;
out.after_expiry = a.read("customers");
out.keys_after_expiry = localStorage.keys();
a.write("purchases", "#/purchases/x1", { invoiceId: "x1" });
a.clearAll();                                           // logout
out.after_logout = { purchases: a.read("purchases"), customers: a.read("customers"), keys: localStorage.keys() };
out.unknown_kind_kept_apart = (() => { a.write("counts", "#/counts/c1", {}); return a.read("counts") && a.read("customers"); })();
process.stdout.write(JSON.stringify(out));
"""


def run_harness():
    node = shutil.which("node")
    if not node:
        raise unittest.SkipTest("node is not installed")
    out = subprocess.run([node, "-e", HARNESS, str(APP_JS)], capture_output=True, text=True, timeout=60)
    if out.returncode != 0:
        raise AssertionError(out.stderr[-2000:])
    return json.loads(out.stdout)


class TheScreenMemoryItself(unittest.TestCase):
    def test_it_keeps_one_screen_per_person_with_an_expiry_and_goes_on_logout(self):
        got = run_harness()
        self.assertEqual(got["saved"]["hash"], "#/customers")
        self.assertEqual(got["keys"], ["screen:u1:customers"], "the memory is not kept per person: " + str(got["keys"]))
        self.assertEqual(got["a_read"]["state"], {"q": "عميل", "only": "debt"}, "the state did not come back")
        self.assertIsNone(got["b_read"], "another person on the same PC read the first person's screen")
        self.assertIsNotNone(got["before_expiry"], "the memory expired before twelve hours")
        self.assertIsNone(got["after_expiry"], "a screen older than twelve hours still came back")
        self.assertEqual(got["keys_after_expiry"], [], "the expired memory was left in the browser")
        self.assertIsNone(got["after_logout"]["purchases"], "a logout left the purchase screen behind")
        self.assertIsNone(got["after_logout"]["customers"], "a logout left the customer list behind")
        self.assertEqual(got["after_logout"]["keys"], [], "a logout left memories in the browser")
        self.assertIsNone(got["unknown_kind_kept_apart"], "one screen's memory was read as another's")


# ------------------------------------------------------------------ 2..10. the screens, in Chromium
SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, mode, iid, cid, itemName, other, user2, pw2] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {};
  const reqs = [];
  p.on('request', (r) => reqs.push({ m: r.method(), u: r.url().replace(base, '') }));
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
  const get = (path) => p.evaluate((u) => fetch(u).then((x) => x.json()), path);
  const sel = (s) => p.waitForSelector(s, { timeout: 5000 }).catch(() => null);   // a screen that never came is the answer
  const val = (s) => p.locator(s).inputValue({ timeout: 3000 }).catch(() => null);
  const txt = (s) => p.locator(s).innerText({ timeout: 3000 }).catch(() => null);
  const backTo = async (hash) => {
    await p.waitForFunction((h) => location.hash === h, hash, { timeout: 4000 }).catch(() => {});
    await p.waitForTimeout(350);
    return p.evaluate(() => location.hash);
  };

  if (mode === 'purchase_restore') {
    await open('#/purchases/' + iid);
    await sel('[data-h="declared_total"]');
    await p.locator('[data-h="declared_total"]').fill('250.50');
    await Promise.all([p.waitForResponse((r) => r.request().method() === 'PATCH'), p.locator('[data-h="declared_total"]').press('Tab')]);
    await menu('customers');
    await sel('#cuQ');
    await menu('purchases');
    out.hash = await backTo('#/purchases/' + iid);
    out.value = await val('[data-h="declared_total"]');
    out.back = await p.locator('a[href="#/purchases"]').first().isVisible().catch(() => false);
  }

  if (mode === 'purchase_approved') {
    await open('#/purchases/' + iid);
    await sel('[data-h="declared_total"]');
    await menu('customers');
    await sel('#cuQ');
    await menu('purchases');
    out.hash = await backTo('#/purchases');
  }

  if (mode === 'purchase_flush') {
    await open('#/purchases/' + iid);
    await sel('[data-h="declared_total"]');
    await p.locator('[data-h="declared_total"]').fill('311.25');   // typed, and the caret stays in it
    const resp = p.waitForResponse((r) => r.request().method() === 'PATCH', { timeout: 8000 }).catch(() => null);
    await p.evaluate(() => { location.hash = '#/customers'; });
    const r = await resp;
    out.patched = !!r && r.status() < 400;
    await sel('#cuQ');
    out.saved = (await get('/api/purchases/' + iid)).invoice.declared_total;
  }

  if (mode === 'quickadd' || mode === 'quickadd_supplier') {
    await open('#/purchases/' + iid);
    await sel('#qaQ');
    out.linesBefore = (await get('/api/purchases/' + iid)).lines.length;
    await p.locator('#qaQ').fill(itemName);
    await sel('#qaRes [data-qa]');
    await p.locator('#qaRes [data-qa]').first().click();
    await sel('#qaQty');
    await p.locator('#qaQty').fill('3');
    await p.locator('#qaExp').fill('2031-05-01');
    await menu('customers');
    await sel('#cuQ');
    if (mode === 'quickadd_supplier') {
      const cur = await get('/api/purchases/' + iid);
      await p.evaluate(async ([id, sup, ver]) => {
        await fetch('/api/purchases/' + id, { method: 'PATCH',
          headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' },
          body: JSON.stringify({ changes: { supplier_id: sup }, version: ver }) });
      }, [iid, other, cur.invoice.version]);
    }
    await menu('purchases');
    out.hash = await backTo('#/purchases/' + iid);
    out.q = await val('#qaQ');
    out.qty = await val('#qaQty');
    out.exp = await val('#qaExp');
    out.linesAfter = (await get('/api/purchases/' + iid)).lines.length;
  }

  if (mode === 'quickadd_price') {
    await open('#/purchases/' + iid);
    await sel('#qaQ');
    await p.locator('#qaQ').fill(itemName);
    await sel('#qaRes [data-qa]');
    await p.locator('#qaRes [data-qa]').first().click();
    await sel('#qaQty');
    await p.locator('#qaQty').fill('2');
    await p.locator('#qaDisc').fill('0');                    // the box the line cannot do without
    out.priceBefore = await val('#qaPrice');
    await menu('customers');
    await sel('#cuQ');
    // the item's price changes while he is on another screen
    await p.evaluate(async ([id, price]) => {
      await fetch('/api/items/' + id, { method: 'PATCH',
        headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' },
        body: JSON.stringify({ public_price: price }) });
    }, [other, 5500]);
    await menu('purchases');
    out.hash = await backTo('#/purchases/' + iid);
    out.priceAfter = await val('#qaPrice');
    out.qty = await val('#qaQty');
    out.linesBefore = (await get('/api/purchases/' + iid)).lines.length;
    await p.locator('#qaAdd').click();                       // the same add() Enter in the last box runs
    await p.waitForTimeout(700);
    const cur = await get('/api/purchases/' + iid);
    out.linesAfter = cur.lines.length;
    out.last = cur.lines[cur.lines.length - 1];
  }

  if (mode === 'scroll') {
    await open('#/purchases/' + iid);
    await sel('.invoice-lines');
    await p.waitForTimeout(300);
    await p.evaluate(() => { document.querySelector('.invoice-lines').scrollTop = 120; window.scrollTo(0, 260); });
    out.before = await p.evaluate(() => ({ lines: document.querySelector('.invoice-lines').scrollTop, win: window.scrollY }));
    await menu('customers');
    await sel('#cuQ');
    await menu('purchases');
    out.hash = await backTo('#/purchases/' + iid);
    out.after = await p.evaluate(() => ({ lines: document.querySelector('.invoice-lines').scrollTop, win: window.scrollY }));
  }

  if (mode === 'counts') {
    await open('#/counts/' + cid);
    await sel('#cntQ');
    await p.locator('#cntQ').fill(itemName);
    await p.locator('#cntQ').press('Enter');
    await sel('#cntQty');
    await p.locator('#cntQty').fill('4');
    await p.locator('#cntLoc').fill('رف أ');
    out.varBox0 = await txt('#cntVarBox');
    await menu('customers');
    await sel('#cuQ');
    const posts = () => reqs.filter((x) => x.m === 'POST' && x.u.includes('/entries')).length;
    out.entriesBefore = posts();
    await menu('counts');
    out.hash = await backTo('#/counts/' + cid);
    out.qty = await val('#cntQty');
    out.loc = await val('#cntLoc');
    out.item = await txt('#cntItem b');
    out.varBox = await txt('#cntVarBox');
    out.zero = await p.locator('#cntZero').count();
    out.entriesAfter = posts();
  }

  if (mode === 'counts_cancelled') {
    await open('#/counts/' + cid);
    await sel('#cntQ');
    await menu('customers');
    await sel('#cuQ');
    await menu('counts');
    out.hash = await backTo('#/counts');
  }

  if (mode === 'customers') {
    await open('#/customers');
    await sel('#cuQ');
    await p.locator('#cuQ').fill('عميل');
    await p.waitForTimeout(500);
    await p.locator('#cuF [data-f="debt"]').click();
    await p.locator('#cuSort').selectOption('name');
    await p.waitForTimeout(500);
    await menu('purchases');
    await p.waitForTimeout(400);
    await menu('customers');
    await p.waitForTimeout(600);
    out.q = await p.locator('#cuQ').inputValue();
    out.only = await p.evaluate(() => document.querySelector('#cuF .on').dataset.f);
    out.sort = await p.locator('#cuSort').inputValue();
    out.urls = reqs.filter((x) => x.u.includes('/api/customers/all')).map((x) => x.u);
  }

  if (mode === 'logout_switch') {
    await open('#/customers');
    await sel('#cuQ');
    await p.locator('#cuQ').fill('عميل');
    await p.waitForTimeout(500);
    out.keysBefore = await p.evaluate(() => Object.keys(localStorage).filter((k) => k.startsWith('screen:')));
    await p.locator('#logout').click();
    await p.waitForSelector('#loginForm', { timeout: 10000 });
    out.keysAfter = await p.evaluate(() => Object.keys(localStorage).filter((k) => k.startsWith('screen:')));
    await p.evaluate(async ([u, w]) => fetch('/api/auth/login', { method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ username: u, password: w }) }), [user2, pw2]);
    await p.goto(base + '/#/customers');
    await sel('#cuQ');
    out.q2 = await p.locator('#cuQ').inputValue();
    out.keysOther = await p.evaluate(() => Object.keys(localStorage).filter((k) => k.startsWith('screen:')));
  }

  if (mode === 'get_only') {
    await open('#/purchases/' + iid);
    await sel('[data-h="declared_total"]');
    await menu('customers');
    await sel('#cuQ');
    const mark = reqs.length;
    await menu('purchases');
    out.hash = await backTo('#/purchases/' + iid);
    out.calls = reqs.slice(mark).map((x) => x.m + ' ' + x.u.split('?')[0]);
  }

  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


class Base(APICase):
    def setUp(self):
        super().setUp()
        self.sup = cat.create_supplier(self.db, self.ctx, name="مورد تجربة")
        self.sup2 = cat.create_supplier(self.db, self.ctx, name="مورد تاني")
        self.item = cat.create_item(self.db, self.ctx, {"name_en": "Screenamol 500mg tab", "pack_size": 1,
                                                        "public_price": 4000})
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, self.item, "S1", "2031-01-01")
            inv.post_movement(self.db, self.ctx, item_id=self.item, qty_delta=50, batch_id=b,
                              movement_type="purchase", unit_cost=Decimal("10"))
        self.http_login()
        s = Sales(self.db)
        for n in range(3):
            s.create_customer(self.ctx, name=f"عميل تجربة {n + 1}", phone=f"0100000001{n}")
        r = self.c.post("/api/purchases", json={"supplier_id": self.sup, "invoice_no": "SC-1"}, headers=H)
        self.assertEqual(r.status_code, 201, r.text)
        self.inv = r.json()["invoice"]
        r = self.c.post("/api/counts", json={"title": "جرد الرف", "scope": "items", "item_ids": [self.item]}, headers=H)
        self.assertEqual(r.status_code, 201, r.text)
        self.count = r.json()["id"]
        self.user2 = people.add_user(self.db, self.ctx, username="asst2", full_name="مساعد تاني", password=PW2,
                                     role_code="assistant")
        self.http_login()

    def add_line(self, qty=1, net=1000):
        cur = self.c.get(f"/api/purchases/{self.inv['id']}", headers=H).json()
        r = self.c.post(f"/api/purchases/{self.inv['id']}/lines", headers=H,
                        json={"line": {"item_id": self.item, "qty": qty, "unit_net_price": net},
                              "version": cur["invoice"]["version"]})
        self.assertEqual(r.status_code, 200, r.text)

    def run_screen(self, mode, **kw):
        args = [mode, kw.get("iid", self.inv["id"]), kw.get("cid", self.count), kw.get("item", "Screenamol"),
                kw.get("other", self.sup2), "asst2", PW2]
        return run_node(self, SCRIPT, "owner", OWNER_PW, *args)


@needs_browser
class ThePurchaseScreen(Base):
    def test_a_draft_invoice_comes_back_with_what_was_typed_in_it(self):
        out = self.run_screen("purchase_restore")
        self.assertEqual(out["hash"], f"#/purchases/{self.inv['id']}",
                         "the top menu opened the invoice list instead of the invoice that was open")
        self.assertEqual(str(out["value"]).replace(".", ""), "25050", "the typed supplier total did not come back")
        self.assertTrue(out["back"], "the restored screen has no visible way back to the invoice list")

    def test_an_approved_invoice_does_not_come_back(self):
        """Guard on 4d8a72d: an approved invoice is not a draft, so nothing is remembered for it."""
        self.add_line()
        ver = self.c.get(f"/api/purchases/{self.inv['id']}", headers=H).json()["invoice"]["version"]
        r = self.c.post(f"/api/purchases/{self.inv['id']}/approve", json={"version": ver}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        out = self.run_screen("purchase_approved")
        self.assertEqual(out["hash"], "#/purchases", "an approved invoice was reopened from the menu")

    def test_a_field_still_under_the_caret_is_saved_before_the_screen_goes(self):
        out = self.run_screen("purchase_flush")
        self.assertTrue(out["patched"], "leaving the screen with the value still under the caret saved nothing")
        self.assertEqual(str(out["saved"]).replace(".", ""), "31125", "the value on the server is not what was typed")

    def test_the_quick_add_text_comes_back_and_no_line_is_added(self):
        out = self.run_screen("quickadd")
        self.assertEqual(out["hash"], f"#/purchases/{self.inv['id']}", "the invoice did not come back")
        self.assertIn("SCREENAMOL", (out["q"] or "").upper(), "the search box came back empty")
        self.assertEqual(out["qty"], "3", "the quantity still in the box did not come back")
        self.assertEqual(out["exp"], "2031-05-01", "the expiry still in the box did not come back")
        self.assertEqual(out["linesAfter"], out["linesBefore"], "coming back added a line to the invoice")

    def test_a_changed_supplier_clears_the_memory(self):
        out = self.run_screen("quickadd_supplier")
        self.assertEqual(out["hash"], "#/purchases", "the invoice came back although its supplier had changed")

    def test_the_restored_quick_add_shows_the_items_price_as_it_is_now(self):
        # review on PR658: the memory must not beat the server on the price
        out = self.run_screen("quickadd_price", other=self.item)
        self.assertEqual(out["hash"], f"#/purchases/{self.inv['id']}", "the invoice did not come back")
        self.assertEqual(str(out["priceBefore"]).replace(".", ""), "4000", "the price was not on the box to begin with")
        self.assertEqual(out["qty"], "2", "the quantity he typed did not come back")
        self.assertEqual(str(out["priceAfter"]).replace(".", ""), "5500",
                         f"the restored box shows the old price {out['priceAfter']} instead of the item's new 55.00")
        self.assertEqual(out["linesAfter"], out["linesBefore"] + 1, "adding the line from the restored box added nothing")
        self.assertEqual(out["last"]["public_price"], 5500,
                         f"the line was added at {out['last']['public_price']} instead of the item's price 5500")

    def test_the_scroll_of_the_invoice_comes_back(self):
        for _ in range(40):
            self.add_line()
        out = self.run_screen("scroll")
        self.assertEqual(out["hash"], f"#/purchases/{self.inv['id']}", "the invoice did not come back")
        self.assertLessEqual(abs(out["after"]["lines"] - out["before"]["lines"]), 2,
                             f"the lines pane came back at {out['after']['lines']} instead of {out['before']['lines']}")
        if out["before"]["win"] > 50:
            self.assertLessEqual(abs(out["after"]["win"] - out["before"]["win"]), 2,
                                 f"the page came back at {out['after']['win']} instead of {out['before']['win']}")

    def test_restoring_sends_reads_only(self):
        out = self.run_screen("get_only")
        self.assertEqual(out["hash"], f"#/purchases/{self.inv['id']}", "the invoice did not come back")
        writes = [c for c in out["calls"] if not c.startswith("GET ")]
        self.assertEqual(writes, [], "coming back wrote to the server: " + json.dumps(out["calls"], ensure_ascii=False))


@needs_browser
class TheCountScreen(Base):
    def test_the_open_count_comes_back_with_the_item_and_the_typed_numbers(self):
        out = self.run_screen("counts")
        self.assertEqual(out["hash"], f"#/counts/{self.count}", "the top menu opened the count list instead of the count")
        self.assertIn("SCREENAMOL", (out["item"] or "").upper(), "the item that was chosen did not come back")
        self.assertEqual(out["qty"], "4", "the quantity still in the box did not come back")
        self.assertEqual(out["loc"], "رف أ", "the location still in the box did not come back")
        self.assertEqual(out["entriesAfter"], out["entriesBefore"], "coming back saved a quantity nobody saved")

    def test_the_variances_box_and_the_zero_option_never_come_back(self):
        out = self.run_screen("counts")
        self.assertEqual(out["zero"], 0, "«تصفير الرصيد» was offered again by itself")
        self.assertEqual(out["varBox"], out["varBox0"], "the variances came back filled after leaving the screen")

    def test_a_cancelled_count_opens_the_list(self):
        self.assertEqual(self.c.post(f"/api/counts/{self.count}/cancel", headers=H).status_code, 200)
        out = self.run_screen("counts_cancelled")
        self.assertEqual(out["hash"], "#/counts", "a cancelled count session was reopened")


@needs_browser
class TheCustomerList(Base):
    def test_the_list_comes_back_with_its_search_filter_and_order(self):
        out = self.run_screen("customers")
        self.assertEqual(out["q"], "عميل", "the search box came back empty")
        self.assertEqual(out["only"], "debt", "the filter came back to «الكل»")
        self.assertEqual(out["sort"], "name", "the order came back to the default")
        last = out["urls"][-1]
        self.assertIn("only=debt", last)
        self.assertIn("sort=name", last)
        self.assertIn("q=", last)

    def test_another_person_on_the_same_pc_starts_clean(self):
        """Guard on 4d8a72d: there is no memory at all, so the second person never saw the first one's list."""
        out = self.run_screen("logout_switch")
        self.assertEqual(out["keysAfter"], [], "a logout left a screen memory in the browser")
        self.assertEqual(out["q2"], "", "the second person's list came back with the first person's search")
        self.assertEqual(out["keysOther"], [], "the second person's browser holds a memory of the first")


if __name__ == "__main__":
    unittest.main()
