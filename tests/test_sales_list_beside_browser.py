"""The invoice chosen in «فواتير البيع» stands beside the list (owner 23/12/2026).

A click drew the details under the table and took the page down to them, thousands of pixels away from the row, and he
climbed back for the next invoice. Now the list does not move: the details stand beside it, ↑ and ↓ walk through the
invoices, Enter opens the invoice's own page and coming back finds the same place, Esc closes, and a phone shows a full
sheet that its own «back» closes. Thirty invoices walked quickly while the answers come late and out of order: the details
always belong to the chosen row. Synthetic data only."""
import unittest
from datetime import timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.core import people
from app.core.clock import local_today
from app.inventory import service as inv
from app.sales.cash import CashDrawer
from app.sales.service import Sales
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

STAFF_PW = "Cashier-Pass-2026"

HEAD = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(() => Object.keys(localStorage));
  const state = () => p.evaluate(() => {
    const row = document.querySelector('tr.open'), box = document.querySelector('#iDetail'), r = row && row.getBoundingClientRect(), b = box && !box.hidden && box.getBoundingClientRect();
    return { y: Math.round(scrollY), row: row && row.dataset.id, top: r && Math.round(r.top), bottom: r && r.bottom, no: row && row.querySelector('b').innerText,
      shown: document.querySelector('#iDet')?.dataset.sale || null, text: document.querySelector('#iDet')?.innerText || '', lines: document.querySelectorAll('#iDet tbody tr').length,
      box: b && { left: b.left, right: b.right, top: b.top, bottom: b.bottom }, high: innerHeight, hash: location.hash };
  });
  const ready = async (sel) => { await p.waitForSelector(sel); await p.waitForTimeout(500); await p.keyboard.press('Escape'); };
"""
TAIL = r"""
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""

OWNER = HEAD + r"""
  await p.setViewportSize({ width: 1366, height: 768 });
  await p.goto(base + '/#/sales');
  await ready('#iTable tbody tr[data-i]');
  const out = { focus: await p.evaluate(() => document.activeElement.id) };
  await p.evaluate(() => scrollTo(0, document.querySelector('#iTable').getBoundingClientRect().top + scrollY - 200));
  out.before = await p.evaluate(() => ({ y: Math.round(scrollY), top: Math.round(document.querySelectorAll('#iTable tbody tr[data-i]')[4].getBoundingClientRect().top) }));
  await p.locator('#iTable tbody tr[data-i]').nth(4).click({ position: { x: 1200, y: 8 } });
  out.click = await state();
  for (let i = 0; i < 20; i++) await p.keyboard.press('ArrowDown');
  out.down = await state();
  await p.keyboard.press('ArrowUp');
  out.up = await state();
  await p.locator('#iTable tbody tr.open input').check();                    // ticked for printing: still ticked when he comes back
  await p.locator('#iTable tbody tr.open td:nth-child(3)').click();
  out.left = await state();
  await p.keyboard.press('Enter');
  await p.waitForSelector('a[href="#/sales"]:has-text("رجوع")');
  out.page = await p.evaluate(() => location.hash);
  // two units of the invoice come back on its own page, then he returns to the list
  await p.fill('[data-ret]', '1'); await p.fill('#rReason', 'رجّعه العميل'); await p.click('#rGo');
  await p.click('#rConfirm button[value=ok]');
  await p.waitForSelector('h2:has-text("المرتجعات")');
  await p.click('a[href="#/sales"]:has-text("رجوع")');
  await p.waitForSelector('#iTable tbody tr[data-i]');
  await p.waitForFunction(() => document.querySelector('tr.open')?.classList.contains('inv-ret'));
  await p.waitForTimeout(100);
  out.back = await state();
  out.ticked = await p.evaluate(() => [...document.querySelectorAll('#iTable [data-s]:checked')].map((c) => c.closest('tr').dataset.id));
  await p.keyboard.press('Escape');
  out.closed = await state();
  await p.keyboard.press('ArrowDown');
  out.again = await state();
  // one invoice asked for by its number is shown without another press
  await p.fill('#iQ', '7'); await p.press('#iQ', 'Enter');
  await p.waitForFunction(() => document.querySelectorAll('#iTable tbody tr[data-i]').length === 1 && document.querySelector('#iDet'));
  out.one = await state();
  console.log(JSON.stringify(out));
""" + TAIL

