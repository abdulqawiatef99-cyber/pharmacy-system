"""Owner 05/12: what the pharmacy reads and types is day/month/year in every place, and what is stored stays ISO.

Phase one: the purchasing and sales screens. The invoice date is typed day-first and read by the one parser the
program already has (parse_expiry / parse_date), so 26/11/2026 is 26 November, 03/12/2026 is 3 December and
11/26/2026 is refused rather than guessed. Every test here failed before the change.
"""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

from app.catalog import service as cat
from app.core import people
from app.purchasing.service import Purchasing
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import run_node
from tests.test_api import H, APICase


def _on_the_pharmacy_clock(utc_iso: str) -> str:
    """What the export writes for this moment: Cairo where the machine has a time-zone database, else the
    machine's own clock, as the rest of the program does (a Windows runner has no database and sits on UTC)."""
    from datetime import datetime, timezone

    from app.reports import export
    dt = datetime.strptime(utc_iso, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)
    dt = dt.astimezone(export._CAIRO) if export._CAIRO else dt.astimezone()
    return dt.strftime("%Y-%m-%d %H:%M")

ROOT = Path(__file__).resolve().parents[1]
STAFF_PW = "Cashier-Pass-2026"


class TestInvoiceDateTypedDayFirst(APICase):
    """The counter types the date the way the paper has it; the server reads it day-first and stores ISO."""

    def setUp(self):
        super().setUp()
        self.http_login()
        self.p = Purchasing(self.db, self.s)
        self.sup = cat.create_supplier(self.db, self.ctx, name="مورد التاريخ")

    def create(self, invoice_date):
        return self.c.post("/api/purchases", headers=H, json={
            "supplier_id": self.sup, "invoice_no": f"DMY-{invoice_date}", "invoice_date": invoice_date})

    def test_26_11_2026_is_26_november(self):
        r = self.create("26/11/2026")
        self.assertEqual(r.status_code, 201, r.text)
        self.assertEqual(r.json()["invoice"]["invoice_date"], "2026-11-26")

    def test_03_12_is_3_december_and_never_march(self):
        r = self.create("03/12/2026")
        self.assertEqual(r.status_code, 201, r.text)
        self.assertEqual(r.json()["invoice"]["invoice_date"], "2026-12-03")

    def test_a_month_first_date_is_refused_and_leaves_no_draft(self):
        r = self.create("11/26/2026")
        self.assertEqual(r.status_code, 422, r.text)
        self.assertIn("تاريخ فاتورة المورد غير صحيح", r.text)
        # the refused invoice is cancelled, never left as an open draft for the counter to trip over
        self.assertEqual([i for i in self.p.list(self.ctx) if i["status"] == "draft"], [])

    def test_iso_is_still_accepted(self):
        r = self.create("2026-11-26")
        self.assertEqual(r.status_code, 201, r.text)
        self.assertEqual(r.json()["invoice"]["invoice_date"], "2026-11-26")

    def test_the_header_saves_the_day_he_typed(self):
        inv = self.p.create_manual(self.ctx, supplier_id=self.sup)
        v = self.p.get(self.ctx, inv)["invoice"]["version"]
        self.p.update_header(self.ctx, inv, {"invoice_no": "DMY-H", "invoice_date": "26/11/2026"}, v)
        self.assertEqual(self.p.get(self.ctx, inv)["invoice"]["invoice_date"], "2026-11-26")

    def test_a_future_date_is_still_refused(self):
        r = self.create("01/01/2099")
        self.assertEqual(r.status_code, 422, r.text)
        self.assertIn("بعد النهارده", r.text)


def helpers_js():
    """The app's own date helpers, cut out of app.js and run under node (the same way the other screen tests do)."""
    js = (ROOT / "app" / "web" / "app.js").read_text(encoding="utf-8")
    range_at = js.index("const rangeText = ")
    ascii_at = js.index("const ASCII_OF = ")
    digits_at = js.index("const digits = ")
    start = js.index("const MONTHS_AR = ")
    end = js.index('if (typeof document !== "undefined") {', start)
    esc = 'const esc = (v) => String(v ?? "");\n'   # a pass-through: this file's values carry no markup characters
    is_en_at, months_at = js.index("const isEn = "), js.index("const MON3 = ")
    return (esc + js[ascii_at:js.index("\n", ascii_at)] + "\n" + js[digits_at:js.index("\n", digits_at)] + "\n"
            + js[months_at:js.index("\n", months_at)] + "\n" + js[is_en_at:js.index("\n", is_en_at)] + "\n" + js[range_at:js.index("\n", range_at)] + "\n" + js[start:end])


