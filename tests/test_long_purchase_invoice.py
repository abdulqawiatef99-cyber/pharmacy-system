"""A long purchase invoice stays quick to type on (owner 23/12/2026: it froze as the lines grew).

One saved line asked for the suppliers, the money places and the open invoices again, and drew the whole screen again.
Measured as he works (a line each second, machine and page five times slower): 1.3 s for the 100th line, 0.5 s now.
Here: one line saved draws that line and the totals, asks for nothing else, the screen says what a whole drawing says,
and a code read while the line before it is still being saved is not lost.
"""
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction

from app.catalog import service as catalog
from app.inventory import service as inventory
from app.purchasing.service import Purchasing, _daily_rate
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase
from tests.test_perf_queries import QueryRecorder

EXPIRY = (date.today() + timedelta(days=900)).isoformat()
CODE = "6220000000{:03}"


class LongPurchaseCase(APICase):
    def purchase(self, count, spare=1, supplier_type=None):
        """An open purchase invoice of `count` lines, and `spare` items more that are not on it."""
        items = [catalog.create_item(self.db, self.ctx, {"name_en": f"Probe Item {i:03}", "pack_size": 2, "public_price": 1000})
                 for i in range(count + spare)]
        with self.db.transaction():
            for i, item in enumerate(items):
                catalog.add_barcode(self.db, self.ctx, item, CODE.format(i))
            if supplier_type:
                self.db.execute("UPDATE suppliers SET supplier_type=?", (supplier_type,))
        purchases = Purchasing(self.db, self.s)
        supplier = self.db.one("SELECT id FROM suppliers WHERE org_id=?", (self.ctx.org_id,))["id"]
        inv = purchases.create_manual(self.ctx, supplier_id=supplier)
        for item in items[:count]:
            purchases.add_line(self.ctx, inv, self.paper(item), None, picked=True)
        return purchases, inv, items

    @staticmethod
    def paper(item):
        return {"item_id": item, "qty": 2, "public_price": 1000, "discount_bp": 2000, "expiry_date": EXPIRY}


class TestTheItemsAreAskedForOnce(LongPurchaseCase):
    def asked(self, purchases, inv, item):
        with QueryRecorder(self.db) as seen:
            purchases.add_line(self.ctx, inv, self.paper(item), None, picked=True)
        return seen.selects()

    def test_each_line_already_on_the_invoice_adds_one_read(self):
        purchases, inv, items = self.purchase(5, spare=22)
        few = len(self.asked(purchases, inv, items[5]))
        for item in items[6:26]:
            purchases.add_line(self.ctx, inv, self.paper(item), None, picked=True)
        many = len(self.asked(purchases, inv, items[26]))
        self.assertLessEqual((many - few) / 21, 1, "3 reads for each line until 23/12/2026")

    def test_a_change_never_walks_the_list_of_items(self):
        purchases, inv, items = self.purchase(3)
        for q in dict.fromkeys(self.asked(purchases, inv, items[3])):
            plan = [r[3] for r in self.db.conn.execute("EXPLAIN QUERY PLAN " + q).fetchall()]
            for table in ("items", "i"):
                self.assertEqual([p for p in plan if p.startswith(f"SCAN {table}") and "json_each" not in p
                                  or p.startswith(f"SEARCH {table} ") and p.endswith("(org_id=?)")], [], q)

    def test_what_is_beside_each_line_is_its_own_items(self):
        """The same item on two lines, one with nothing on the shelf, one with an expired lot, one of the hospital's."""
        purchases, inv, items = self.purchase(4, spare=0)
        today = date.today()
        with self.db.transaction():
            for item, days, qty, owner in ((items[0], 300, 7, "pharmacy"), (items[0], -5, 3, "pharmacy"),
                                           (items[2], -5, 4, "pharmacy"), (items[3], 300, 9, "hospital")):
                batch = inventory.get_or_create_batch(self.db, self.ctx, item, f"L{days}", (today + timedelta(days=days)).isoformat())
                self.db.execute("UPDATE batches SET owner=? WHERE id=?", (owner, batch))
                inventory.post_movement(self.db, self.ctx, item_id=item, qty_delta=qty, batch_id=batch, movement_type="opening",
                                        unit_cost=Decimal("5"))
        got = purchases.add_line(self.ctx, inv, {**self.paper(items[0]), "expiry_date": "11-2028"}, None, picked=True)["lines"]
        self.assertEqual([(l["item"]["name_en"][-3:], l["stock_qty"], l["expired_qty"], l["on_hand_qty"]) for l in got],
                         [("000", 7, 3, 10), ("001", 0, 0, 0), ("002", 0, 4, 4), ("003", 0, 0, 0), ("000", 7, 3, 10)])
        self.assertNotIn("id", got[0]["item"])
        self.assertEqual(got, purchases.get(self.ctx, inv)["lines"], "the answer is not what is saved")

    def test_the_days_sales_are_an_exact_fraction(self):
        for sold in (0, 1, 13, 89, 90, 91, 1234567):
            self.assertEqual(_daily_rate(sold / 90), Fraction(sold, 90))