CASHIER = HEAD + r"""
  await p.setViewportSize({ width: 1366, height: 768 });
  // every invoice is read late, and a later one is answered before an earlier one
  let asked = 0, answered = [];
  await p.route(/\/api\/sales\/[\w-]{20,}$/, async (route) => {
    const n = asked++, resp = await route.fetch();
    await new Promise((r) => setTimeout(r, n % 2 ? 60 : 900 - 40 * n));
    answered.push(n);
    await route.fulfill({ response: resp }).catch(() => {});
  });
  await p.goto(base + '/#/sales');
  await ready('#sBody tr[data-id]');
  const out = { focus: await p.evaluate(() => document.activeElement.id), steps: [] };
  for (let i = 0; i < 30; i++) {
    await p.keyboard.press('ArrowDown');
    if (i < 14) await p.waitForTimeout(150);                                 // long enough to ask, never to be answered in order
    out.steps.push(await state());
  }
  await p.waitForFunction(() => document.querySelectorAll('#iDet tbody tr').length > 0);
  await p.waitForTimeout(1000);                                              // the last late answers have come
  out.end = await state();
  out.asked = asked; out.order = answered;
  await p.keyboard.press('Enter');
  await p.waitForSelector('a[href="#/sales"]:has-text("رجوع")');
  await p.goBack();
  await p.waitForFunction(() => document.querySelectorAll('#iDet tbody tr').length > 0);
  await p.waitForTimeout(100);
  out.back = await state();
  console.log(JSON.stringify(out));
""" + TAIL