@unittest.skipUnless(shutil.which("node"), "Node not available")
class TestTheFieldItself(unittest.TestCase):
    """What the person types and what the field hands over. No slashes needed, Arabic-Indic digits included."""

    def run_js(self, body):
        code = helpers_js() + "\nconsole.log(JSON.stringify([" + body + "]));"
        r = subprocess.run([shutil.which("node"), "-e", code], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr[-1500:])
        return json.loads(r.stdout)

    def test_typing_without_slashes_becomes_day_month_year(self):
        self.assertEqual(self.run_js('dmyTyping("26112026")'), ["26/11/2026"])

    def test_arabic_indic_digits_type_the_same_way(self):
        self.assertEqual(self.run_js('dmyTyping("٢٦١١٢٠٢٦")'), ["26/11/2026"])

    def test_the_ten_digits_typed_one_key_at_a_time_reach_the_year(self):
        # the field rewrites itself after every key, so the year digits arrive in a value that already has slashes
        js = '(() => { let v = ""; for (const k of "26112026") v = dmyTyping(v + k); return v; })()'
        self.assertEqual(self.run_js(js), ["26/11/2026"])
        js_ar = '(() => { let v = ""; for (const k of "٢٦١١٢٠٢٦") v = dmyTyping(v + k); return v; })()'
        self.assertEqual(self.run_js(js_ar), ["26/11/2026"])
        js_dec = '(() => { let v = ""; for (const k of "03122026") v = dmyTyping(v + k); return v; })()'
        self.assertEqual(self.run_js(js_dec), ["03/12/2026"])

    def test_a_report_header_reads_day_first_like_the_screen(self):
        self.assertEqual(self.run_js('rangeText("2026-12-01", "2026-12-05"), rangeText("2026-12-05", "2026-12-05")'),
                         ["من 01/12/2026 إلى 05/12/2026", "يوم 05/12/2026"])
        # a range that carries a time is left as it is, never cut down to a day
        self.assertEqual(self.run_js('rangeText("2026-12-05T10:00:00Z", "2026-12-05T12:00:00Z")'),
                         ["من 2026-12-05T10:00:00Z إلى 2026-12-05T12:00:00Z"])

    def test_a_report_header_reads_the_language_on_screen(self):
        # the same two days in English: no "from 01/12/2026 to 05/12/2026" on an English page (manager 08/12)
        self.assertEqual(self.run_js('rangeText("2026-12-01", "2026-12-05", true), rangeText("2026-12-05", "2026-12-05", true)'),
                         ["01 Dec 2026 to 05 Dec 2026", "05 Dec 2026"])

    def test_a_pasted_iso_date_is_read_as_a_date(self):
        self.assertEqual(self.run_js('dmyTyping("2026-11-26"), dmyTyping("  2026-11-26 ")'),
                         ["26/11/2026", "26/11/2026"])

    def test_the_caret_counts_arabic_indic_digits_too(self):
        self.assertEqual(self.run_js('caretAfter("٢٦١", 3, "26/1"), caretAfter("26/11", 5, "26/11"), caretAfter("26/11/2", 7, "26/11/2")'),
                         [4, 5, 7])

    def test_a_field_that_comes_up_full_starts_again_on_the_first_digit(self):
        self.assertEqual(self.run_js('typingOver("dmy", "05/12/2026", 10, 10), typingOver("dmy", "26/1", 4, 4), typingOver("tm", "23:59", 5, 5), typingOver("dmy", "26/11/2026", 2, 5)'),
                         [True, False, True, False])

    def test_a_separator_he_types_himself_is_kept(self):
        self.assertEqual(self.run_js('dmyTyping("3/12/2026")'), ["3/12/2026"])

    def test_half_a_date_stays_half_a_date(self):
        self.assertEqual(self.run_js('dmyTyping("26")'), ["26"])

    def test_the_field_hands_over_its_own_iso(self):
        self.assertEqual(self.run_js('isoOf({ value: "26/11/2026" })'), ["2026-11-26"])

    def test_03_12_hands_over_3_december(self):
        self.assertEqual(self.run_js('isoOf({ value: "03/12/2026" })'), ["2026-12-03"])

    def test_a_month_first_text_is_not_read_as_a_date(self):
        self.assertEqual(self.run_js('isoOf({ value: "11/26/2026" })'), [""])

    def test_a_day_that_does_not_exist_is_not_a_date(self):
        self.assertEqual(self.run_js('isoOf({ value: "31/02/2026" })'), [""])

    def test_what_he_reads_is_day_month_year(self):
        self.assertEqual(self.run_js('dmy("2026-12-03"), dmy("2026-12"), dmy("")'), ["03/12/2026", "12/2026", ""])

    def test_a_short_day_is_padded_when_he_leaves_the_field(self):
        self.assertEqual(self.run_js('dmyPad("3/12/2026")'), ["03/12/2026"])

    def test_a_two_digit_year_is_widened_so_the_field_shows_what_it_saves(self):
        # 10/11/25 used to keep showing «10/11/25» while it stored 2025-11-10
        self.assertEqual(self.run_js('dmyPad("10/11/25")'), ["10/11/2025"])
        self.assertEqual(self.run_js('isoOf({ value: dmyPad("10/11/25") })'), ["2025-11-10"])
        self.assertEqual(self.run_js('dmyPad("10/11/2026")'), ["10/11/2026"])

    def test_a_scan_into_a_date_field_types_nothing_and_a_keypress_goes_in(self):
        # the decision is made at the flush, on how many characters arrived, not on which field has the focus
        js = (ROOT / "app" / "web" / "app.js").read_text(encoding="utf-8")
        start = js.index("const PURCHASE_SCAN_GAP = ")
        body = js[start:js.index('\ndocument.addEventListener("pointerdown"', start)]
        code = helpers_js() + """
let inserted = [];
const document = { activeElement: null, execCommand: (c, s, t) => { inserted.push(t); return true; } };
""" + body + """
const el = (value, caret, cls = "dmyin") => ({
  value, selectionStart: caret, selectionEnd: caret, dataset: {}, events: 0,
  classList: { contains: (c) => c === cls },
  matches: (sel) => sel.includes("input." + cls) || sel === "input, textarea, [contenteditable=true]",
  setSelectionRange(a, b) { this.selectionStart = a; this.selectionEnd = b; },
  dispatchEvent() { this.events++; return true; },
});
const out = [];
const run = (target, text, prefixed = false) => {
  inserted = []; document.activeElement = target; purchaseKeys = { target, prefixed, text };
  flushPurchaseKeys();
  return { value: target.value, caret: target.selectionStart, inserted: inserted.slice(), events: target.events };
};
const prefilled = el("05/12/2026", 5);
out.push(run(prefilled, "1"));                    // one key: a keypress, and it replaces the stored date
const fast = el("05/12/2026", 5);
out.push(run(fast, "26"));                        // two keys inside one flush: still typing, still goes in
const partial = el("26/1", 4);
out.push(run(partial, "2"));                      // one key mid-field
const scanned = el("05/12/2026", 5);
out.push(run(scanned, "0506202412345"));          // 13 digits: a barcode, dropped, the field is left as it was
const gs1 = el("05/12/2026", 5);
out.push(run(gs1, "]d2010622123456"));            // the GS1 shape the Enter branch already knows is a scan too
const plain = el("", 0, "plain");
out.push(run(plain, "6221234567890"));            // the same burst on an item field still goes in
const clock = el("2", 1, "tmmin");
out.push(run(clock, "3"));
console.log(JSON.stringify(out));
"""
        r = subprocess.run([shutil.which("node"), "-e", code], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr[-1500:])
        one_key, fast_two, mid_field, burst, gs1, item_burst, clock = json.loads(r.stdout)
        self.assertEqual((one_key["value"], one_key["inserted"]), ("1", []))        # typed path, not execCommand
        self.assertEqual((fast_two["value"], fast_two["inserted"]), ("26", []))     # two keys in one flush are typing
        self.assertEqual(mid_field["value"], "26/12")
        self.assertEqual((burst["value"], burst["caret"], burst["inserted"]), ("05/12/2026", 5, []))  # untouched
        self.assertEqual((gs1["value"], gs1["inserted"]), ("05/12/2026", []))       # GS1 is a scan as well
        self.assertEqual(item_burst["inserted"], ["6221234567890"])                 # a scan on an item still lands
        self.assertEqual(clock["value"], "23")                                      # the clock takes typed keys too

    def test_the_field_it_renders_is_the_one_the_counter_types_into(self):
        html = self.run_js('dmyField(\'data-h="invoice_date"\', "2026-11-26", { disabled: true })')[0]
        for part in ('class="dmyin"', 'data-h="invoice_date"', 'inputmode="numeric"', 'value="26/11/2026"', "disabled"):
            self.assertIn(part, html)
        self.assertIn("التقويم", html)                      # the calendar is there, and never needed

    def test_a_time_is_typed_as_digits_and_read_24_hour(self):
        self.assertEqual(self.run_js('tmTyping("1130")'), ["11:30"])

    def test_arabic_indic_digits_in_a_time(self):
        self.assertEqual(self.run_js('tmTyping("٢٣٥٩")'), ["23:59"])

    def test_a_time_off_the_clock_is_not_a_time(self):
        self.assertEqual(self.run_js('tmOf({ value: "25:00" }), tmOf({ value: "23:59" }), tmOf({ value: "7:05" })'),
                         ["", "23:59", "07:05"])


