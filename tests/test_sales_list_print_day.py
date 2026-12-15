"""A sales list left open past midnight printed and exported the day the button was pressed, not the day its
invoices belong to (Codex P2 on the 22-date-spots work, viewSalesSimple in app/web/app.js).

The list a user without sales.totals sees is one day's invoices, read once when the screen opens. Its print
preview and its Excel file took the date line from the clock at the click, so a page left open past midnight
printed yesterday's invoices under today's date. Both take the day the rows were asked for now.

The first test here failed before the change and passed after it; the second one holds the screen still: what
the list shows does not move.
"""
import unittest
from datetime import date, datetime, timedelta
from decimal import Decimal

from openpyxl import load_workbook

from app.core import people
from app.core.clock import local_date_of, local_today
from app.inventory import service as inv
from app.sales.service import Sales
from tests.helpers import needs_browser
from tests.pos_browser import run_node
from tests.test_api import APICase

STAFF_PW = "Cashier-Pass-2026"

# The clock the screen reads can be moved by whole days, so the page stays open and the calendar day rolls over.
# The sale was filed under the machine's own day (the same day the screen asks the server for), and if the clock
# crossed midnight between the sale and the screen the test puts it back on the sale's day first.
CLOCK = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, xlsx, saleDay] = process.argv.slice(1);
  const b = await chromium.launch();
  const p = await b.newPage();
  await p.addInitScript(() => {
    const Real = Date;
    window.__shiftMs = 0;
    function Shifted(...a) { return a.length ? new Real(...a) : new Real(Real.now() + window.__shiftMs); }
    Shifted.prototype = Real.prototype;
    Shifted.now = () => Real.now() + window.__shiftMs;
    Shifted.parse = Real.parse;
    Shifted.UTC = Real.UTC;
    window.Date = Shifted;
  });
  const localIso = () => p.evaluate(() => {
    const d = new Date(), two = (n) => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${two(d.getMonth() + 1)}-${two(d.getDate())}`;
  });
  const shift = (days) => p.evaluate((n) => { window.__shiftMs += n * 24 * 60 * 60 * 1000; }, days);
  for (let i = 0; i < 3 && (await localIso()) !== saleDay; i++) await shift(-1);   // the sale's own day, always
  await p.goto(base + '/');
  await p.waitForSelector('#loginForm');
  await p.evaluate(async ([u, w]) => fetch('/api/auth/login', { method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ username: u, password: w }) }), [user, pw]);
  const out = {};
  await p.goto(base + '/#/sales');
  await p.waitForSelector('#sBody');
  await p.waitForFunction(() => document.querySelectorAll('#sBody tr.clickable').length > 0, null, { timeout: 15000 });
  out.day = await p.inputValue('#sDay');                         // the day the list was opened for, dd/mm/yyyy
  out.rowDay = await p.$eval('#sBody tr.clickable td:nth-child(2)', (e) => e.innerText.trim());
  out.title = await p.$eval('#sTitle', (e) => e.innerText.trim());
  // midnight passes with the page open: the clock moves a whole day and nothing is read again
  await shift(1);
  out.tomorrow = await p.evaluate(() => {
    const d = new Date(), two = (n) => String(n).padStart(2, '0');
    return `${two(d.getDate())}/${two(d.getMonth() + 1)}/${d.getFullYear()}`;
  });
  out.field = await p.inputValue('#sDay');
  // the Excel file the button hands the person
  const [file] = await Promise.all([p.waitForEvent('download', { timeout: 20000 }),
                                    p.click('[data-xl="sales-list"]')]);
  await file.saveAs(xlsx);
  // the printed page, without a print dialog
  await p.evaluate(() => { window.print = () => {}; });
  await p.click('[data-pv="sales-list"]');
  await p.waitForTimeout(300);
  out.printHead = await p.$eval('#printArea header p', (e) => e.innerText.trim());
  out.printTitle = await p.$eval('#printArea #sTitle', (e) => e.innerText.trim());
  out.printRowDay = await p.$eval('#printArea #sBody tr.clickable td:nth-child(2)', (e) => e.innerText.trim());
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestTheSalesListLeftOpenPastMidnight(APICase):
    def setUp(self):
        super().setUp()
        self.s = Sales(self.db)
        people.add_user(self.db, self.ctx, username="cashier", full_name="كاشير", password=STAFF_PW,
                        role_code="assistant")
        self.cashier = self.login("cashier", STAFF_PW)
        self.assertFalse(self.cashier.can("sales.totals"))     # the permission case Codex named: the simple list
        from app.sales.cash import CashDrawer
        CashDrawer(self.db).open(self.ctx, 50000)
        with self.db.transaction():
            batch = inv.get_or_create_batch(self.db, self.ctx, self.pan, "PDAY",
                                            (local_today() + timedelta(days=200)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=self.pan, qty_delta=10, batch_id=batch,
                              movement_type="purchase", unit_cost=Decimal("15"))
        sid = self.s.create(self.cashier)
        d = self.s.add_line(self.cashier, sid, self.pan, units=2)
        findings = self.s.safety_check(self.cashier, sid)
        self.s.complete(self.cashier, sid, paid_cash=d["total"],
                        safety_decisions={i: "تمت المراجعة" for i in range(len(findings))})
        # the day the server filed this sale under: the machine's own day, the one the screen asks for
        # the pharmacy's day of that stamp, not the PC's: a machine in another zone read the sale as yesterday's
        self.sale_day = local_date_of(self.s.get(self.cashier, sid)["completed_at"]).isoformat()
        self.day = date.fromisoformat(self.sale_day).strftime("%d/%m/%Y")

    def _run(self):
        return run_node(self, CLOCK, "cashier", STAFF_PW, str(self.tmp / "sales-list.xlsx"), self.sale_day)

    def test_the_print_and_the_excel_file_carry_the_invoices_own_day(self):
        out = self._run()
        self.assertEqual(out["day"], self.day)                        # the screen opened on the sale's own day
        self.assertNotEqual(out["day"], out["tomorrow"])              # the day really rolled over
        self.assertEqual(out["rowDay"], out["day"])                   # the row carries the invoice's own day
        # the printed page's date line
        self.assertIn(out["day"], out["printHead"])
        self.assertNotIn(out["tomorrow"], out["printHead"])
        self.assertEqual(out["printTitle"], f"اليوم {out['day']}")
        self.assertEqual(out["printRowDay"], out["day"])
        # the Excel file's date line
        cell = str(load_workbook(self.tmp / "sales-list.xlsx").worksheets[0]["A2"].value)
        self.assertIn(out["day"], cell)
        self.assertNotIn(out["tomorrow"], cell)

    def test_the_list_still_shows_the_day_it_was_opened_for(self):
        out = self._run()
        self.assertEqual(out["field"], out["day"])                    # the read-only day does not move
        self.assertEqual(out["title"], f"اليوم {out['day']}")
