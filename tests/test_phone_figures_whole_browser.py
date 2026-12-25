"""No figure is cut by the edge of a phone (the owner's tester, 24/12/2026): a day's cash of 55,151.59 was read as 51.59 in «يوم بيوم», a difference
of 1,219.06 as .06 in the cost's page, and the list of invoices showed no amount at all. A table wider than the glass is read as cards, each figure
with the name of its column; one that fits, and every table at the counter, stays a table. Every screen of the program is opened on a small invented
pharmacy at the two widths, and the list of screens is the program's own, so a new one is opened too."""
import json

from app.finance import money
from tests.helpers import DBTestCase, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_days_on_every_screen_browser import PW
from tests import test_days_on_every_screen_browser as days

ENTER = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, list] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.route('**/api/system/update', (r) => r.fulfill({ json: { version: '1.0', installed: null, latest: null, channel: 'develop', available: false } }));   // not GitHub's business
  await p.evaluate(async () => { const m = await (await fetch('/api/me')).json(); localStorage.setItem(`tour:${m.organization.id}:${m.user.id}`, JSON.stringify({ all: 1 })); });
  const errors = []; p.on('pageerror', (e) => errors.push(e.message));
"""
LEAVE = r"""
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""

EVERY = ENTER + r"""
  // every figure in sight of the page: whole inside the glass and inside each box that scrolls sideways, or it is written down (a supplier's name in its
  // picker, .spIn, is no figure)
  const look = () => {
    const bad = [], w = document.createTreeWalker(document.querySelector('#app'), NodeFilter.SHOW_TEXT); let n = 0;
    for (let t; (t = w.nextNode());) {
      const el = t.parentElement;
      if (!/\d/.test(t.data) || !el.getClientRects().length || el.closest('option, script, style')) continue;
      let left = 0, right = innerWidth; n++;
      for (let a = el; a.id !== 'app'; a = a.parentElement) if (getComputedStyle(a).overflowX !== 'visible') { const q = a.getBoundingClientRect().left + a.clientLeft; left = Math.max(left, q); right = Math.min(right, q + a.clientWidth); }
      const r = document.createRange(); r.selectNodeContents(t);
      if ([...r.getClientRects()].some((b) => b.width > 1 && (b.left < left - 1 || b.right > right + 1))) bad.push(t.data.trim().slice(0, 30));
    }
    for (const i of document.querySelectorAll('#app input:not(.spIn)')) if (/\d/.test(i.value) && i.clientWidth && i.scrollWidth > i.clientWidth + 1) bad.push(`[${i.value}]`);
    return [n, bad.length, bad.slice(0, 4)];
  };
  // a figure and its Arabic words, read from the right, line by line, say what is written: «29 علبة + 2 وحدة» stood as «علبة + 2 وحدة 29»
  const turned = () => {
    const bad = [], w = document.createTreeWalker(document.querySelector('#app'), NodeFilter.SHOW_TEXT);
    for (let t; (t = w.nextNode());) {
      if (!/\d/.test(t.data) || !/[\u0621-\u064a]/.test(t.data) || /[a-z]/i.test(t.data) || !t.parentElement.getClientRects().length || t.parentElement.closest('option, script, style')) continue;
      const at = [...t.data.matchAll(/\S*[\d\u0621-\u064a]\S*/g)].map((m) => { const r = document.createRange(); r.setStart(t, m.index); r.setEnd(t, m.index + m[0].length); return [m[0], r.getBoundingClientRect()]; });
      const read = [...at].sort(([, a], [, b]) => Math.abs(a.top - b.top) > a.height / 2 ? a.top - b.top : b.right - a.right).map(([word]) => word).join(' ');
      if (read !== at.map(([word]) => word).join(' ')) bad.push(`${t.data.trim().slice(0, 40)}: ${read.slice(0, 40)}`);
    }
    return bad;
  };
  // the sign of a figure stands at the left of its digits, with a word behind the figure too: «-1,234.56 ج», «− 2 وحدة»
  const signs = () => {
    const first = (b) => document.createTreeWalker(b, NodeFilter.SHOW_TEXT).nextNode(), left = (t, i) => { const r = document.createRange(); r.setStart(t, i); r.setEnd(t, i + 1); return r.getBoundingClientRect().left; };
    const all = [...document.querySelectorAll('#app :is(.totals, td.num) b')].filter((b) => b.getClientRects().length && /^[-\u2212+]/.test(b.textContent.trim()));
    return [all.filter((b) => /[\u0621-\u064a]/.test(b.textContent)).length, all.filter((b) => { const t = first(b), digit = t.data.search(/\d/); return digit < 0 || left(t, t.data.search(/\S/)) >= left(t, digit); }).map((b) => b.textContent.trim().slice(0, 40))];
  };
  const out = { cut: {}, turned: {}, signs: {}, signed: 0, wider: {}, figures: 0, errors };
  for (const width of [1366, 390, 360]) {                   // at the counter only the order is asked: a line that a phone breaks in two stands whole there
    await p.setViewportSize({ width, height: 844 }); await p.goto(base + '/#/home'); await p.reload(); await p.waitForSelector('#app h1, #app h2');
    for (const screen of JSON.parse(list)) {
      await p.evaluate((h) => { location.hash = h; }, '#/' + screen); await p.waitForLoadState('networkidle', { timeout: 5000 }).catch(() => {}); await p.waitForTimeout(150);
      const wrong = await p.evaluate(turned); if (wrong.length) out.turned[`${width} ${screen}`] = wrong.slice(0, 4);
      const [signed, behind] = await p.evaluate(signs); out.signed += signed; if (behind.length) out.signs[`${width} ${screen}`] = behind.slice(0, 4);
      if (width > 700) continue;
      const [n, cut, some] = await p.evaluate(look); out.figures += n; if (cut) out.cut[`${width} ${screen}`] = [cut, ...some];
      const wider = await p.evaluate(() => document.documentElement.scrollWidth - innerWidth); if (wider > 0) out.wider[`${width} ${screen}`] = wider;       // a phone draws the whole screen askew for it
    }
  }
""" + LEAVE

