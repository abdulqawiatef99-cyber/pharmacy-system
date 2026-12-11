"""Owner 05/12/2026 18:32: «الصنف اللي ملوش تكلفة مايتحسبش صفر في التكلفة وهو داخل في العدد وسعر الجمهور؛ يتعرض
منفصل (X صنف من غير تكلفة) ويتشال من حساب الربح المتوقع». The stock value panel used to tell the person
«N وحدة محسوبة بصفر — القيمة ناقصة», which is the opposite of that decision: it said the value was short without
saying how much of it stands on those items. The panel now says how many items have no cost, the public-price value
standing on them, and the expected profit of the priced part alone; the Excel sheet carries the same two lines.

The figures are the ones the service test already fixes (tests/test_report_value_without_cost.py): one item priced
100.00 with a cost of 20.00 and two costless items at 50.00 and 40.00 - 190.00 of shelf, 90.00 of it costless,
100.00 the cost figure can answer for, 80.00 of expected profit. Real Chromium. Synthetic data only."""
from datetime import date, timedelta
from decimal import Decimal

from openpyxl import load_workbook

from app.catalog import service as cat
from app.core import people
from app.inventory import service as inv
from tests.helpers import OWNER_PW, needs_browser, today
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

PW = "Staff-Pass-2026"

SCREEN = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.goto(base + '/#/reports');
  await p.waitForSelector('#rStock', { timeout: 10000 });
  await p.waitForTimeout(1500);                     // the stock report has answered by now
  const out = {};
  out.panel = await p.evaluate(() => {
    const b = document.querySelector('#rValBox');
    return b ? b.innerText.replace(/\s+/g, ' ').trim() : null;
  });
  out.page = await p.evaluate(() => (document.querySelector('#app')?.innerText || '').replace(/\s+/g, ' '));
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""

SHEET = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, out] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.goto(base + '/#/reports');
  await p.waitForSelector('#rValBox [data-xl="value"]', { timeout: 10000 });
  await p.waitForTimeout(1500);
  const [file] = await Promise.all([p.waitForEvent('download', { timeout: 20000 }),
                                    p.click('#rValBox [data-xl="value"]')]);
  await file.saveAs(out);                           // the real file the button hands the person
  console.log(JSON.stringify({ name: file.suggestedFilename() }));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""

EN_SCREEN = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async () => fetch('/api/me/prefs', { method: 'PUT',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ lang: 'en' }) }));
  await p.goto(base + '/#/reports');
  await p.waitForSelector('#rValBox', { timeout: 10000 });
  await p.waitForTimeout(1800);                     // the stock report and the English dictionary have both answered
  const panel = await p.evaluate(() => document.querySelector('#rValBox').innerText.replace(/\s+/g, ' ').trim());
  console.log(JSON.stringify({ panel }));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TheValuePanelSaysWhatTheCostlessItemsAre(APICase):
    def _stock(self, name, qty, price, cost):
        item = cat.create_item(self.db, self.ctx, {"name_en": name, "pack_size": 1, "public_price": price})
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, item, name[:6],
                                        (date.fromisoformat(today()) + timedelta(days=20)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=qty, batch_id=b, movement_type="purchase",
                              unit_cost=Decimal(cost) if cost is not None else None)
        return item

    def _three_items(self):
        self._stock("PRICED", 1, 10000, "20")         # 100.00 at the public price, 20.00 of cost
        self._stock("NOCOST50", 1, 5000, None)        # 50.00 standing on an item nobody recorded a cost for
        self._stock("NOCOST40", 1, 4000, None)        # 40.00 the same

    def test_the_line_carries_the_count_the_value_and_the_expected_profit(self):
        self._three_items()
        out = run_node(self, SCREEN, "owner", OWNER_PW)
        panel = out["panel"]
        self.assertIsNotNone(panel, "the stock value panel is not on the screen")
        self.assertIn("2 صنف", panel)                 # how many items have no cost
        self.assertIn("90.00", panel)                 # the public-price value standing on them
        self.assertIn("80.00", panel)                 # the expected profit, the costless items taken out
        # the sentence the owner turned down, and the two readings it used to carry, are gone
        self.assertNotIn("محسوبة بصفر", panel)
        self.assertNotIn("القيمة ناقصة", panel)
        # the line talks about an item, not a batch or a date (the panel counts items, never lots)
        self.assertNotIn("تشغيلة", panel)
        self.assertNotIn("تاريخ", panel)
        # the shelf itself is unchanged: 20.00 of cost and 190.00 at the public price, all three items counted
        self.assertIn("20.00", panel)
        self.assertIn("190.00", panel)

    def test_the_sheet_carries_the_same_two_lines(self):
        self._three_items()
        path = self.tmp / "stock-value.xlsx"
        out = run_node(self, SHEET, "owner", OWNER_PW, str(path))
        self.assertTrue(out["name"].endswith(".xlsx"))
        ws = load_workbook(path)["قيمة المخزون"]
        rows = {r[0]: list(r) for r in ws.iter_rows(values_only=True) if r[0]}
        # the two lines the screen says under the table, as numbers in the same columns as the rows above
        self.assertEqual(rows["أصناف من غير تكلفة — قيمة البيع"], ["أصناف من غير تكلفة — قيمة البيع", 2, None, 90])
        self.assertEqual(rows["الربح المتوقع"], ["الربح المتوقع", None, None, 80])
        # and the rows that were already there did not move: the category and the total
        self.assertEqual(rows["بدون قسم"], ["بدون قسم", 3, 20, 190])
        self.assertEqual(rows["الإجمالي"], ["الإجمالي", None, 20, 190])

    def test_whoever_may_not_see_cost_does_not_see_those_numbers(self):
        self._three_items()
        # the same shelf, the same screen: the owner reads the three figures, the assistant reads none of them, so
        # this proves the panel is held back rather than that the numbers were never there
        owner = run_node(self, SCREEN, "owner", OWNER_PW)
        self.assertIn("90.00", owner["panel"])
        self.assertIn("80.00", owner["panel"])
        people.add_user(self.db, self.ctx, username="asst9", full_name="A", password=PW, role_code="assistant")
        out = run_node(self, SCREEN, "asst9", PW)
        self.assertIsNone(out["panel"])                # no value panel at all for a person without costs.read
        self.assertNotIn("90.00", out["page"])         # nor the money it carries
        self.assertNotIn("80.00", out["page"])
        self.assertNotIn("الربح المتوقع", out["page"])

    def test_the_line_speaks_english_when_the_screen_does(self):
        # without the English keys tests/test_i18n_coverage fails; this is the same line on the English screen
        self._three_items()
        panel = run_node(self, EN_SCREEN, "owner", OWNER_PW)["panel"]
        self.assertNotRegex(panel, r"[\u0600-\u06FF]")     # nothing of it left in Arabic
        self.assertIn("2 items", panel)
        self.assertIn("90.00", panel)
        self.assertIn("80.00", panel)
