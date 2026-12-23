"""What went wrong at the counter on the release he sells with (testers, 23/12/2026), each proven before it was corrected:
the scan right after F6 was lost with no sound; in an exchange the barcode of a box added one strip, so the customer was paid back
instead of paying; one person signed in on two devices wrote two customers' items in one invoice. Synthetic data only."""
from datetime import timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.core.clock import local_today
from app.inventory import service as inv
from app.sales.cash import CashDrawer
from app.sales.service import Sales
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

CODES = ["6223001000011", "6223001000028", "6223001000035"]

HEAD = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, ...codes] = process.argv.slice(1);
""" + LOGIN + r"""
  const quietTour = (page) => page.evaluate(async () => {
    const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 }));
  });
  await quietTour(p);
  const ids = '#posCart tbody tr [data-rm]', out = {};
  const count = (page, n) => page.waitForFunction(([ids, n]) => document.querySelectorAll(ids).length === n, [ids, n], { timeout: 8000 })
    .catch(async () => { throw new Error(`wanted ${n} lines, the screen has: ${await page.innerText('#posCart')} | ${await page.inputValue('#posQ')} | ${await page.innerText('#toast')}`); });
  const scan = async (page, code) => { for (const ch of code) await page.keyboard.press(ch); await page.keyboard.press('Enter'); };      // as a scanner: keys, then Enter
"""
TAIL = r"""
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""

AFTER_F6 = HEAD + r"""
  p.on('dialog', (d) => d.accept());
  await p.goto(base + '/#/pos'); await p.waitForSelector('#posQ');
  // the state a closing window leaves now and then, made on purpose: the box has the focus, the caret stands in the page
  await p.focus('#posQ');
  await p.evaluate(() => getSelection().collapse(document.querySelector('#posCart th').firstChild, 0));
  out.focus = await p.evaluate(() => document.activeElement.id);
  await scan(p, codes[0]); await count(p, 1);
  // F6, a quantity, Enter, and the next box at once or a little later
  out.lost = 0;
  for (const wait of [5, 20, 40, 100, 160, 200]) {
    await p.keyboard.press('F6'); await p.waitForSelector('dialog[open]'); await p.keyboard.type('2'); await p.keyboard.press('Enter');
    await p.waitForTimeout(wait);
    await scan(p, codes[1]); await p.waitForTimeout(700);
    if (await p.locator(ids).count() !== 2) out.lost++;
    else { await p.keyboard.press('Delete'); await count(p, 1); }
  }
""" + TAIL

EXCHANGE = HEAD + r"""
  p.on('dialog', (d) => d.accept());
  const text = (sel) => p.evaluate((sel) => (document.querySelector(sel)?.innerText || '').replace(/\s+/g, ' ').trim(), sel);
  const has = (sel, t) => p.waitForFunction(([sel, t]) => (document.querySelector(sel)?.innerText || '').replace(/\s+/g, ' ').includes(t), [sel, t], { timeout: 8000 })
    .catch(async () => { throw new Error(`${sel} has not «${t}»: ${await text(sel)}`); });
  await p.goto(base + '/#/exchange'); await p.waitForSelector('#exF');
  out.cursor = await p.evaluate(() => document.activeElement.name);
  // by the keyboard alone: the number, Enter, Enter opens the first, and the cursor stands on what comes back
  await p.keyboard.type('1'); await p.keyboard.press('Enter'); await p.waitForSelector('#exList [data-xs]'); await p.keyboard.press('Enter');
  await p.waitForSelector('#exSale [data-xr]');
  await p.waitForFunction(() => document.activeElement?.dataset?.xr);
  out.sold = await text('#exSale tbody tr');
  await p.keyboard.type('1');                                              // one box comes back
  await p.focus('#exAdd [name=q]'); await scan(p, codes[1]); await has('#exTot', '18.00');
  out.box = [await text('#exNew'), await text('#exTot')];
  await p.click('#exNew [data-xqty]'); await p.waitForSelector('dialog[open]'); await p.fill('dialog[open] [name=p]', '0'); await p.fill('dialog[open] [name=u]', '2'); await p.keyboard.press('Enter');
  await has('#exNew', '34.00'); out.strips = await text('#exNew');
  await p.click('#exNew [data-xdel]'); await has('#exNew', 'مفيش أصناف');
  // a name with two answers: they are shown, and Enter takes the marked one, Shift+Enter a strip of it
  await p.focus('#exAdd [name=q]'); await p.keyboard.type('Swap'); await p.keyboard.press('Enter'); await p.waitForSelector('#exRes .res');
  out.answers = await p.evaluate(() => [...document.querySelectorAll('#exRes .res')].map((r) => r.innerText.match(/SWAP \d+MG/i)[0].toUpperCase()));
  await p.keyboard.press('ArrowDown'); await p.keyboard.press('Shift+Enter'); await has('#exNew', '1 شريط');
  out.second = await text('#exNew');
  await p.click('#exNew [data-xdel]'); await has('#exNew', 'مفيش أصناف');
  // nothing instead of it: the invoice's own page, with the quantity and the reason already typed
  await p.fill('#exWhy', 'العميل لا يحتاجه'); await p.click('#exGo');
  await p.waitForFunction(() => location.hash.startsWith('#/sales/') && document.querySelector('[data-ret]'));
  out.plain = await p.evaluate(() => [document.querySelector('[data-ret]').value, document.querySelector('#rReason').value, document.activeElement.id]);
""" + TAIL