SCREEN = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, inv, ...codes] = process.argv.slice(1);
""" + LOGIN + r"""
  const errors = [], out = { steps: {} };
  p.on('pageerror', (e) => errors.push(String(e)));
  await p.evaluate(async () => {
    const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 }));
  });
  await p.setViewportSize({ width: 1600, height: 900 });
  const open = async () => { await p.goto(base + '/#/purchases/' + inv); await p.reload();
    await p.waitForSelector('.purchase-workspace .lines tbody tr'); await p.waitForLoadState('networkidle'); };
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const picked = (code) => p.waitForFunction((n) => (document.querySelector('#qaQ')?.value || '').includes(n), `PROBE ITEM ${code.slice(-3)}`, { timeout: 4000 })
    .then(() => true, () => false);
  // a line as he types it after the scan: quantity, expiry, discount, then the add key
  const add = async () => { await p.fill('#qaQty', '3'); await p.fill('#qaExp', '1129'); await p.fill('#qaDisc', '20'); await p.press('#qaDisc', 'Control+Enter'); };
"""
END = r"""
  console.log(JSON.stringify({ ...out, errors }));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""

SCANS = SCREEN + r"""
  await open();
  const lines = () => p.locator('.purchase-workspace .lines tbody tr').count();
  const had = await lines();
  let release;
  const held = new Promise((r) => { release = r; });
  await p.route('**/api/purchases/*/lines', async (route) => { const answer = await route.fetch(); await held; await route.fulfill({ response: answer }); }, { times: 1 });
  await p.locator('#qaQ').focus();
  await p.keyboard.type(codes[0]); await p.keyboard.press('Enter');
  out.first = await picked(codes[0]);
  await add();
  if (codes[2] === 'inside') {                  // the answer comes between two digits of the next code
    // the keys are sent from inside the page, by its own clock: sent from here, a busy machine brought them more than PURCHASE_SCAN_GAP (55 ms) apart, which no
    // scanner does and which the page rightly takes for a hand on the keys. There the next key is always due before that pause is over, however slow the machine
    await p.exposeFunction('letTheAnswerCome', release);
    await p.evaluate(async (code) => {
      const key = (k) => (document.activeElement || document.body).dispatchEvent(new KeyboardEvent('keydown', { key: k, bubbles: true, cancelable: true }));
      for (const [i, digit] of [...code].entries()) {
        if (i === 6) window.letTheAnswerCome();
        key(digit); await new Promise((r) => setTimeout(r, 15));
      }
      key('Enter');
    }, codes[1]);
  } else {
    await p.keyboard.type(codes[1]); await p.keyboard.press('Enter');
    await sleep(300);
    release();
  }
  await p.waitForFunction((n) => document.querySelectorAll('.purchase-workspace .lines tbody tr').length === n, had + 1);
  out.second = await picked(codes[1]);
  out.boxes = await p.evaluate(() => ['qaQ', 'qaQty', 'qaExp', 'qaDisc'].map((id) => document.getElementById(id).value));
  out.added = await lines() - had;
""" + END


@needs_browser
class TestACodeReadDuringASaveIsNotLost(LongPurchaseCase):
    def scan(self, when):
        _, inv, _ = self.purchase(3, spare=2)
        out = run_node(self, SCANS, "owner", OWNER_PW, inv, CODE.format(3), CODE.format(4), when)
        self.assertEqual(out["errors"], [])
        self.assertTrue(out["first"])
        self.assertEqual(out["added"], 1)
        self.assertTrue(out["second"], f"the code read while the line before it was being saved is lost: {out['boxes']}")
        self.assertEqual(out["boxes"][1:], ["1", "", "20"], "the boxes of the next line")

    def test_a_whole_code_before_the_answer(self):
        self.scan("before")

    def test_the_answer_comes_in_the_middle_of_the_code(self):
        self.scan("inside")


