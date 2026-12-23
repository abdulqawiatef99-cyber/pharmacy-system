"""The sale screen on a phone: measured in a real browser, at 390px and at 1280x1024.

«قرار المدير والنماذج، المالك لسه ماجربوش». Before this patch, at 390x650 with six lines, the cart table was
740px wide inside a 352px pane: the quantity cell sat at x -18..164, the price at -78..-18, the discount at
-263..-154, the line total at -324..-263 and ✕ at -369..-324, all behind a horizontal scroll, and the cashier read
the name column only. The −/+ buttons were 36x18, ✕ 29x18, the discount fields 72x32 and «إتمام البيع» 111x36.

These tests measure the phone screen after the change: every cell of a line inside the pane (no sideways scroll),
every control at least 44x44 and reachable (its own centre hits it), the total and «إتمام البيع» on screen without
scrolling past the list, and nothing covering anything.

The last two keep the counter PC as it was. Every style of this change is inside one phone media query, so what could
reach the counter is what the script does: the shortage book's button that moves to the tab row, and the item's name
that opens its card. Both are asked for by behaviour, on a fresh load at 1280x1024 and after a window is dragged from
390 to 1280. No stored picture of boxes: the same screen is a few pixels wider with another machine's fonts.
"""
import json
from datetime import date, timedelta
from decimal import Decimal

