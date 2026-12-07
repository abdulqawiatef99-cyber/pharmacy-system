"""«جدول التوزيع» on a real Chromium: the row per form, the formless row, the totals, and the same screen in
English. The numbers themselves are fixed in tests/test_distribution_report.py; this checks what the person
actually sees, including that a screen with no cost permission draws no cost column at all.

Synthetic data only."""
import os
from datetime import date, timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.core import people
from app.inventory import service as inv
from app.sales.cash import CashDrawer
from app.sales.service import Sales
from tests.helpers import OWNER_PW, needs_browser, today
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

PW = "Staff-Pass-2026"
MON = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def en_day(iso):
    """The day the way an English reader reads it, the shape enDay() writes: 2026-09-10 -> "10 Sep 2026".
    Read from the report's own dates, never written by hand: the window moves with the day the test runs."""
    return f"{iso[8:10]} {MON[int(iso[5:7]) - 1]} {iso[:4]}"


SCREEN = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, shot] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.goto(base + '/#/distribution');
  await p.waitForSelector('#distOut table', { timeout: 15000 });
  await p.waitForTimeout(600);
  const out = {};
  out.head = await p.evaluate(() => Array.from(document.querySelectorAll('#distOut thead th')).map((x) => x.innerText.trim()));
  out.rows = await p.evaluate(() => Array.from(document.querySelectorAll('#distOut tbody tr')).map((tr) =>
    Array.from(tr.children).map((td) => td.innerText.replace(/\s+/g, ' ').trim())));
  out.total = await p.evaluate(() => Array.from(document.querySelectorAll('#distOut tfoot tr td')).map((td) =>
    td.innerText.replace(/\s+/g, ' ').trim()));
  out.sub = await p.evaluate(() => document.querySelector('#distSub').innerText);
  out.notes = await p.evaluate(() => document.querySelector('#distOut').innerText.includes('قراءة فقط'));
  out.num = await p.evaluate(() => Array.from(document.querySelectorAll('#distOut tbody tr td:not(:first-child)'))
    .every((td) => td.classList.contains('num')));
  out.excel = await p.evaluate(() => document.querySelector('#distXl').getAttribute('href'));
  if (shot) { await p.evaluate(() => { document.querySelectorAll('#tourBub, #tourRing').forEach((e) => e.remove()); });
    await p.setViewportSize({ width: 1280, height: 900 }); await p.screenshot({ path: shot, fullPage: true }); }
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""

EN_SCREEN = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, shot, printShot] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async () => fetch('/api/me/prefs', { method: 'PUT',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ lang: 'en' }) }));
  await p.goto(base + '/#/distribution');
  await p.waitForSelector('#distOut table', { timeout: 15000 });
  await p.waitForTimeout(800);
  const out = {};
  const rep = await p.evaluate(async () => (await fetch('/api/reports/distribution')).json());   // the days the screen was drawn with
  out.from = rep.from; out.to = rep.to; out.cutoff = rep.expiry_cutoff;
  out.head = await p.evaluate(() => Array.from(document.querySelectorAll('#distOut thead th')).map((x) => x.innerText.trim()));
  out.first = await p.evaluate(() => document.querySelector('#distOut tbody tr td').innerText.trim());
  out.sub = await p.evaluate(() => document.querySelector('#distSub').innerText);
  out.excel = await p.evaluate(() => document.querySelector('#distXl').getAttribute('href'));
  out.text = await p.evaluate(() => document.querySelector('#app').innerText.replace(/\s+/g, ' '));
  await p.evaluate(() => { window.print = () => {}; });      // the header of the printed page, without a dialog
  await p.click('#distPv');
  await p.waitForTimeout(300);
  out.print = await p.evaluate(() => document.querySelector('#printArea').innerText.replace(/\s+/g, ' '));
  out.printDir = await p.evaluate(() => document.querySelector('#printArea').getAttribute('dir'));
  if (printShot) { await p.evaluate(() => { const a = document.querySelector('#printArea');
      a.style.display = 'block'; a.style.position = 'static'; a.style.background = '#fff'; });
    await p.locator('#printArea').screenshot({ path: printShot }); }
  if (shot) { await p.evaluate(() => { document.querySelectorAll('#tourBub, #tourRing').forEach((e) => e.remove()); });
    await p.setViewportSize({ width: 1280, height: 900 }); await p.screenshot({ path: shot, fullPage: true }); }
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""