REDRAW = SCREEN + r"""
  let asked = [];
  p.on('request', (r) => { if (r.url().includes('/api/')) asked.push(r.method() + ' ' + new URL(r.url()).pathname.replace(inv, 'ID').replace(/[0-9a-f-]{32,}/g, 'x')); });
  p.on('dialog', (d) => d.accept());
  const row = (n) => p.locator('.purchase-workspace .lines tbody tr', { hasText: `PROBE ITEM ${n}` });
  const box = (n, field) => row(n).locator(`input[data-field="${field}"]`);
  const text = () => p.evaluate(() => ['.purchase-header', '.purchase-lines-panel', '.purchase-summary', '#qa'].map((x) => document.querySelector(x).outerHTML.replace(/ data-chosen=""/, '').replace(/\s+/g, ' ')));      // the chosen line is his, not the invoice's
  // everything on the page is marked, and what is drawn again comes without the mark
  const step = async (name, act) => {
    await p.waitForLoadState('networkidle');
    await p.evaluate(() => document.querySelectorAll('.purchase-workspace *').forEach((x) => { x.stayed = true; }));
    asked = [];
    const [answer] = await Promise.all([p.waitForResponse((r) => r.request().method() !== 'GET' && r.url().includes('/api/purchases/')), act()]);
    await p.waitForLoadState('networkidle'); await sleep(150);
    out.steps[name] = await p.evaluate(() => {
      const kept = (x) => document.querySelector(x)?.stayed === true;
      return { made: [...document.querySelectorAll('.purchase-workspace .lines tbody tr')].filter((tr) => !tr.stayed)
          .map((tr) => tr.querySelector('[data-line-item]').innerText.match(/probe item (\d+)/i)[1]).sort(),
        around: ['[data-h="supplier_id"]', '#paySrc', '#pTabs a', '.lines thead', '[data-h="declared_total"]'].every(kept) };
    });
    Object.assign(out.steps[name], { status: answer.status(), asked: [...asked] });
  };
  // the same invoice drawn whole, from nothing, says the same
  const whole = async (name) => { const now = await text(); await open(); const fresh = await text(); out.steps[name].whole = now.map((x, i) => x === fresh[i]); };
  const paper = () => p.evaluate(() => document.querySelector('[data-h="declared_total"]').parentElement.querySelector('.badge')?.innerText || '');
  const total = () => p.evaluate(() => document.querySelector('.purchase-summary .totals div:nth-child(2) b').innerText.replace(/\s/g, ''));
  await open();
  await step('header', async () => { await p.fill('[data-h="declared_total"]', '500'); await p.press('[data-h="declared_total"]', 'Tab'); });
  out.before = [await total(), await paper()];
  await step('new line', async () => {
    await p.locator('#qaQ').focus(); await p.keyboard.type(codes[0]); await p.keyboard.press('Enter');
    await picked(codes[0]); await add();
  });
  out.after = [await total(), await paper()];
  out.focus = await p.evaluate(() => document.activeElement.id);
  out.view = await p.evaluate(() => [...document.querySelectorAll('[data-purchase-bonus]')].map((x) => x.hidden));
  await whole('new line');
  await step('quantity', async () => { await box('004', 'qty').fill('5'); await box('004', 'qty').press('Enter'); });
  out.next = await p.evaluate(() => [document.activeElement.dataset.field, document.activeElement.closest('tr').querySelector('[data-line-item]').innerText.match(/probe item (\d+)/i)[1]]);
  await step('its neighbour', async () => { await box('005', 'discount_bp').fill('30'); await box('005', 'discount_bp').press('Tab'); });
  await whole('its neighbour');
  await step('refused', async () => { await box('006', 'qty').fill('0'); await box('006', 'qty').press('Tab'); });
  out.refused = await box('006', 'qty').inputValue();
  await row('002').locator('td').first().click();           // its buttons stand with the chosen line
  await step('removed', () => row('002').locator('[data-del]').click());
  await whole('removed');
""" + END


@needs_browser
class TestOnlyTheSavedLineIsDrawn(LongPurchaseCase):
    def drawn(self, supplier_type):
        _, inv, _ = self.purchase(12, spare=1, supplier_type=supplier_type)
        out = run_node(self, REDRAW, "owner", OWNER_PW, inv, CODE.format(12))
        self.assertEqual(out["errors"], [])
        steps = out["steps"]
        self.assertFalse(steps["header"]["around"], "a saved header draws the whole screen")
        for name, made in (("new line", ["012"]), ("quantity", ["004"]), ("its neighbour", ["005"]), ("removed", [])):
            with self.subTest(name):
                got = steps[name]
                self.assertEqual((got["status"], got["made"], got["around"]), (200, made, True))
                self.assertEqual([q for q in got["asked"] if "/suppliers" in q or "/money/" in q or q.endswith("/api/purchases")], [],
                                 "one saved line asks again for what it did not change")
                self.assertEqual(got.get("whole", [True] * 4), [True] * 4, "not what a whole drawing says")
        self.assertEqual(out["before"], ["192.00", "الفرق 308.00 ج"])
        self.assertEqual(out["after"], ["216.00", "الفرق 284.00 ج"])
        self.assertEqual(out["focus"], "qaQ", "the next scan has nowhere to go")
        self.assertEqual(set(out["view"]), {supplier_type == "warehouse"})
        self.assertNotEqual(out["next"], ["qty", "004"], "Enter did not move on")
        self.assertEqual(out["next"][1], "004")
        self.assertGreaterEqual(steps["refused"]["status"], 400)
        self.assertEqual((len(steps["refused"]["made"]), out["refused"]), (13, "2"), "a refused figure stayed on the screen")
        return out

    def test_an_invoice_of_a_company(self):
        self.drawn("company")

    def test_an_invoice_of_a_warehouse_keeps_its_free_boxes_hidden(self):
        self.drawn("warehouse")