from app.catalog import service as catalog
from app.inventory import service as inventory
from app.purchasing.service import Purchasing
from app.sales.service import Sales
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async () => {
    const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 }));
  });
  // one read of the screen: the cells of a line, every control, and where the money and the finish button sit
  const look = () => p.evaluate(() => {
    const box = (el) => { const r = el.getBoundingClientRect();
      return { x: Math.round(r.left), y: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height),
               right: Math.round(r.right), bottom: Math.round(r.bottom) }; };
    const pane = document.querySelector('#posCart .invoice-lines');
    const pr = pane.getBoundingClientRect();
    const rows = [...document.querySelectorAll('table.cart tbody tr')];
    const ctrls = [...document.querySelectorAll('.pos button, .pos input, .pos select, .pos a, .pos summary')]
      .filter((el) => el.getClientRects().length);
    const small = ctrls.map((el) => ({ el, b: el.getBoundingClientRect() }))
      .filter(({ b }) => b.width > 0 && b.height > 0 && (b.width < 44 || b.height < 44))
      .map(({ el, b }) => `${el.tagName}#${el.id}.${(el.className || '').toString().slice(0, 24)} `
                        + `${Math.round(b.width)}x${Math.round(b.height)} ${(el.innerText || el.value || '').trim().slice(0, 16)}`);
    // a control is reachable when its own centre hits it: nothing is drawn over it. A control inside a scrolling
    // pane is only judged when its centre is inside that pane (a line scrolled out of the cart is not "covered").
    const clipped = (el) => {
      const b = el.getBoundingClientRect();
      const cx = b.left + b.width / 2, cy = b.top + b.height / 2;
      for (let a = el.parentElement; a && a !== document.body; a = a.parentElement) {
        if (a.tagName === 'DETAILS' && !a.open) return true;              // inside a menu that is closed
        const s = getComputedStyle(a);
        if (s.overflow === 'visible' && s.overflowX === 'visible' && s.overflowY === 'visible') continue;
        const r = a.getBoundingClientRect();
        if (cx < r.left || cx > r.right || cy < r.top || cy > r.bottom) return true;
      }
      return false;
    };
    const unreachable = ctrls.filter((el) => {
      const b = el.getBoundingClientRect();
      if (!b.width || !b.height || b.top < 0 || b.bottom > innerHeight) return false;   // off screen is not covered
      if (clipped(el)) return false;                                                   // scrolled out, not covered
      const hit = document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2);
      if (hit && hit.closest && hit.closest('#toast')) return false;                   // a message on its way out
      return !hit || !(el === hit || el.contains(hit) || hit.contains(el));
    }).map((el) => `${el.tagName}#${el.id}.${(el.className || '').toString().slice(0, 24)}`);
    const bar = document.querySelector('.pos-bar');
    const br = bar.getBoundingClientRect();
    const overlaps = (a, b) => Math.min(a.right, b.right) - Math.max(a.left, b.left) > 0.5
      && Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) > 0.5;
    const due = document.querySelector('.sum.due');
    const done = document.querySelector('#posDone');
    const inside = (el) => { const r = el.getBoundingClientRect();
      return r.width > 0 && r.height > 0 && r.top >= -0.5 && r.bottom <= innerHeight + 0.5; };
    const wholeLine = rows.filter((row) => { const r = row.getBoundingClientRect();
      return r.top >= pr.top - 0.5 && r.bottom <= pr.bottom + 0.5; }).length;
    return {
      vw: innerWidth, vh: innerHeight,
      docScrollW: document.documentElement.scrollWidth,
      paneW: Math.round(pr.width), paneScrollW: pane.scrollWidth,
      paneBox: { x: Math.round(pr.left), right: Math.round(pr.right), y: Math.round(pr.top), bottom: Math.round(pr.bottom) },
      rows: rows.length, wholeLines: wholeLine,
      rowH: rows.length ? Math.round(rows[0].getBoundingClientRect().height) : 0,
      cells: rows.length ? [...rows[0].children].map((td) => ({ box: box(td), shown: !!td.getClientRects().length,
        name: (td.className.match(/\bc-(\w+)/) || [])[1] || '',
        label: getComputedStyle(td, '::before').content.replace(/^"|"$/g, ''),
        text: td.innerText.replace(/\s+/g, " ").trim().slice(0, 160) })) : [],
      cellsOutside: rows.flatMap((row) => [...row.children]).filter((td) => td.getClientRects().length).filter((td) => {
        const r = td.getBoundingClientRect(); return r.left < pr.left - 0.5 || r.right > pr.right + 0.5; }).length,
      due: inside(due) ? box(due) : null, dueText: due.innerText.replace(/\s+/g, " ").trim(),
      done: inside(done) ? box(done) : null, doneText: done.innerText.replace(/\s+/g, " ").trim(),
      barOnRows: rows.map((row) => { const r = row.getBoundingClientRect();
        return { left: Math.max(r.left, pr.left), right: Math.min(r.right, pr.right),
                 top: Math.max(r.top, pr.top), bottom: Math.min(r.bottom, pr.bottom) }; })
        .filter((r) => r.bottom > r.top && overlaps(r, br)).length,
      small, unreachable,
      controls: ctrls.length,
      // where the shortage book's button stands: its row, and what is drawn just before and after it there
      book: (() => { const k = document.querySelector('#posBook'); const say = (n) => n ? `${n.tagName}#${n.id}` : '';
        return { inTabs: !!k.closest('.tabs'), row: say(k.parentElement) + '.' + k.parentElement.className,
                 before: say(k.previousElementSibling), after: say(k.nextElementSibling), chip: k.className }; })(),
      cardButtons: [...document.querySelectorAll('#posCart button[data-pos-card]')].filter((x) => x.getClientRects().length).length,
      nameTitle: (document.querySelector('#posCart .name-line') || {}).title || '',
    };
  });
  const shot = async (name) => { try { await p.screenshot({ path: name }); } catch (e) {} };
  const out = {};
  for (const [name, width, height] of [['phone', 390, 650], ['phoneTall', 390, 844], ['desk', 1280, 1024]]) {
    await p.setViewportSize({ width, height });
    await p.goto(base + '/#/pos');
    await p.reload();                     // a fresh document per size: the screen is measured as it loads, not as the last size left it
    await p.waitForSelector('#posQ');
    for (const q of ['Probe Item 00', 'Probe Item 01', 'Probe Item 02']) {
      await p.fill('#posQ', q);
      await p.waitForSelector('#posRes button');
      await p.click('#posRes button');
      await p.waitForTimeout(300);
    }
    // a discount on the first line, typed the way the cashier types it
    const damt = await p.$('[data-damt]');
    if (damt) { await p.fill('[data-damt]', '1'); await p.press('[data-damt]', 'Tab'); await p.waitForTimeout(500); }
    // the toast of the last save is a message that fades; measuring under it would read it as a cover
    await p.waitForFunction(() => { const t = document.querySelector('#toast');
      return !t || !t.offsetParent || !t.innerText.trim(); }, null, { timeout: 8000 }).catch(() => {});
    await p.evaluate(() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))));
    out[name] = await look();
    if (process.env.SHOT_DIR) await shot(`${process.env.SHOT_DIR}/${name}.png`);
    // the name of a line: the way into its card on the phone, plain text on the counter
    const open = () => p.evaluate(() => document.querySelectorAll('dialog[open]').length);
    await p.locator('#posCart .name-line').first().click();
    await p.waitForTimeout(700);
    out[name].opened = await open();
    await p.keyboard.press('Escape');
    await p.waitForTimeout(200);
  }
  // a window dragged from the phone's width to the counter's, with no reload
  await p.setViewportSize({ width: 390, height: 650 });
  await p.reload();
  await p.waitForSelector('#posBook', { state: 'attached' });
  await p.waitForTimeout(400);
  await p.setViewportSize({ width: 1280, height: 1024 });
  await p.waitForTimeout(400);
  out.dragged = await p.evaluate(() => { const k = document.querySelector('#posBook'); const say = (n) => n ? `${n.tagName}#${n.id}` : '';
    return { inTabs: !!k.closest('.tabs'), row: say(k.parentElement) + '.' + k.parentElement.className,
             before: say(k.previousElementSibling), after: say(k.nextElementSibling), chip: k.className }; });
  // the counter: leave the sale and come back, with no reload. The book is still there, in its own place
  const book = () => p.evaluate(() => { const k = document.querySelector('#posBook');
    return { shown: !!k && !!k.getClientRects().length, inTabs: !!k && !!k.closest('.tabs') }; });
  await p.evaluate(() => { location.hash = '#/items'; });
  await p.waitForSelector('#posBook', { state: 'detached' });
  await p.evaluate(() => { location.hash = '#/pos'; });
  await p.waitForSelector('#posBook', { state: 'attached' });
  await p.waitForTimeout(400);
  out.back = await book();
  // a window made narrower, then wider again, with no redraw of the lines: the name follows the width of the moment
  const press = async () => {
    await p.locator('#posCart .name-line').first().click();
    await p.waitForTimeout(600);
    const n = await p.evaluate(() => document.querySelectorAll('dialog[open]').length);
    await p.keyboard.press('Escape');
    await p.waitForTimeout(200);
    return n;
  };
  await p.setViewportSize({ width: 390, height: 650 });
  await p.waitForTimeout(300);
  out.narrowed = await press();
  await p.setViewportSize({ width: 1280, height: 1024 });
  await p.waitForTimeout(300);
  out.widened = await press();
  // the E-Stock look on the phone: more columns, in another order
  await p.evaluate(async () => { await fetch('/api/me/prefs', { method: 'PUT',
    headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' },
    body: JSON.stringify({ estock_preview: 'on' }) }); });
  await p.setViewportSize({ width: 390, height: 650 });
  await p.reload();
  await p.waitForSelector('#posCart .name-line');
  await p.waitForTimeout(500);
  out.estock = await look();
  out.estock.on = await p.evaluate(() => document.body.dataset.estock !== undefined);
  const dock = () => p.evaluate(() => ({ links: document.querySelectorAll('#estockDock a').length,
    shown: !!document.querySelector('#estockDock').getClientRects().length }));
  out.dockSale = await dock();
  out.hint = await p.evaluate(() => document.querySelector('#posQ').placeholder);
  await p.evaluate(() => { location.hash = '#/items'; });
  await p.waitForSelector('#posCart', { state: 'detached' });
  out.dockItems = await dock();
  await p.evaluate(() => { location.hash = '#/pos'; });
  await p.waitForSelector('#posCart .name-line');
  await p.waitForTimeout(400);
  // the same lines on the counter's width, with no redraw: the stock is said once, in its own column
  const stock = () => p.evaluate(() => ({ beside: !!document.querySelector('#posCart .line-stock').getClientRects().length,
    column: !!document.querySelector('#posCart td.c-stock').getClientRects().length }));
  out.stockPhone = await stock();
  await p.setViewportSize({ width: 1280, height: 1024 });
  await p.waitForTimeout(300);
  out.stockDesk = await stock();
  out.dockDesk = await dock();
  out.hintDesk = await p.evaluate(() => document.querySelector('#posQ').placeholder);
  if (process.env.SHOT_DIR) await shot(`${process.env.SHOT_DIR}/estock-phone.png`);
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestTheSaleScreenOnAPhone(APICase):
    measured = None          # one browser run for the whole class: every test reads the same measurements

    def setUp(self):
        super().setUp()
        if type(self).measured is None:
            type(self).measured = self.measure()
        self.out = self.measured

    def measure(self):
        Sales(self.db).create(self.ctx)
        purchase = Purchasing(self.db, self.s)
        supplier = catalog.create_supplier(self.db, self.ctx, name="Synthetic Supplier")
        purchase.create_manual(self.ctx, supplier_id=supplier)
        expiry = (date.today() + timedelta(days=730)).isoformat()
        for i in range(12):
            item = catalog.create_item(self.db, self.ctx, {
                "name_en": f"Probe Item {i:02}", "pack_size": 2, "public_price": 1000,
                "name_ar": "أموكسيسيلين ٥٠٠ مجم كبسولات — علبة ٢٠ كبسولة" if i == 0 else ""})
            with self.db.transaction():
                batch = inventory.get_or_create_batch(self.db, self.ctx, item, "B1", expiry)
                inventory.post_movement(self.db, self.ctx, item_id=item, qty_delta=20, batch_id=batch,
                                        movement_type="purchase", unit_cost=Decimal("5"))
        return run_node(self, SCRIPT, "owner", OWNER_PW)

    def test_every_line_is_readable_without_sideways_scrolling(self):
        o = self.out["phone"]
        self.assertEqual(o["paneScrollW"], o["paneW"], f"the pane scrolls sideways: {o['paneW']} wide, {o['paneScrollW']} of content")
        self.assertEqual(o["docScrollW"], o["vw"], o)
        self.assertEqual(o["cellsOutside"], 0, o["cells"])
        self.assertEqual(o["rows"], 3, o)
        # the seven cells of a line are all there, and each one says what it is
        self.assertEqual(len(o["cells"]), 7, o["cells"])
        texts = [c["text"] for c in o["cells"]]
        self.assertIn("PROBE ITEM", texts[0], o["cells"])
        self.assertIn("علبة", texts[1], o["cells"])          # the quantity, its unit and −/+
        for i in (2, 5):                                      # price and line total are figures
            self.assertRegex(texts[i], r"^\d+\.\d\d$", o["cells"])
        self.assertEqual(texts[2], texts[5], "one unit at that price is that total")

    def test_no_control_is_smaller_than_44(self):
        for name in ("phone", "phoneTall"):
            o = self.out[name]
            self.assertEqual(o["small"], [], f"{name}: controls under 44x44")
            self.assertEqual(o["unreachable"], [], f"{name}: controls with something drawn over them")

    def test_the_total_and_the_finish_button_stay_on_screen(self):
        for name in ("phone", "phoneTall"):
            o = self.out[name]
            self.assertIsNotNone(o["due"], f"{name}: the total is not on screen: {o}")
            self.assertIsNotNone(o["done"], f"{name}: «إتمام البيع» is not on screen: {o}")
            self.assertIn("المطلوب", o["dueText"], o)
            self.assertIn("إتمام البيع", o["doneText"], o)
            self.assertEqual(o["barOnRows"], 0, f"{name}: the payment bar covers an invoice line: {o}")
        # a whole line on the phone and on the small one, with a long Arabic name and a discount on it
        for name in ("phone", "phoneTall"):
            self.assertGreaterEqual(self.out[name]["wholeLines"], 1, self.out[name])

    def test_the_counter_screen_keeps_its_own_ways(self):
        """1280x1024 is the counter PC: the book beside the search, the card button on the line, a name that is text."""
        o = self.out["desk"]
        self.assertEqual(o["paneScrollW"], o["paneW"], o)
        self.assertEqual(o["barOnRows"], 0, o)
        self.assertFalse(o["book"]["inTabs"], o["book"])
        self.assertNotIn("pos-book-tab", o["book"]["chip"], o["book"])
        self.assertEqual(o["cardButtons"], 1, "in the strip, for the line he is on (owner 23/12/2026: one text row for each item)")
        self.assertEqual((o["opened"], o["nameTitle"]), (0, ""), "a click on a name opens nothing on the counter")
        phone = self.out["phone"]
        self.assertTrue(phone["book"]["inTabs"], phone["book"])
        self.assertEqual((phone["cardButtons"], phone["opened"]), (0, 1), "on the phone the name opens the card")

    def test_a_window_dragged_to_the_counter_width_puts_the_book_back(self):
        self.assertEqual(self.out["dragged"], self.out["desk"]["book"])

    def test_the_book_is_still_there_after_the_screen_is_drawn_again(self):
        """Codex, #893: the place the button returns to was learnt once, from a row that is gone after a redraw."""
        self.assertEqual(self.out["back"], {"shown": True, "inTabs": False})

    def test_the_name_follows_the_width_at_the_press(self):
        """Codex, #893: a window narrowed or widened after the lines were drawn."""
        self.assertEqual((self.out["narrowed"], self.out["widened"]), (1, 0))

    def test_the_estock_look_keeps_every_figure_in_its_own_place(self):
        """Codex, #893: the E-Stock look adds columns and reorders them; by position the expiry took the quantity's place."""
        o = self.out["estock"]
        self.assertTrue(o["on"], "the E-Stock look is on in this part")
        self.assertEqual(o["paneScrollW"], o["paneW"], o)
        self.assertEqual(o["cellsOutside"], 0, o["cells"])
        shown = {c["name"]: c for c in o["cells"] if c["shown"]}
        self.assertEqual(set(shown), {"name", "qty", "price", "exp", "disc", "total", "rm"}, o["cells"])
        self.assertIn("PROBE ITEM", shown["name"]["text"], o["cells"])
        self.assertIn("الرصيد", shown["name"]["text"], "the column that shows the stock is not on the card")
        self.assertIn("علبة", shown["qty"]["text"], o["cells"])
        for name, label in (("price", "السعر"), ("total", "الإجمالي")):
            self.assertRegex(shown[name]["text"], r"^\d+\.\d\d$", o["cells"])
            self.assertEqual(shown[name]["label"], label)
        self.assertEqual(shown["exp"]["label"], "الصلاحية")
        self.assertRegex(shown["exp"]["text"], r"^\d\d/\d{4}")      # month and year, as on the box
        self.assertLess(shown["name"]["box"]["y"], shown["qty"]["box"]["y"])
        self.assertLess(shown["qty"]["box"]["y"], shown["total"]["box"]["y"])
        self.assertEqual(o["small"], [], "controls under 44x44")

    def test_the_estock_row_leaves_the_sale_on_a_phone_and_only_there(self):
        self.assertFalse(self.out["dockSale"]["shown"], "the row takes its height from the invoice")
        for where in ("dockItems", "dockDesk"):
            self.assertTrue(self.out[where]["shown"] and self.out[where]["links"], (where, self.out[where]))

    def test_the_search_field_says_what_it_takes_when_its_words_are_hidden(self):
        self.assertEqual((self.out["hint"], self.out["hintDesk"]), ("صنف أو باركود", ""))

    def test_the_stock_figure_is_said_once_at_any_width(self):
        """Codex, #893: a window narrowed after the lines were drawn must not lose it."""
        self.assertEqual(self.out["stockPhone"], {"beside": True, "column": False})
        self.assertEqual(self.out["stockDesk"], {"beside": False, "column": True})