EN_LATE = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, hold] = process.argv.slice(1);
""" + LOGIN + r"""
  // the dictionary is held back: the screen is drawn before it arrives, then the page is translated after it,
  // which is the order the owner saw on 08/12 (the screen is reached without a page load, as he reaches it)
  await p.evaluate((ms) => {
    const append = Element.prototype.append;
    Element.prototype.append = function (...nodes) {
      const late = nodes.filter((n) => n && n.tagName === 'SCRIPT' && /i18n-en\.js/.test(n.src || ''));
      if (!late.length) return append.apply(this, nodes);
      const first = nodes.filter((n) => !late.includes(n));
      if (first.length) append.apply(this, first);
      setTimeout(() => late.forEach((n) => append.call(this, n)), ms);
    };
  }, +hold);
  await p.evaluate(async () => fetch('/api/me/prefs', { method: 'PUT',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ lang: 'en' }) }));
  await p.goto(base + '/#/distribution');
  await p.waitForSelector('#distOut table', { timeout: 15000 });
  await p.waitForTimeout(3000);                      // the dictionary lands now, and the screen is translated after it
  const out = {};
  out.sub = await p.evaluate(() => document.querySelector('#distSub').innerText);
  out.lang = await p.evaluate(() => document.documentElement.lang);
  const rep = await p.evaluate(async () => (await fetch('/api/reports/distribution')).json());
  out.from = rep.from; out.to = rep.to; out.cutoff = rep.expiry_cutoff;
  await p.evaluate(() => { window.print = () => {}; });
  await p.click('#distPv');
  await p.waitForTimeout(300);
  out.print = await p.evaluate(() => document.querySelector('#printArea').innerText.replace(/\s+/g, ' '));
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


NO_COST = r"""const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.goto(base + '/#/distribution');
  await p.waitForTimeout(1500);                     // the answer is refused: nothing to wait for but the refusal
  const out = {};
  out.table = await p.evaluate(() => !!document.querySelector('#distOut table'));
  out.link = await p.evaluate(() => !!document.querySelector('a[href="#/distribution"]'));
  out.text = await p.evaluate(() => document.querySelector('#distOut').innerText.replace(/\s+/g, ' '));
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


DOWNLOAD = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, out] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.goto(base + '/#/distribution');
  await p.waitForSelector('#distOut table', { timeout: 15000 });
  const [file] = await Promise.all([p.waitForEvent('download', { timeout: 30000 }), p.click('#distXl')]);
  await file.saveAs(out);                           // the real file the button hands the person
  console.log(JSON.stringify({ name: file.suggestedFilename() }));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


SWITCH = r"""const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, out] = process.argv.slice(1);
""" + LOGIN + r"""
  const prefs = (lang) => p.evaluate(async (l) => { await fetch('/api/me/prefs', { method: 'PUT',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ lang: l }) }); }, lang);
  await p.goto(base + '/#/distribution');
  await p.waitForSelector('#distOut table', { timeout: 15000 });
  const out1 = {};
  const [d1] = await Promise.all([p.waitForEvent('download', { timeout: 30000 }), p.click('#distXl')]);
  out1.first = d1.url();
  await prefs('en');                    // the language changes after the screen was drawn, and the page is not reloaded
  const [d2] = await Promise.all([p.waitForEvent('download', { timeout: 30000 }), p.click('#distXl')]);
  out1.second = d2.url();
  await d2.saveAs(out);
  await prefs('ar');
  const [d3] = await Promise.all([p.waitForEvent('download', { timeout: 30000 }), p.click('#distXl')]);
  out1.third = d3.url();
  console.log(JSON.stringify(out1));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


class DistScreen(APICase):
    def setUp(self):
        super().setUp()
        self.cd = CashDrawer(self.db)
        self.cd.open(self.ctx, 0)
        made = {}
        for name, form, qty, cost in (("PANADOL 24 TAB", "tab", 10, "12"), ("AMOXIL 12 CAP", "cap", 4, "8"),
                                      ("UNKNOWN FORM ITEM", None, 3, "5")):
            it = cat.create_item(self.db, self.ctx, {"name_en": name, "pack_size": 2, "public_price": 4000,
                                                     "dosage_form": form, "code": name[:8]})
            made[form] = it
            with self.db.transaction():
                b = inv.get_or_create_batch(self.db, self.ctx, it, "B1",
                                            (date.fromisoformat(today()) + timedelta(days=500)).isoformat())
                inv.post_movement(self.db, self.ctx, item_id=it, qty_delta=qty, batch_id=b,
                                  movement_type="purchase", unit_cost=Decimal(cost))
        s = Sales(self.db)                                   # one sale, so a share and a sold figure are not zero
        sid = s.create(self.ctx)
        d = s.add_line(self.ctx, sid, made["tab"], units=2)
        f = s.safety_check(self.ctx, sid)
        s.complete(self.ctx, sid, paid_cash=d["total"], safety_decisions={i: "ok" for i in range(len(f))})


