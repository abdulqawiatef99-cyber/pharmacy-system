"""The owner, 23/12/2026: the purchase invoice holds more items on the screen. In a real browser, at the counter's size and
at his: how many whole rows are seen as an invoice of 40 lines opens (2 and 3 before, after scrolling to them), what every
row says without being chosen, the strip of the chosen line, and twenty lines entered by the keyboard alone, with names
that differ in the strength only and items sold in different units, while no box of the entry row moves. Synthetic items."""
from datetime import date, timedelta

from app.catalog import service as catalog
from app.purchasing.service import Purchasing
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

HEAD = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, invoice, typed] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async () => { const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); });
  const go = async (width, height) => {
    await p.setViewportSize({ width, height }); await p.goto('about:blank'); await p.goto(base + '/#/purchases/' + invoice);
    await p.waitForSelector('#pTabs .tab.on'); await p.evaluate(() => document.fonts.ready);
  };
  const row = (n) => p.locator('[data-purchase-line]').nth(n);
  const at = () => p.evaluate(() => { const a = document.activeElement; return a.dataset.field ? [[...document.querySelectorAll('[data-purchase-line]')].indexOf(a.closest('tr')), a.dataset.field] : [a.id]; });
  const out = {};
"""
TAIL = r"""
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""
ROWS = HEAD + r"""
  for (const [width, height] of [[1366, 768], [1600, 900]]) {
    await go(width, height);
    out[width] = await p.evaluate(() => {
      const pane = document.querySelector('.invoice-lines'), box = pane.getBoundingClientRect(), page = document.documentElement;
      const top = pane.querySelector('thead').getBoundingClientRect().bottom, inside = (r) => r.top >= top - 1 && r.bottom <= Math.min(box.bottom, innerHeight) + 1;
      return { rows: [...pane.querySelectorAll('[data-purchase-line]')].filter((r) => inside(r.getBoundingClientRect())).length,
        sideways: pane.scrollWidth - pane.clientWidth, page: [page.scrollHeight - innerHeight, page.scrollWidth - innerWidth] };
    });
  }
  // many open invoices: this one and «+ فاتورة شراء» are in sight on the title's line
  out.tabs = await p.evaluate(() => { const w = document.querySelector('#pTabs').getBoundingClientRect(); return ['.on', '.add'].map((x) => { const r = document.querySelector('#pTabs ' + x).getBoundingClientRect(); return r.left >= w.left - 1 && r.right <= w.right + 1; }); });
  // a line that is not the chosen one: its own text, its warning whole inside the pane, and nothing of the strip
  out.chosen = await p.locator('[data-chosen]').evaluateAll((all) => all.map((r) => r.rowIndex));
  out.second = await row(1).evaluate((r) => ({ text: r.innerText.replace(/\s+/g, ' '), boxes: [...r.querySelectorAll('input')].filter((i) => i.getClientRects().length).map((i) => i.dataset.field) }));
  out.warned = await row(2).evaluate((r) => { const s = r.querySelector('.pu-said .muted'), b = s.getBoundingClientRect(), w = r.closest('.invoice-lines').getBoundingClientRect(), i = r.querySelector('input').getBoundingClientRect();
    return { text: s.innerText, seen: b.height > 0 && b.left >= w.left && b.right <= w.right, underTheBoxes: b.top >= i.bottom - 1 }; });
  // the strip: the line pressed; Enter in the row passes it by; ↓ inside it goes to the same box of the next line, and it stays where it is
  const strip = () => p.locator('[data-chosen] .pstrip').boundingBox();
  await row(3).locator('.name').click(); out.pressed = await p.locator('[data-chosen] .pstrip').innerText();
  const place = await strip();
  await row(3).locator('[data-field="discount_bp"]').focus(); await p.keyboard.press('Enter'); out.enter = await at();
  await row(3).locator('[data-field="batch_no"]').focus(); await p.keyboard.type('B-4');
  await Promise.all([p.waitForResponse((r) => r.request().method() === 'PATCH'), p.keyboard.press('ArrowDown')]);
  await p.waitForFunction(() => document.activeElement.dataset.field === 'batch_no'); out.down = await at();
  out.still = JSON.stringify(await strip()) === JSON.stringify(place);
  for (let i = 0; i < 20; i++) await p.keyboard.press('ArrowDown');
  out.far = await at();
  out.inSight = await p.locator('[data-chosen]').evaluate((r) => { const b = r.getBoundingClientRect(), w = r.closest('.invoice-lines').getBoundingClientRect(); return b.top >= w.top && b.bottom <= w.bottom + 1; });
""" + TAIL
KEYS = HEAD + r"""
  await go(1366, 768);
  const boxes = () => p.evaluate(() => [...document.querySelectorAll('#qa [data-entry-field] :is(input, select), #qaQ, #qaAdd')].map((x) => { const r = x.getBoundingClientRect(); return `${x.id} ${r.x} ${r.y}`; }).join());
  await p.focus('#qaQ');
  const start = await boxes(); out.moved = [];
  const still = async (when) => { if (await boxes() !== start) out.moved.push(when); };
  for (const [name, qty, expiry, discount] of JSON.parse(typed)) {
    const lines = await p.locator('[data-purchase-line]').count();
    await p.keyboard.type(name); await p.waitForSelector('#qaRes [data-qa]'); await still('answers');
    await p.keyboard.press('Enter'); await p.waitForFunction(() => document.activeElement.id === 'qaQty'); await still('picked');
    await p.keyboard.type(qty); await p.keyboard.press('Enter'); await p.keyboard.type(expiry); await p.keyboard.press('Enter');
    await p.keyboard.type(discount); await still('typed'); await p.keyboard.press('Control+Enter');
    await p.waitForFunction((n) => document.querySelectorAll('[data-purchase-line]').length === n + 1 && document.activeElement.id === 'qaQ' && !document.activeElement.value, lines); await still('added');
  }
  out.last = await p.locator('[data-chosen]').evaluate((r) => { const b = r.getBoundingClientRect(), w = r.closest('.invoice-lines').getBoundingClientRect(); return [r.rowIndex, b.top >= w.top && b.bottom <= w.bottom + 1]; });
""" + TAIL