PHONE = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
  const b = await chromium.launch();
  const c = await b.newContext({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });
  const p = await c.newPage();
  await p.goto(base + '/');
  await p.waitForSelector('#loginForm');
  await p.evaluate(async ([u, w]) => fetch('/api/auth/login', { method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ username: u, password: w }) }), [user, pw]);
  await p.goto(base + '/#/items'); await p.waitForSelector('#itemsBody');
  await p.goto(base + '/#/sales');
  const rows = p.locator('#iTable tbody tr[data-i]');
  await rows.first().waitFor(); await p.waitForTimeout(600);
  await p.evaluate(() => document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })));
  const state = () => p.evaluate(() => { const d = document.querySelector('#iDetail'), r = d.getBoundingClientRect(), o = document.querySelector('tr.open');
    return { hidden: d.hidden, sheet: [r.left, r.top, Math.round(r.width), Math.round(r.height)], close: document.querySelector('#iDetClose')?.innerText, y: Math.round(scrollY),
      row: o && o.dataset.id, shown: document.querySelector('#iDet')?.dataset.sale || null, hash: location.hash }; });
  const out = { focus: await p.evaluate(() => document.activeElement.tagName) };
  await rows.nth(3).tap(); out.open = await state();
  await p.goBack(); await p.waitForTimeout(150); out.back = await state();
  await rows.nth(5).tap(); await p.tap('#iDetClose'); await p.waitForTimeout(150); out.close = await state();
  await p.goBack(); await p.waitForSelector('#itemsBody'); out.left = await p.evaluate(() => location.hash);
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestSalesListBeside(APICase):
    def setUp(self):
        super().setUp()
        people.add_user(self.db, self.ctx, username="cashier", full_name="كاشير", password=STAFF_PW, role_code="assistant")
        self.cashier = self.login("cashier", STAFF_PW)
        item = cat.create_item(self.db, self.ctx, {"name_en": "Beside 10 tab", "pack_size": 1, "public_price": 1000})
        with self.db.transaction():
            batch = inv.get_or_create_batch(self.db, self.ctx, item, "B1", (local_today() + timedelta(days=400)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=2000, batch_id=batch, movement_type="purchase",
                              unit_cost=Decimal("5"))
        CashDrawer(self.db).open(self.ctx, 50000)
        s, self.sold = Sales(self.db), []
        for n in range(1, 31):                                   # invoice n is worth n x 10.00, so each one reads differently
            sid = s.create(self.cashier)
            d = s.add_line(self.cashier, sid, item, units=n)
            f = s.safety_check(self.cashier, sid)
            s.complete(self.cashier, sid, paid_cash=d["total"], safety_decisions={i: "ok" for i in range(len(f))})
            self.sold.insert(0, (sid, f"{n * 10:,}.00"))         # newest first, as the list
        self.worth = dict(self.sold)

    def test_the_list_stays_where_it_is(self):
        out = run_node(self, OWNER, "owner", OWNER_PW)
        self.assertEqual(out["focus"], "iQ")                     # the cursor is on the search, not on nothing
        a, b = out["before"], out["click"]
        self.assertEqual((b["y"], b["top"]), (a["y"], a["top"]))                     # not a pixel, neither the page nor the row
        for k, at in (("click", 4), ("down", 24), ("up", 23), ("left", 23), ("back", 23), ("again", 24)):
            sid, worth = self.sold[at]
            self.assertEqual((out[k]["row"], out[k]["shown"]), (sid, sid), k)
            self.assertIn(worth, out[k]["text"], k)
            box = out[k]["box"]
            self.assertGreaterEqual(box["top"], 0, k)
            self.assertLessEqual(box["bottom"], out[k]["high"], k)
            self.assertGreaterEqual(out[k]["top"], 40, k)        # the chosen row is on the screen, not under a bar
            self.assertLessEqual(out[k]["bottom"], out[k]["high"], k)
        sid = self.sold[23][0]
        self.assertEqual(out["page"], f"#/sales/{sid}")
        self.assertEqual((out["back"]["y"], out["back"]["top"]), (out["left"]["y"], out["left"]["top"]))     # the same place
        self.assertIn("المرتجع", out["back"]["text"])                                # and what changed on the page is told
        self.assertEqual(out["ticked"], [sid])
        self.assertIsNone(out["closed"]["shown"])
        self.assertEqual(out["closed"]["top"], out["back"]["top"])
        self.assertEqual((out["one"]["no"], out["one"]["shown"]), ("7", out["one"]["row"]))

    def test_thirty_invoices_walked_while_the_answers_come_late_and_out_of_order(self):
        out = run_node(self, CASHIER, "cashier", STAFF_PW)
        self.assertEqual(out["focus"], "sNo")
        self.assertEqual([s["row"] for s in out["steps"]], [sid for sid, _ in self.sold])
        for k, s in enumerate(out["steps"]):
            self.assertEqual(s["shown"], s["row"], k)            # the details' own invoice is the chosen row, at every step
            self.assertIn(self.worth[s["row"]], s["text"], k)
        self.assertNotEqual(out["order"], sorted(out["order"]), "the answers came in order: the test proves nothing")
        self.assertLess(out["asked"], 30)                        # only where he stopped
        for k in ("end", "back"):
            self.assertEqual((out[k]["row"], out[k]["shown"], out[k]["lines"]), (self.sold[-1][0], self.sold[-1][0], 1), k)
        self.assertEqual((out["back"]["y"], out["back"]["top"]), (out["end"]["y"], out["end"]["top"]))

    def test_a_phone_shows_a_full_sheet_and_its_own_back_closes_it(self):
        out = run_node(self, PHONE, "owner", OWNER_PW)
        self.assertNotEqual(out["focus"], "INPUT")               # no keyboard over the list of a phone
        self.assertEqual((out["open"]["shown"], out["open"]["row"]), (self.sold[3][0],) * 2)
        self.assertEqual(out["open"]["sheet"], [0, 0, 390, 844])
        self.assertEqual(out["open"]["close"], "رجوع")
        for k in ("back", "close"):
            self.assertEqual((out[k]["hidden"], out[k]["hash"]), (True, "#/sales"), k)
        self.assertEqual(out["back"]["y"], out["open"]["y"])
        self.assertEqual(out["left"], "#/items")                 # with no sheet, back leaves the list as ever


if __name__ == "__main__":
    unittest.main()