@needs_browser
class TestTheScreen(DistScreen):
    def test_one_row_per_form_the_formless_row_and_the_totals(self):
        shot = os.environ.get("DIST_SHOT") or ""
        r = run_node(self, SCREEN, "owner", OWNER_PW, shot)
        self.assertEqual(r["head"][:5], ["الشكل الدوائي", "الأصناف", "الوحدات في المخزون", "العلب في المخزون",
                                        "قيمة المخزون"])
        self.assertEqual(r["head"][8:], ["بدون بيع ٩٠ يوم", "بدون بيع ٩٠ يوم — القيمة", "قرب الانتهاء", "نواقص ٩٠ يوم"])
        self.assertTrue(r["num"])                              # every count cell is a number cell (review P2-8)
        self.assertEqual([row[0] for row in r["rows"]], ["أقراص", "كبسولات", "بدون شكل دوائي"])
        self.assertEqual(r["rows"][0][1], "2")                # the tab: the API case's own Panadol and this test's item
        self.assertEqual(r["rows"][2][1], "1")                 # the formless item, on its own row
        self.assertEqual(r["total"][1], "4")                   # items in the totals row
        self.assertIn("قرب الانتهاء", r["sub"])
        self.assertIn("مخزن الصيدلية بس", r["sub"])      # review v4: the store is in the title line, not the notes only
        self.assertTrue(r["notes"])
        self.assertEqual(r["excel"], "/api/reports/distribution.xlsx")

    def test_the_screen_in_english(self):
        r = run_node(self, EN_SCREEN, "owner", OWNER_PW, os.environ.get("DIST_SHOT_EN") or "",
                     os.environ.get("DIST_PRINT_SHOT") or "")
        self.assertEqual(r["head"][0], "Dosage form")
        self.assertIn("No sale in 90 days", r["head"])
        self.assertIn("Short in 90 days", r["head"])
        self.assertEqual(r["first"], "Tablets")
        self.assertEqual(r["excel"], "/api/reports/distribution.xlsx?lang=en")
        # review P2-4: an English page reads its dates, not 07/12 which an English reader takes as 12 July
        self.assertRegex(r["sub"], r"\d{2} [A-Z][a-z]{2} \d{4} to \d{2} [A-Z][a-z]{2} \d{4}")
        self.assertNotIn("/", r["sub"])
        self.assertIn("pharmacy's own store only", r["sub"])
        self.assertIn("pharmacy's own store only", r["print"])
        self.assertIn("Printed", r["print"])                  # and the printed page's header too
        self.assertNotIn("طُبع", r["print"])
        self.assertEqual(r["printDir"], "ltr")
        rng = f"{en_day(r['from'])} to {en_day(r['to'])}"        # read from the report: the window moves with the day
        self.assertIn(rng, r["sub"])
        self.assertNotIn("/", r["print"])
        self.assertEqual(r["print"].count("Distribution table"), 1)   # the title once, not once in the header and
        self.assertEqual(r["print"].count(rng), 1)                   # once in the copied panel (review v2)
        # every word of the screen is translated, not only the headings: an untranslated key would leave Arabic
        for arabic in ("الشكل الدوائي", "قيمة المخزون", "بدون بيع ٩٠ يوم", "قرب الانتهاء", "نواقص ٩٠ يوم",
                       "قراءة فقط", "النسبة من المبيعات", "جدول التوزيع", "بدون شكل دوائي"):
            self.assertNotIn(arabic, r["text"])
        self.assertIn("Distribution table", r["text"])

    def test_the_dates_read_in_english_when_the_language_lands_after_the_screen(self):
        # owner 08/12: on a page whose dictionary arrives late, the line under the title kept the Arabic shape
        # (from 10/09/2026 to 08/12/2026) on an English screen. The dictionary is held back here, so the order
        # of the two is the same on every run.
        r = run_node(self, EN_LATE, "owner", OWNER_PW, "1500")
        rng = f"{en_day(r['from'])} to {en_day(r['to'])}"
        self.assertEqual(r["lang"], "en")
        self.assertIn(rng, r["sub"])
        self.assertNotIn("/", r["sub"])
        self.assertIn(f"before {en_day(r['cutoff'])}", r["sub"])
        self.assertIn(rng, r["print"])                                # and the paper reads the same as the screen
        self.assertNotIn("/", r["print"])

    def test_the_excel_button_hands_a_real_file(self):
        from openpyxl import load_workbook
        out = str(self.tmp / "distribution.xlsx")
        r = run_node(self, DOWNLOAD, "owner", OWNER_PW, out)
        self.assertEqual(r["name"], "جدول التوزيع.xlsx")
        wb = load_workbook(out)
        self.assertEqual(wb.sheetnames, ["الملخص", "الأصناف"])

    def test_the_file_follows_the_language_even_when_it_changes_after_the_screen_was_drawn(self):
        # the CI run that turned red on d97aaa0: an English screen handed over an Arabic sheet, because the link
        # was decided when the screen was drawn. No waiting on timers: each step clicks and reads the real file.
        from openpyxl import load_workbook
        out = str(self.tmp / "switched.xlsx")
        r = run_node(self, SWITCH, "owner", OWNER_PW, out)
        self.assertNotIn("lang=", r["first"])                 # drawn in Arabic: the plain link
        self.assertEqual(load_workbook(out).sheetnames, ["Summary", "Items"])   # switched to English: English file
        self.assertNotIn("lang=", r["third"])                 # and back to Arabic

    def test_a_manager_without_the_cost_permission_cannot_open_the_report_at_all(self):
        # review v3: the report needs costs.read, so a manager is refused the answer, not shown it without costs
        people.add_user(self.db, self.ctx, username="mgr9", full_name="M", password=PW, role_code="manager")
        r = run_node(self, NO_COST, "mgr9", PW)
        self.assertFalse(r["table"])                          # no report drawn at all
        self.assertFalse(r["link"])                           # and no link to it on the screen
        self.assertNotIn("الشكل الدوائي", r["text"])