class TestTheReceiptAgreesWithTheReportPage(unittest.TestCase):
    """One expiry month, read the same way on paper and on screen (owner 05/12)."""

    def test_the_receipt_prints_an_expiry_month_through_the_same_guard(self):
        from app.printing import escpos
        from app.printing.settings import fmt_month
        src = (ROOT / "app" / "printing" / "escpos.py").read_text(encoding="utf-8")
        self.assertIn("fmt_month", src)
        self.assertNotIn("d[5:7]", src)                     # the unguarded slice that disagreed with fmt_month
        self.assertEqual(fmt_month("2027-05"), "05/2027")
        self.assertEqual(fmt_month("غير معروف"), "غير معروف")   # not ISO: handed back as it is, never sliced
        self.assertTrue(hasattr(escpos, "fmt_month"))


class TestExcelKeepsRealDates(unittest.TestCase):
    """A date the person sorts in Excel is still a date, and it reads day/month/year (reviewer, 05/12)."""

    def test_a_purchase_date_is_a_real_date_cell_shown_day_month_year(self):
        import io as _io

        from openpyxl import load_workbook

        from app.reports.export import xlsx
        data = xlsx({"sheets": [{"name": "فواتير الشراء",
                                 "columns": [{"label": "تاريخ فاتورة المورد", "type": "date"}],
                                 "rows": [["2026-11-26"]]}]})
        ws = load_workbook(_io.BytesIO(data)).worksheets[0]
        cell = ws.cell(2, 1)
        self.assertEqual((cell.value.year, cell.value.month, cell.value.day), (2026, 11, 26))
        self.assertEqual(cell.number_format, "dd/mm/yyyy")

    def test_a_moment_column_is_24_hour_so_two_times_on_one_day_keep_their_order(self):
        import io as _io

        from openpyxl import load_workbook

        from app.reports.export import xlsx
        spec = {"sheets": [{"name": "فواتير البيع", "columns": [{"label": "الوقت", "type": "moment"}, {"label": "كلام", "type": "text"}],
                            "rows": [["2026-11-21T04:05:00.000Z"] * 2, ["2026-11-21T11:40:00.000Z", "دفعة 2026-11-21T11:40:00.000Z"]]}]}
        ws = load_workbook(_io.BytesIO(xlsx(spec))).worksheets[0]
        # sent under a column of words by mistake, it is still no stored text two hours behind; words that hold one stay his words
        self.assertEqual((ws.cell(2, 2).value, ws.cell(3, 2).value), (ws.cell(2, 1).value, "دفعة 2026-11-21T11:40:00.000Z"))
        early, late = ws.cell(2, 1).value, ws.cell(3, 1).value
        self.assertEqual(early, _on_the_pharmacy_clock("2026-11-21T04:05:00.000Z"))   # Cairo: 06:05
        self.assertEqual(late, _on_the_pharmacy_clock("2026-11-21T11:40:00.000Z"))    # Cairo: 13:40
        self.assertLess(early, late)
        self.assertIsInstance(early, str)                  # text, year first: it sorts as it reads
        self.assertLess(early, late)                       # the same day, in order
        # the column is fixed at 24-hour on purpose, so it keeps sorting inside a day: the 12/24 setting is for
        # the screens and the receipt, never for a column that is read and sorted in Excel (owner 05/12)
        self.assertNotIn("م", early)
        self.assertNotIn("ص", late)

    def test_the_three_moment_columns_send_the_stored_value(self):
        js = (ROOT / "app" / "web" / "app.js").read_text(encoding="utf-8")
        # the simple sales sheet, the invoices report, of the staff reports: returns, discounts, prices, packs; the log, warnings
        self.assertEqual(js.count('Mo("الوقت")'), 8)
        self.assertIn('Mo("تاريخ الإدخال على السيستم")', js)
        self.assertIn("i.created_at, i.lines, amt(i)", js)
        self.assertIn("r.sale_no, r.completed_at,", js)
        self.assertIn("r.sale_no, r.completed_at || r.created_at,", js)
        self.assertNotIn("`${dayDmy(r.completed_at", js)     # no day-first text in a column that sorts

    def test_a_missing_moment_is_an_empty_cell_not_the_word_none(self):
        from openpyxl import Workbook

        from app.reports.export import _moment
        cell = Workbook().active.cell(1, 1)
        _moment(cell, None)
        self.assertNotIn(cell.value, ("None",))
        self.assertIn(cell.value, (None, ""))

    def test_the_sheet_sends_the_stored_iso_and_the_export_formats_it(self):
        js = (ROOT / "app" / "web" / "app.js").read_text(encoding="utf-8")
        sheet = js[js.index('{ name: "فواتير الشراء", columns:'):]
        sheet = sheet[:sheet.index("}] }));")]
        self.assertIn('Dt("تاريخ فاتورة المورد")', sheet)          # a date column, not text
        self.assertIn('i.invoice_date || ""', sheet)               # the stored value, not a formatted string
        self.assertNotIn("dmy(i.invoice_date), cairoWhen", sheet)