DEVICES = HEAD + r"""
  const asked = [];
  const phone = await (await b.newContext()).newPage();
  phone.on('dialog', (d) => { asked.push(d.message()); return d.dismiss(); });
  await phone.goto(base + '/'); await phone.waitForSelector('#loginForm');
  await phone.evaluate(async ([u, w]) => fetch('/api/auth/login', { method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ username: u, password: w }) }), [user, pw]);
  await quietTour(phone);
  await p.goto(base + '/#/pos'); await p.waitForSelector('#posQ');                  // the counter opens the invoice that waits
  await count(p, 1);
  await phone.goto(base + '/#/pos'); await phone.waitForSelector('#posQ'); await phone.waitForTimeout(400);
  out.phone = await phone.locator(ids).count();
  await phone.focus('#posQ'); await scan(phone, codes[1]); await count(phone, 1);
  await p.focus('#posQ'); await scan(p, codes[2]); await count(p, 2);
  // each comes back to its own after a reload, though the other was opened later
  await p.reload(); await p.waitForSelector('#posQ'); await count(p, 2);
  await phone.reload(); await phone.waitForSelector('#posQ'); await count(phone, 1);
  // the other device's invoice is said to be so, and is not opened by one press
  const other = phone.locator('[data-tab]').first();
  out.tab = await other.innerText(); await other.click(); await phone.waitForTimeout(400);
  out.asked = asked; out.stays = await phone.locator(ids).count();
  // an empty invoice of the phone is not shown at the counter
  await phone.keyboard.press('Insert'); await count(phone, 0);
  await p.reload(); await p.waitForSelector('#posQ'); await count(p, 2);
  out.counterTabs = await p.locator('[data-tab]').allInnerTexts();
""" + TAIL

NEXT = HEAD + r"""
  p.on('dialog', (d) => d.accept());
  await p.goto(base + '/#/pos'); await p.waitForSelector('#posQ');
  await p.focus('#posQ'); await scan(p, codes[0]); await count(p, 1);                 // the first customer waits
  await p.keyboard.press('Insert'); await count(p, 0);
  await p.focus('#posQ'); await scan(p, codes[1]); await count(p, 1);                 // the second pays
  await p.keyboard.press('F9'); await p.waitForSelector('#saleDone'); await p.waitForTimeout(500);
  out.after = await p.locator(ids).count();
  out.tabs = await p.evaluate(() => [...document.querySelectorAll('[data-tab]')].map((t) => t.className));
  await p.focus('#posQ'); await scan(p, codes[2]); await count(p, 1);                 // the third is scanned at once
  await p.keyboard.press('Control+Tab'); await p.waitForFunction(() => /SWAP 5MG/i.test(document.querySelector('#posCart').innerText));
  out.first = await p.locator(ids).count();
""" + TAIL

SECOND = HEAD + r"""
  p.on('dialog', (d) => d.accept());
  await p.route('**/api/sales/*/lines/*', async (r) => { if (r.request().method() === 'PATCH') await new Promise((ok) => setTimeout(ok, 400)); await r.continue(); });
  await p.goto(base + '/#/pos'); await p.waitForSelector('#posCart [data-qty]');
  const qty = (i) => p.locator('#posCart [data-qty]').nth(i);
  // 3 on the first line, and he is typing on the second when the first one's answer comes
  await qty(0).click(); await p.keyboard.type('3'); await qty(1).click(); await p.waitForTimeout(250); await p.keyboard.type('4');
  await p.waitForTimeout(900); out.shown = await qty(1).inputValue();
  await p.click('#posQ'); await p.waitForTimeout(900);
  out.left = await p.evaluate(() => [...document.querySelectorAll('#posCart [data-qty]')].map((f) => [f.value, f.dataset.was]));
  // a quantity refused on this invoice does not hold the press of the next one
  await qty(0).click(); await p.keyboard.type('500'); await p.click('#posQ'); await p.waitForTimeout(900); out.box = await qty(0).inputValue();
  await p.keyboard.press('Insert'); await count(p, 0);
  await p.focus('#posQ'); await scan(p, codes[0]); await count(p, 1); await p.keyboard.press('F9');
  out.sold = await p.waitForSelector('#saleDone', { timeout: 5000 }).then(() => true, () => false);
""" + TAIL


