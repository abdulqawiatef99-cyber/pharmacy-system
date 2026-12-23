"""More items of the sale invoice on the screen (owner 23/12/2026: «فاتورة المبيعات تستوعب عدد اصناف اكتر»): one text row for each
item. Three whole lines were seen at 1366 x 768 and five at 1600 x 900; now at least twelve and fifteen. What else is known of a
line (balance, cost, lots, its note, its card) stands in one strip under the rows for the line he is on, and the strip keeps its
place. The name with its strength is never cut, a refusal stays in the row, and a phone keeps its cards. Synthetic data only."""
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

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async () => {
    const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 }));
  });
  const errors = [], out = { errors, sizes: {} };
  p.on('pageerror', (e) => errors.push(String(e)));
  const seen = () => p.evaluate(() => {
    const pane = document.querySelector('#posCart .invoice-lines'), v = pane.getBoundingClientRect(), head = document.querySelector('#posCart thead').getBoundingClientRect();
    const top = head.height ? head.bottom : v.top, foot = Math.min(v.bottom, innerHeight), rows = [...document.querySelectorAll('#posCart tbody tr')];
    const cut = rows.filter((r) => { const b = r.querySelector('.name-line b bdi'), c = r.querySelector('.c-name').getBoundingClientRect(), x = b.getBoundingClientRect(); return b.scrollWidth > b.clientWidth + 1 || x.left < c.left - 1 || x.right > c.right + 1; });
    return { whole: rows.filter((r) => { const b = r.getBoundingClientRect(); return b.top >= top - 1 && b.bottom <= foot + 1; }).length, cut: cut.length, sideways: pane.scrollWidth - pane.clientWidth, page: document.documentElement.scrollWidth - innerWidth };
  });
  const strip = () => p.evaluate(() => { const s = [...document.querySelectorAll('#posCart .line-more')].filter((x) => x.getClientRects().length); const r = s[0]?.getBoundingClientRect(); return { n: s.length, at: r && [Math.round(r.top), Math.round(r.height)], text: s[0]?.innerText.replace(/\s+/g, ' ').trim() }; });
  for (const [w, h] of [[1366, 768], [1600, 900]]) {
    await p.setViewportSize({ width: w, height: h });
    await p.goto(base + '/#/pos'); await p.reload(); await p.waitForSelector('#posCart tbody tr:nth-child(20)'); await p.waitForTimeout(300);
    out.sizes[w] = await seen();
  }
  await p.setViewportSize({ width: 1366, height: 768 }); await p.waitForTimeout(200);
  out.last = await strip();                                                // nothing chosen: the strip speaks of the last one added
  await p.focus('#posQ'); for (let i = 0; i < 21; i++) await p.keyboard.press('ArrowUp');
  await p.waitForTimeout(150); out.first = await strip();
  out.chosen = await p.evaluate(() => document.querySelector('#posCart tr.sel .name-line b bdi').innerText);
  out.still = (await seen()).whole;
  await p.keyboard.press('ArrowDown'); await p.waitForTimeout(150); out.next = await strip();
  out.refusal = await p.evaluate(() => { const b = document.querySelector('#posCart .refusal'), r = b.getBoundingClientRect(), c = b.closest('td').getBoundingClientRect(); return [b.innerText.trim(), b.scrollWidth <= b.clientWidth + 1, r.left >= c.left - 1]; });
  // by the keyboard, a quantity and a discount are typed in the row itself, and it stays where it is
  const at = () => p.evaluate(() => Math.round(document.querySelector('#posCart tbody tr:nth-child(3)').getBoundingClientRect().top));
  const before = await at();
  await p.locator('#posCart tbody tr:nth-child(3) [data-qp]').fill('2'); await p.keyboard.press('Enter'); await p.waitForTimeout(500);
  out.typed = [await p.inputValue('#posCart tbody tr:nth-child(3) [data-qp]'), (await at()) - before];
  // the answers of the search open over the invoice, down to the edge of the screen, however many rows the tabs take
  for (let i = 0; i < 7; i++) { await p.keyboard.press('Insert'); await p.waitForFunction((n) => document.querySelectorAll('[data-tab]').length === n, i + 2); }
  await p.fill('#posQ', 'Row'); await p.waitForFunction(() => document.querySelectorAll('#posRes .res').length === 8);
  out.answers = await p.evaluate(() => { const v = document.querySelector('#posRes').getBoundingClientRect(); return [[...document.querySelectorAll('#posRes .res')].filter((r) => r.getBoundingClientRect().bottom <= v.bottom + 1).length, v.bottom <= innerHeight]; });
  await p.keyboard.press('Escape'); await p.locator('[data-tab]').first().click(); await p.waitForSelector('#posCart tbody tr:nth-child(20)');
  await p.setViewportSize({ width: 390, height: 844 }); await p.waitForTimeout(300);
  out.phone = await p.evaluate(() => { const r = document.querySelector('#posCart tbody tr:nth-child(5)'); return [r.offsetHeight, [...r.querySelectorAll('.strip-only')].filter((x) => x.getClientRects().length).length]; });
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class RowsOnTheScreen(APICase):
    def test_twelve_rows_at_the_counter_and_fifteen_on_the_wide_screen(self):
        sales, items = Sales(self.db), []
        with self.db.transaction():
            for i in range(21):
                item = cat.create_item(self.db, self.ctx, {"name_en": f"Row{i:02d} medicine {i * 5 + 5}mg 30 tab", "name_ar": f"دواء صف {i} أقراص طويلة الاسم جدًا", "pack_size": 3,
                                                           "base_unit_name": "شريط", "public_price": 3000 + 100 * i, "sale_note": "بعد الأكل" if i == 0 else None}, force=True)
                batch = inv.get_or_create_batch(self.db, self.ctx, item, f"B{i}", (local_today() + timedelta(days=400 + i)).isoformat())
                inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=30, batch_id=batch, movement_type="purchase", unit_cost=Decimal("5"))
                items.append((item, batch))
        CashDrawer(self.db).open(self.ctx, 0)
        sid = sales.create(self.ctx)
        for item, _ in items:
            sales.add_line(self.ctx, sid, item, packs=1)
        with self.db.transaction():                      # what was on the shelf of one line went on another invoice
            inv.post_movement(self.db, self.ctx, item_id=items[18][0], qty_delta=-30, batch_id=items[18][1], movement_type="adjustment", unit_cost=Decimal("5"))
        out = run_node(self, SCRIPT, "owner", OWNER_PW)
        self.assertEqual(out["errors"], [])
        for width, least in (("1366", 12), ("1600", 15)):
            size = out["sizes"][width]
            self.assertGreaterEqual(size["whole"], least, out["sizes"])
            self.assertEqual((size["cut"], size["sideways"], size["page"]), (0, 0, 0), f"{width}: {size}")
        self.assertEqual([out[k]["n"] for k in ("last", "first", "next")], [1, 1, 1])
        self.assertEqual(out["last"]["at"], out["first"]["at"])
        self.assertEqual(out["last"]["at"], out["next"]["at"], "the strip moved with the line")
        self.assertIn("ROW00", out["chosen"].upper())
        self.assertIn("بعد الأكل", out["first"]["text"])
        self.assertIn("الرصيد", out["first"]["text"])
        self.assertGreaterEqual(out["still"], 12)
        self.assertEqual(out["refusal"], ["✕ الكمية غير متاحة", True, True])
        self.assertEqual(out["typed"], ["2", 0])
        self.assertGreaterEqual(out["answers"][0], 7)                 # two of the eight, before
        self.assertTrue(out["answers"][1], "the answers go under the edge of the screen")
        self.assertEqual(out["phone"][1], 0)
        self.assertLessEqual(out["phone"][0], 140)