SCREENS = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
  const b = await chromium.launch();
  const p = await b.newPage();
  p.on('dialog', async (d) => { await d.accept(); });
  await p.goto(base + '/');
  await p.waitForSelector('#loginForm');
  await p.evaluate(async ([u, w]) => fetch('/api/auth/login', { method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ username: u, password: w }) }), [user, pw]);
  const out = {};
  await p.goto(base + '/#/purchases');
  await p.waitForSelector('#manForm');
  out.nativeDates = await p.$$eval('#app input[type=date]', (x) => x.length);
  await p.selectOption('#manForm select[name=supplier_id]', { index: 1 });
  await p.fill('#manForm input[name=invoice_no]', 'DMY-UI-1');
  await p.fill('#manForm input[name=invoice_date]', '26112026');       // no slashes: 26 November 2026
  out.typed = await p.inputValue('#manForm input[name=invoice_date]');
  await Promise.all([p.waitForFunction(() => location.hash.startsWith('#/purchases/')), p.click('#manForm button[type=submit]')]);
  await p.waitForSelector('[data-h="invoice_date"]');
  out.shown = await p.inputValue('[data-h="invoice_date"]');
  const id = await p.evaluate(() => location.hash.split('/').pop());
  out.stored = await p.evaluate(async (x) => (await (await fetch('/api/purchases/' + x)).json()).invoice.invoice_date, id);
  await p.goto(base + '/#/purchases');
  // the list opens on this month, and the invoice he just typed is dated 26 November: widen the range to its month
  await p.waitForSelector('#puRange [data-rf]');
  const setDay = async (sel, iso) => { await p.$eval(sel, (el, v) => {
    el.value = v.split('-').reverse().join('/');
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true })); }, iso); };
  await setDay('#puRange [data-rf]', '2026-11-01');
  await setDay('#puRange [data-rt]', '2026-11-30');
  await p.click('#puRange [data-rgo]');
  await p.waitForFunction(() => [...document.querySelectorAll('#puBox > .tablewrap > table.list tbody tr')]
    .some((r) => r.children.length > 3 && r.textContent.includes('DMY-UI-1')));
  // only the invoice list's own rows: #puBox also holds the E-Stock table, and the empty-state row has one cell
  out.row = await p.$$eval('#puBox > .tablewrap > table.list tbody tr',
    (t) => t.filter((x) => x.children.length > 3).map((x) => x.children[3].innerText.trim()));
  await p.goto(base + '/#/sales');
  // an owner has sales.totals, so #/sales is the invoices report: #iF and #iFh, and no #sBody at all.
  // A user without it gets the simple day screen (#sBody, a read-only #sDay) — that is the cashier script below.
  await p.waitForSelector('#iF, #sBody');
  out.salesView = await p.evaluate(() => (document.querySelector('#iF') ? 'advanced' : 'simple'));
  out.salesDay = await p.evaluate(() => {
    const e = document.querySelector('#iF') || document.querySelector('#sDay');
    return e ? e.value : '';
  });
  out.nativeOnSales = await p.$$eval('#app input[type=date], #app input[type=time], #app input[type=month], #app input[type=datetime-local]', (x) => x.length);
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