@needs_browser
class CounterRisks(APICase):
    def setUp(self):
        super().setUp()
        self.sales, self.items = Sales(self.db), []
        with self.db.transaction():
            for i, (name, code, box) in enumerate(zip(("Swap 5mg 30 tab", "Swap 10mg 30 tab", "Third 5mg 30 tab"), CODES, (3300, 5100, 6000))):
                item = cat.create_item(self.db, self.ctx, {"name_en": name, "pack_size": 3, "base_unit_name": "شريط", "public_price": box}, barcodes=[code], force=True)
                batch = inv.get_or_create_batch(self.db, self.ctx, item, f"B{i}", (local_today() + timedelta(days=400)).isoformat())
                inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=30, batch_id=batch, movement_type="purchase", unit_cost=Decimal("5"))
                self.items.append(item)
        CashDrawer(self.db).open(self.ctx, 100000)

    def test_the_scan_after_f6_reaches_the_invoice(self):
        out = run_node(self, AFTER_F6, "owner", OWNER_PW, *CODES)
        self.assertEqual(out["focus"], "posQ")
        self.assertEqual(out["lost"], 0, "a scan after F6 left no line")

    def test_the_barcode_of_a_box_is_a_box_in_an_exchange(self):
        sid = self.sales.create(self.ctx)
        self.sales.add_line(self.ctx, sid, self.items[0], packs=1)
        self.sales.complete(self.ctx, sid, paid_cash=3300)
        out = run_node(self, EXCHANGE, "owner", OWNER_PW, *CODES)
        self.assertEqual(out["cursor"], "q")
        self.assertIn("1 علبة", out["sold"])
        self.assertIn("1 علبة", out["box"][0])
        self.assertIn("51.00", out["box"][0])
        self.assertIn("العميل يدفع 18.00", out["box"][1])                 # it said «يرجع للعميل 16.00»
        self.assertIn("2 شريط", out["strips"])
        self.assertEqual(sorted(out["answers"]), ["SWAP 10MG", "SWAP 5MG"])
        self.assertIn(out["answers"][1], out["second"].upper())
        self.assertEqual(out["plain"], ["3", "العميل لا يحتاجه", "rGo"])

    def test_a_number_typed_while_another_line_is_being_saved_is_saved_too(self):
        sid = self.sales.create(self.ctx)
        for n in range(2):
            item = cat.create_item(self.db, self.ctx, {"name_en": f"Piece {n} cream", "pack_size": 1, "public_price": 2000 + 500 * n}, force=True)
            with self.db.transaction():
                batch = inv.get_or_create_batch(self.db, self.ctx, item, "P", (local_today() + timedelta(days=400)).isoformat())
                inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=10, batch_id=batch, movement_type="purchase", unit_cost=Decimal("5"))
            self.sales.add_line(self.ctx, sid, item, packs=1)
        out = run_node(self, SECOND, "owner", OWNER_PW, *CODES)
        self.assertEqual(out["shown"], "4")
        self.assertEqual(out["left"], [["3", "3"], ["4", "4"]])           # it was shown as 4 and held as 1
        self.assertEqual((out["box"], out["sold"]), ("3", True))
        self.assertEqual([r["qty_base"] for r in self.db.all("SELECT qty_base FROM sale_lines WHERE sale_id=? ORDER BY line_no", (sid,))], [3, 4])

    def test_the_next_customer_gets_an_empty_invoice_and_not_the_one_that_waits(self):
        out = run_node(self, NEXT, "owner", OWNER_PW, *CODES)
        self.assertEqual(out["after"], 0)                                 # the waiting invoice stood there, with its item in it
        self.assertEqual(out["tabs"], ["tab waits", "tab on"])
        self.assertEqual(out["first"], 1)                                 # and the next customer's box went on it
        got = self.db.all("SELECT s.status, COUNT(l.id) AS n FROM sales s LEFT JOIN sale_lines l ON l.sale_id = s.id GROUP BY s.id ORDER BY s.created_at")
        self.assertEqual([(r["status"], r["n"]) for r in got], [("draft", 1), ("completed", 1), ("draft", 1)])

    def test_two_devices_of_one_person_have_an_invoice_each(self):
        sid = self.sales.create(self.ctx)
        self.sales.add_line(self.ctx, sid, self.items[0], packs=1)
        out = run_node(self, DEVICES, "owner", OWNER_PW, *CODES)
        self.assertEqual(out["phone"], 0)                                 # it opened the counter's invoice, with its item in it
        got = self.db.all("SELECT sale_id, COUNT(*) AS n FROM sale_lines GROUP BY sale_id ORDER BY n")
        self.assertEqual([r["n"] for r in got], [1, 2])
        self.assertIn("على جهاز آخر", out["tab"])
        self.assertEqual((len(out["asked"]), out["stays"]), (1, 1))
        self.assertIn("على جهاز آخر", out["asked"][0])
        self.assertEqual(len(out["counterTabs"]), 2, out["counterTabs"])   # its own, and the phone's one with an item
        self.assertNotIn("فارغة", " ".join(out["counterTabs"]))