SHAPES = ENTER + r"""
  const out = { errors };
  const go = async (hash, sel) => { await p.goto(base + '/' + hash); await p.reload(); await p.waitForSelector(sel); await p.waitForLoadState('networkidle').catch(() => {}); await p.waitForTimeout(250); };
  const at = (sel) => p.evaluate((s) => { const el = document.querySelector(s), r = el.getBoundingClientRect(); return r.width > 0 && r.left >= 0 && r.right <= innerWidth; }, sel);
  await p.setViewportSize({ width: 390, height: 844 });
  // ---- the day by day table: each figure of the first day, with the name of its column
  await go('#/reports', '#rSales table.cards');
  out.day = await p.evaluate(() => [...document.querySelector('#rSales table.cards tbody tr').cells].map((td) => [getComputedStyle(td, '::before').content, td.textContent]));
  // ---- the list of items: all of them are chosen by one tick, a column the owner closed stays closed, and a press opens the item
  await go('#/items', '#itTable.cards tbody tr');
  out.all = await at('#selAll'); out.words = await p.evaluate(() => getComputedStyle(document.querySelector('#selAll').closest('th'), '::after').content);
  await p.click('#selAll'); out.chosen = await p.evaluate(() => [document.querySelectorAll('[data-sel]:checked').length, document.querySelectorAll('[data-sel]').length]); await p.click('#selAll');
  await p.evaluate(() => { document.querySelector('#itColsBox details').open = true; }); await p.click('#itColsBox [data-ci]'); await p.waitForTimeout(400);
  out.closed = await p.evaluate(() => { const td = document.querySelector('#itTable tbody tr').cells[2]; return [td.hidden, td.getClientRects().length]; });
  // ---- the purchases are still put in order by the head of a column
  await go('#/purchases', '#puBox table.cards [data-sk=total]'); await p.click('[data-ip=month], #puRange button:last-child').catch(() => {}); await p.waitForTimeout(400);
  const totals = () => p.evaluate(() => [...document.querySelectorAll('#puBox tbody tr')].map((tr) => parseFloat(tr.cells[6].textContent.replace(/,/g, '')) || 0));
  out.sortable = await at('#puBox [data-sk=total]'); await p.click('#puBox [data-sk=total]'); await p.waitForTimeout(200); out.down = await totals();
  await p.click('#puBox [data-sk=total]'); await p.waitForTimeout(200); out.up = await totals();
  // ---- a table of every shape: a row that is hidden, one that agrees, a loss, a head over the row, a foot with its total, a part that opens later
  await go('#/me', '#app h1');
  await p.evaluate(() => { document.querySelector('#app').innerHTML = `<section class="panel"><div id="late" hidden><table id="shape" class="cnt-diff"><thead><tr><th>الصنف</th><th>الرصيد في البرنامج اليوم</th><th>قيمة الرصيد بالتكلفة</th><th>الفرق في الشهر</th></tr></thead>
    <tbody><tr><td>Synthetic Item</td><td>12</td><td class="num">1,219,155.25</td><td class="num">-1,219.06</td></tr><tr class="same"><td>Same</td><td>1</td><td class="num">1.00</td><td class="num">0.00</td></tr><tr hidden><td>Hidden</td><td>1</td><td class="num">1.00</td><td class="num">0.00</td></tr></tbody>
    <tfoot><tr><th>الإجمالي</th><th></th><th class="num">1,219,155.25</th><th class="num">-1,219.06</th></tr></tfoot></table></div>
    <table id="fits"><thead><tr><th>البند</th><th>المبلغ</th></tr></thead><tbody><tr><td>إيجار</td><td class="num">500.00</td></tr></tbody></table></section>`; });
  await p.waitForTimeout(200); out.closedPart = await p.evaluate(() => document.querySelector('#shape').className);
  await p.evaluate(() => { document.querySelector('#late').hidden = false; }); await p.waitForTimeout(200);
  out.shape = await p.evaluate(() => { const t = document.querySelector('#shape'), box = (n, i) => { const r = document.createRange(); r.setStart(n, i); r.setEnd(n, i + 1); return r.getBoundingClientRect(); }, loss = t.rows[1].cells[3].firstChild;
    return { cards: t.classList.contains('cards'), rows: [...t.rows].map((r) => r.getClientRects().length), minusFirst: box(loss, 0).left < box(loss, 1).left, name: getComputedStyle(t.rows[1].cells[0], '::before').content,
      foot: [...t.tFoot.rows[0].cells].map((c) => [getComputedStyle(c, '::before').content, c.textContent]), fits: document.querySelector('#fits').className, wide: document.documentElement.scrollWidth - innerWidth }; });
  // ---- the counter keeps its tables, and so does the phone turned on its side when they fit it
  await p.setViewportSize({ width: 1366, height: 768 }); await go('#/items', '#itTable tbody tr');
  out.counter = await p.evaluate(() => { const t = document.querySelector('#itTable'); return [t.className, getComputedStyle(t.rows[1]).display, getComputedStyle(t.rows[1].cells[1], '::before').content]; });
""" + LEAVE