CASHIER = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
  const b = await chromium.launch();
  const p = await b.newPage();
  p.on('dialog', async (d) => { await d.accept(); });
  await p.goto(base + '/');
  await p.waitForSelector('#loginForm');
  await p.evaluate(async ([u, w]) => fetch('/api/auth/login', { method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ username: u, password: w }) }), [user, pw]);
  const out = {};
  await p.goto(base + '/#/sales');
  // without sales.totals the screen is the simple day list: #sBody, a read-only #sDay, and no report controls
  await p.waitForSelector('#sBody');
  out.iF = await p.$$eval('#iF', (x) => x.length);
  out.iFh = await p.$$eval('#iFh', (x) => x.length);
  out.sDay = await p.$$eval('#sDay', (x) => x.length);
  out.day = await p.inputValue('#sDay');
  out.readonly = await p.$eval('#sDay', (e) => e.readOnly);
  out.native = await p.$$eval('#app input[type=date], #app input[type=time], #app input[type=month], #app input[type=datetime-local]', (x) => x.length);
  out.body = (await p.$eval('#sBody', (e) => e.innerText)).replace(/\s+/g, ' ').trim();
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestTheScreens(APICase):
    def test_typing_26112026_stores_26_november_and_the_screens_read_day_month_year(self):
        self.http_login()
        cat.create_supplier(self.db, self.ctx, name="مورد الشاشة")
        out = run_node(self, SCREENS, "owner", OWNER_PW)
        self.assertEqual(out["nativeDates"], 0)                     # no control whose order comes from Windows
        self.assertEqual(out["typed"], "26/11/2026")               # typed 26112026, no slashes
        self.assertEqual(out["shown"], "26/11/2026")
        self.assertEqual(out["stored"], "2026-11-26")              # ISO in the database
        self.assertIn("26/11/2026", " ".join(out["row"]))
        self.assertNotIn("2026-11-26", " ".join(out["row"]))
        # the owner's own screen is the report, so these two are proved on it and not on some other screen
        self.assertEqual(out["salesView"], "advanced")
        self.assertRegex(out["salesDay"], r"^\d{2}/\d{2}/\d{4}$")
        self.assertEqual(out["nativeOnSales"], 0)

    def test_a_user_without_sales_totals_reads_the_simple_screen_day_month_year(self):
        self.http_login()
        cat.create_supplier(self.db, self.ctx, name="مورد الشاشة")
        people.add_user(self.db, self.ctx, username="cashier", full_name="كاشير", password=STAFF_PW,
                        role_code="assistant")
        cashier = self.login("cashier", STAFF_PW)
        self.assertFalse(cashier.can("sales.totals"))           # the simple screen, not the report
        out = run_node(self, CASHIER, "cashier", STAFF_PW)
        self.assertEqual(out["iF"], 0, "the report's date controls are on a screen this user must not get")
        self.assertEqual(out["iFh"], 0)
        self.assertEqual(out["sDay"], 1)
        self.assertRegex(out["day"], r"^\d{2}/\d{2}/\d{4}$")
        self.assertTrue(out["readonly"], "the day on the simple screen is fixed to today")
        self.assertEqual(out["native"], 0)                     # no control whose order comes from Windows