@needs_browser
class TestMoreItemsOnThePurchaseScreen(APICase):
    def setUp(self):
        super().setUp()
        self.service = Purchasing(self.db, self.s)
        self.invoice = self.service.create_manual(self.ctx, supplier_id=catalog.create_supplier(self.db, self.ctx, name="Synthetic Supplier"))
        self.good = (date.today() + timedelta(days=900)).isoformat()

    def item(self, name, strength, form, pack, unit, price):
        return catalog.create_item(self.db, self.ctx, {"name_en": name, "strength": strength, "dosage_form": form, "pack_size": pack,
                                                       "base_unit_name": unit, "public_price": price}, force=True)

    def lines(self):
        return self.service.get(self.ctx, self.invoice)["lines"]

    def test_the_rows_that_are_seen_what_each_says_and_the_strip(self):
        for n in range(40):
            item = self.item(f"Synthetic Item {n + 1:02d}", f"{n + 1} mg", "tab", 3, "شريط", 4000)
            self.service.add_line(self.ctx, self.invoice, {
                "item_id": item, "qty": n + 1, "public_price": 4000, "discount_bp": 2000,
                "expiry_date": (date.today() + timedelta(days=60)).isoformat() if n == 2 else self.good}, None, picked=True)
        for n in range(11):
            self.service.create_manual(self.ctx)
        out = run_node(self, ROWS, "owner", OWNER_PW, self.invoice, "")
        for width, rows in (("1366", 12), ("1600", 15)):
            with self.subTest(width):
                self.assertGreaterEqual(out[width]["rows"], rows, out[width])
                self.assertEqual((out[width]["sideways"], out[width]["page"]), (0, [0, 0]))
        self.assertEqual((out["tabs"], out["chosen"]), ([True, True], [1]))
        self.assertRegex(out["second"]["text"], r"Synthetic Item 02 · 2 mg · tab.*3 شريط")
        self.assertEqual(out["second"]["boxes"], ["qty", "bonus_qty", "public_price", "discount_bp", "tax_amount", "line_total", "expiry_date"])
        self.assertIn("صلاحية أقل من 3 شهور", out["warned"]["text"])
        self.assertEqual((out["warned"]["seen"], out["warned"]["underTheBoxes"]), (True, True))
        self.assertTrue(out["pressed"].startswith("سطر 4"), out["pressed"])
        self.assertEqual((out["enter"], out["down"], out["far"]), ([3, "tax_amount"], [4, "batch_no"], [24, "batch_no"]))
        self.assertEqual((out["still"], out["inSight"]), (True, True))
        self.assertEqual([line["batch_no"] for line in self.lines()[3:5]], ["B-4", None])

    def test_twenty_lines_by_the_keyboard_and_no_box_moves(self):
        kinds = [("5 mg", "tab", 3, "شريط"), ("10 mg", "tab", 3, "شريط"), ("20 mg", "tab", 2, "شريط"), ("10 mg", "syrup", 1, "علبة"), ("10 mg", "amp", 5, "أمبول")]
        made = [(self.item(f"{name} {strength} {form}", strength, form, pack, unit, 3000 + 100 * i), f"{name} {strength} {form}", 3000 + 100 * i)
                for name in ("Zelmor", "Zelmora", "Zelmorin", "Zelmorex") for i, (strength, form, pack, unit) in enumerate(kinds)]
        out = run_node(self, KEYS, "owner", OWNER_PW, self.invoice,
                       __import__("json").dumps([[name, str(n + 1), "1229", "25"] for n, (_, name, _) in enumerate(made)]))
        self.assertEqual(out["moved"], [])
        self.assertEqual(out["last"], [20, True])                                       # the line just added is the chosen one, in sight
        self.assertEqual([(x["item_id"], x["qty"], x["public_price"], x["discount_bp"], x["expiry_date"], x["line_total"]) for x in self.lines()],
                         [(item, n + 1, price, 2500, "2029-12-31", price * 3 // 4 * (n + 1)) for n, (item, _, price) in enumerate(made)])


if __name__ == "__main__":
    import unittest
    unittest.main()