@needs_browser
class TestNoFigureIsCutOnAPhone(DBTestCase):
    def test_every_figure_of_every_screen_is_whole(self):
        screens = days.TestEveryScreen.every_screen(self)
        bank = money.create_account(self.db, self.ctx, "حساب تجربة", "bank", allow_negative=True)          # all the money of the program is below zero
        money.owner_movement(self.db, self.ctx, bank["id"], 999999999, "owner_withdrawal", "تجربة")
        out = run_node(self, EVERY, "owner", PW, json.dumps(screens))
        self.assertEqual(out["errors"], [])
        self.assertGreater(out["figures"], 2000, "the screens were empty")
        self.maxDiff = None
        self.assertEqual(out["cut"], {})
        self.assertEqual(out["turned"], {}, "a figure and its words are read in another order")
        self.assertEqual(out["signs"], {}, "a sign stands behind its figure")
        self.assertGreaterEqual(out["signed"], 6, "no figure below zero with a word was in sight, at the counter and at the two widths")
        self.assertEqual(out["wider"], {}, "a screen wider than the glass")

    def test_what_a_table_did_the_cards_do(self):
        days.TestEveryScreen.every_screen(self)
        out = run_node(self, SHAPES, "owner", PW)
        self.assertEqual(out["errors"], [])
        named = {label.strip('"').strip(": "): figure for label, figure in out["day"]}
        self.assertTrue({"اليوم", "فواتير", "الإجمالي", "نقدي", "بطاقة", "تحويل", "آجل", "مرتجع"} <= set(named), out["day"])
        self.assertRegex(named["نقدي"], r"^-?[\d,]+\.\d\d$")
        self.assertTrue(out["all"], "«اختر الكل» is out of sight")
        self.assertIn("اختر الكل", out["words"])
        self.assertEqual(out["chosen"][0], out["chosen"][1])
        self.assertGreater(out["chosen"][0], 5)
        self.assertEqual(out["closed"], [True, 0], "a column the owner closed is drawn in the cards")
        self.assertTrue(out["sortable"], "the head that sorts is out of sight")
        self.assertGreater(len(out["down"]), 2)
        self.assertEqual((out["down"], out["up"]), (sorted(out["down"], reverse=True), sorted(out["up"])))
        shape = out["shape"]
        self.assertEqual(out["closedPart"], "cnt-diff", "a part that is not drawn has no width")
        self.assertTrue(shape["cards"], "a part that opened later is still cut")
        self.assertEqual(shape["rows"], [0, 1, 0, 0, 1], "the head, the row that agrees and the hidden one are not drawn")
        self.assertTrue(shape["minusFirst"], "«−» stands after the figure")
        self.assertIn(shape["name"], ("none", "normal"), "a name needs no name before it")
        self.assertEqual([c for c in shape["foot"] if c[1]], [["none", "الإجمالي"], ['"قيمة الرصيد بالتكلفة: "', "1,219,155.25"], ['"الفرق في الشهر: "', "-1,219.06"]])
        self.assertEqual((shape["fits"], shape["wide"]), ("", 0), "a table that fits stays a table")
        self.assertEqual(out["counter"], ["", "table-row", "none"])