TM_BAD_TEXT = "وقت غير صحيح — اكتبه بنظام 24 ساعة، مثال 23:59"


class TestTheReceiptSaysTheMonthOnce(__import__("tests.test_sales", fromlist=["SalesCase"]).SalesCase):
    """Two lots ending in the same month print one month, not the same month twice (reviewer, 05/12)."""

    def test_two_lots_in_one_month_are_printed_once(self):
        from app.printing import escpos
        with self.db.transaction():
            self.db.execute("UPDATE batches SET expiry_date='2027-05-10' WHERE batch_no='OLD' AND item_id=?", (self.pan,))
            self.db.execute("UPDATE batches SET expiry_date='2027-05-28' WHERE batch_no='NEW' AND item_id=?", (self.pan,))
        sid = self.s.create(self.ctx)
        d = self.s.add_line(self.ctx, sid, self.pan, units=5)       # 3 from OLD and 2 from NEW: two lots, one month
        self.s.complete(self.ctx, sid, paid_cash=d["total"], safety_decisions=self.ack_all(sid))
        sale = self.s.get(self.ctx, sid)
        self.assertEqual(len({a["expiry_date"][:7] for a in sale["lines"][0]["allocations"]}), 1)
        rows = escpos.receipt_lines("صيدلية", sale, "اليوم", {"show_expiry": True})
        said = [text for kind, text, _ in rows if kind == "detail" and "الصلاحية" in text]
        self.assertEqual(said, ["الصلاحية: 05/2027"])


CLOCK = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
  const b = await chromium.launch();
  const p = await b.newPage();
  await p.goto(base + '/');
  await p.waitForSelector('#loginForm');
  await p.evaluate(async ([u, w]) => fetch('/api/auth/login', { method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ username: u, password: w }) }), [user, pw]);
  const asked = [];
  p.on('request', (r) => { if (r.url().includes('/api/reports/invoices')) asked.push(r.url()); });
  await p.goto(base + '/#/sales');
  await p.waitForSelector('#iGo');
  await p.waitForFunction(() => !document.querySelector('#iBox')?.textContent.includes('جارٍ التحميل'), null, { timeout: 8000 });
  const out = {};
  out.before = asked.length;
  await p.fill('#iFh', '25:00');                      // a clock that cannot be read
  await p.$eval('#iGo', (b) => b.click());            // the screen's own «اعرض»
  await p.waitForTimeout(800);
  out.after = asked.length;
  out.toast = await p.$eval('#toast', (e) => (e.hidden ? '' : e.textContent.trim()));
  out.err = await p.$eval('#iFh', (e) => (e.closest('.dmyf')?.querySelector('.dmyerr')?.textContent || '').trim());
  out.invalid = await p.$eval('#iFh', (e) => e.getAttribute('aria-invalid'));
  out.askedWith = asked.slice(-1)[0] ? new URL(asked.slice(-1)[0]).searchParams.get('from') : '';
  await p.fill('#iFh', '08:00');                      // a clock that can be read still loads
  await p.$eval('#iGo', (b) => b.click());
  await p.waitForTimeout(800);
  out.afterGood = asked.length;
  out.goodFrom = asked.slice(-1)[0] ? new URL(asked.slice(-1)[0]).searchParams.get('from') : '';
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


SCAN = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, pid] = process.argv.slice(1);
  const b = await chromium.launch();
  const p = await b.newPage();
  await p.goto(base + '/');
  await p.waitForSelector('#loginForm');
  await p.evaluate(async ([u, w]) => fetch('/api/auth/login', { method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ username: u, password: w }) }), [user, pw]);
  await p.goto(base + '/#/purchases/' + pid);
  await p.waitForSelector('[data-h="invoice_date"]');
  const field = p.locator('[data-h="invoice_date"]');
  const out = {};
  out.before = await field.inputValue();
  await field.click();
  await p.keyboard.press('F12');                      // the pharmacy scanner's prefix: this read is a barcode
  await p.keyboard.type('261126', { delay: 15 });     // six digits: a burst only because F12 said so
  await p.waitForTimeout(1400);                       // a prefixed read is flushed after a second
  out.afterScan = await field.inputValue();
  await field.fill('');
  await field.click();
  await p.keyboard.type('26', { delay: 15 });         // a person's own digits still go in
  await p.waitForTimeout(300);
  out.typed = await field.inputValue();
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestTheSalesClockIsRefused(APICase):
    """A clock that cannot be read is refused with the settle field's own message, never turned into 00:00 or 23:59."""

    def test_a_bad_clock_refuses_the_period_and_a_good_one_still_loads(self):
        self.http_login()
        out = run_node(self, CLOCK, "owner", OWNER_PW)
        self.assertEqual(out["after"], out["before"], "the screen asked the server for a window that is not on it")
        self.assertEqual(out["toast"], TM_BAD_TEXT)
        self.assertEqual(out["err"], TM_BAD_TEXT)        # the same line under the field the settle box shows
        self.assertEqual(out["invalid"], "true")
        self.assertNotIn("25:00", out["askedWith"])
        self.assertEqual(out["afterGood"], out["before"] + 1)
        self.assertIn("T08:00", out["goodFrom"])


@needs_browser
class TestAScanNeverTypesIntoADate(APICase):
    """An F12-prefixed read is a barcode even when it is short, so it never lands in a date box (reviewer, 05/12)."""

    def test_a_prefixed_read_leaves_the_date_field_alone(self):
        self.http_login()
        sup = cat.create_supplier(self.db, self.ctx, name="مورد المسح")
        r = self.c.post("/api/purchases", headers=H, json={"supplier_id": sup, "invoice_no": "SCAN-1",
                                                           "invoice_date": "26/11/2026"})
        self.assertEqual(r.status_code, 201, r.text)
        pid = r.json()["invoice"]["id"]
        out = run_node(self, SCAN, "owner", OWNER_PW, pid)
        self.assertEqual(out["before"], "26/11/2026")
        self.assertEqual(out["afterScan"], "26/11/2026", "the barcode was typed into the date")
        self.assertEqual(out["typed"], "26", "a person's own digits must still go in")


class TestTheExportKeepsTheSortableClock(APICase):
    """The file's moment column is 24-hour even when the pharmacy reads 12-hour on its screens (reviewer, 05/12)."""

    SPEC = {"filename": "x", "sheets": [{"name": "فواتير البيع", "columns": [{"label": "الوقت", "type": "moment"}],
                                         "rows": [["2026-11-21T16:05:00.000Z"]]}]}

    def cell(self):
        import io as _io

        from openpyxl import load_workbook

        r = self.c.post("/api/export/xlsx", headers=H, json=self.SPEC)
        self.assertEqual(r.status_code, 200, r.text[:300])
        return load_workbook(_io.BytesIO(r.content)).worksheets[0].cell(2, 1).value

    def test_the_file_stays_24_hour_while_the_pharmacy_reads_12_hour(self):
        self.http_login()
        r = self.c.put("/api/settings/receipt", headers=H, json={"time_format": "12"})
        self.assertEqual(r.status_code, 200, r.text[:300])
        self.assertEqual(self.cell(), _on_the_pharmacy_clock("2026-11-21T16:05:00.000Z"))        # never «6:05 م»: the column has to sort
        r = self.c.put("/api/settings/receipt", headers=H, json={"time_format": "24"})
        self.assertEqual(r.status_code, 200, r.text[:300])
        self.assertEqual(self.cell(), _on_the_pharmacy_clock("2026-11-21T16:05:00.000Z"))


if __name__ == "__main__":
    unittest.main()
