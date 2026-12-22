"""The period line of a report in English: «من 01/12/2026 إلى 05/12/2026» must never reach an English screen as
"from 01/12/2026 to 05/12/2026" (manager 08/12). One builder (rangeText) decides the language at the moment the line
is used, never at the draw; a line written into the page carries data-sub, so it is built again when the English
dictionary lands after the screen.

Synthetic data only."""
import json
import os
import re
import shutil
import subprocess
import unittest
from pathlib import Path

from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "app" / "web" / "app.js"
ARABIC = re.compile(r"[\u0600-\u06FF]")
EN_DAY = r"\d{2} [A-Z][a-z]{2} \d{4}"


def app_js() -> str:
    return APP.read_text(encoding="utf-8")


def one_line(js: str, anchor: str) -> str:
    """The whole declaration on one line: the other date tests cut app.js the same way."""
    at = js.index(anchor)
    return js[at:js.index("\n", at)]


def builder_js() -> str:
    """The app's own date helpers and the one period builder, cut out of app.js and run under node."""
    js = app_js()
    start = js.index("const MONTHS_AR = ")
    end = js.index('if (typeof document !== "undefined") {', start)
    esc = 'const esc = (v) => String(v ?? "");\n'   # a pass-through: these values carry no markup characters
    return (esc + one_line(js, "const MON3 = ") + "\n" + one_line(js, "const isEn = ") + "\n" + one_line(js, "const rangeText = ") + "\n"
            + one_line(js, "const subSpan = ") + "\n" + js[start:end])


def function_body(js: str, name: str) -> str:
    """One screen's own source, from its declaration to the next top-level function."""
    at = js.index(f"async function {name}(")
    nxt = [m.start() for m in re.finditer(r"\n(?:async )?function \w+\(", js[at + 1:])]
    return js[at:at + 1 + min(nxt)] if nxt else js[at:]


@unittest.skipUnless(shutil.which("node"), "Node not available")
class TestTheOneBuilder(unittest.TestCase):
    """What the builder says in each language, and when it reads the language."""

    def setUp(self):
        # a clear failure on the code before the fix, not a helper that is missing from the cut
        self.assertIn("const subSpan = ", app_js(), "the one builder ships with the page marker")

    def run_js(self, body: str):
        code = builder_js() + "\nconsole.log(JSON.stringify([" + body + "]));"
        r = subprocess.run([shutil.which("node"), "-e", code], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr[-1500:])
        return json.loads(r.stdout)

    def test_arabic_is_the_same_line_it_always_was(self):
        self.assertEqual(self.run_js('rangeText("2026-12-01", "2026-12-05", false), rangeText("2026-12-05", "2026-12-05", false)'),
                         ["من 01/12/2026 إلى 05/12/2026", "يوم 05/12/2026"])

    def test_english_reads_its_own_dates_and_no_slash(self):
        # 10/09/2026 reads as 9 October to an English reader; the line says 10 Sep 2026 instead
        self.assertEqual(self.run_js('rangeText("2026-09-10", "2026-12-08", true), rangeText("2026-12-05", "2026-12-05", true)'),
                         ["10 Sep 2026 to 08 Dec 2026", "05 Dec 2026"])
        for s in self.run_js('rangeText("2026-09-10", "2026-12-08", true), rangeText("2026-12-05", "2026-12-05", true)'):
            self.assertNotIn("/", s)
            self.assertIsNone(ARABIC.search(s))

    def test_the_language_is_read_when_the_line_is_built_not_when_it_is_stored(self):
        # the defect was a line built once and translated afterwards: the same call must answer in the language
        # that is on at that moment
        self.assertEqual(self.run_js('(() => { const a = rangeText("2026-09-10", "2026-12-08");'
                                     ' globalThis.I18N = { on: true }; const b = rangeText("2026-09-10", "2026-12-08");'
                                     ' globalThis.I18N = { on: false }; const c = rangeText("2026-09-10", "2026-12-08");'
                                     " return [a, b, c]; })()")[0],
                         ["من 10/09/2026 إلى 08/12/2026", "10 Sep 2026 to 08 Dec 2026", "من 10/09/2026 إلى 08/12/2026"])

    def test_a_range_that_carries_a_time_is_left_as_it_is(self):
        self.assertEqual(self.run_js('rangeText("2026-12-05T10:00:00Z", "2026-12-05T12:00:00Z", false)'),
                         ["من 2026-12-05T10:00:00Z إلى 2026-12-05T12:00:00Z"])
        self.assertEqual(self.run_js('rangeText("2026-12-05T10:00:00Z", "2026-12-05T12:00:00Z", true)'),
                         ["2026-12-05T10:00:00Z to 2026-12-05T12:00:00Z"])

    def test_nothing_to_show_is_an_empty_line_not_a_dangling_word(self):
        self.assertEqual(self.run_js('rangeText(null, null, true), rangeText(null, null, false)'), ["", ""])

    def test_the_span_carries_both_days_so_the_page_can_build_it_again(self):
        self.assertEqual(self.run_js('subSpan("2026-09-10", "2026-12-08"), subSpan("", "")'),
                         ['<span data-sub="2026-09-10|2026-12-08">من 10/09/2026 إلى 08/12/2026</span>', ""])


class TestEveryReportUsesTheOneBuilder(unittest.TestCase):
    """No screen builds its own period line, and no line goes into the page without the marker that rebuilds it."""

    def test_the_second_builder_is_gone(self):
        js = app_js()
        self.assertNotIn("dmyRange", js)
        # the one Arabic shape lives in rangeText only
        self.assertEqual(js.count("`من ${dmyDay(f)} إلى ${dmyDay(t)}`"), 1)
        self.assertEqual(js.count("`يوم ${dmyDay(f)}`"), 1)

    def test_no_period_line_is_written_into_the_page_unmarked(self):
        # a line put into innerHTML as plain text keeps the language of the draw: it has to be subSpan
        offenders = [ln for ln in app_js().splitlines() if "esc(rangeText(" in ln and "const subSpan = " not in ln]
        self.assertEqual(offenders, [])

    def test_every_screen_that_shows_the_line_in_the_page_carries_the_marker(self):
        js = app_js()
        for screen in ("viewMoney", "viewSuppliers", "viewExpenses", "viewProfit", "viewOwnerReports", "viewReports",
                       "viewSalesSimple"):
            self.assertIn("subSpan(", function_body(js, screen), screen)

    def test_the_page_listens_for_the_dictionary_and_builds_the_line_again(self):
        js = app_js()
        self.assertIn("data-sub", js)
        self.assertIn('document.addEventListener("pharm:lang", () => refreshSubs());', js)
        self.assertIn('root.querySelectorAll("[data-sub]")', js)

    def test_the_builder_stays_on_one_line_for_the_tests_that_cut_it_out(self):
        js = app_js()
        self.assertEqual(js.count("\nconst rangeText = "), 1)
        self.assertRegex(one_line(js, "const rangeText = "), r"\);\s*(//.*)?$")
        self.assertIn("en = isEn()", one_line(js, "const rangeText = "))


EN_LATE = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, hold] = process.argv.slice(1);
""" + LOGIN + r"""
  // the dictionary is held back: the screen is drawn before it arrives, then the page is translated after it,
  // which is the order that produced the wrong line on 08/12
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
  const out = {};
  await p.goto(base + '/#/expenses');
  await p.waitForSelector('#exRep h2', { timeout: 15000 });
  await p.waitForTimeout(3000);                     // the dictionary lands now, and the screen is translated after it
  out.lang = await p.evaluate(() => document.documentElement.lang);
  out.expenses = await p.evaluate(() => document.querySelector('#exRep h2').innerText.trim());
  // the same day on both sides: one date, not "day 05/12/2026"
  await p.click('#exRange [data-rp="today"]');
  await p.waitForTimeout(800);
  out.today = await p.evaluate(() => document.querySelector('#exRep h2').innerText.trim());
  await p.goto(base + '/#/suppliers');
  await p.waitForSelector('#stBox b', { timeout: 15000 });
  out.suppliers = await p.evaluate(() => document.querySelector('#stBox b').innerText.trim());
  await p.goto(base + '/#/owner-reports');
  await p.waitForSelector('#orBox h2', { timeout: 15000 });
  out.owner = await p.evaluate(() => document.querySelector('#orBox h2').innerText.trim());
  // the printed page of a screen whose line is built at the click
  await p.goto(base + '/#/purchases');
  await p.waitForSelector('#puBox', { timeout: 15000 });
  await p.evaluate(() => { window.print = () => {}; });
  await p.click('[data-pv="pur"]');
  await p.waitForTimeout(400);
  out.print = await p.evaluate(() => document.querySelector('#printArea').innerText.replace(/\s+/g, ' '));
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestTheScreensInEnglish(APICase):
    """The line on a real screen, with the dictionary arriving after the draw."""

    def test_the_period_line_is_english_on_every_screen(self):
        r = run_node(self, EN_LATE, "owner", OWNER_PW, "1500")
        self.assertEqual(r["lang"], "en")
        for where in ("expenses", "suppliers", "owner"):
            self.assertRegex(r[where], EN_DAY, where)
            self.assertNotIn("/", r[where], where)
            self.assertIsNone(ARABIC.search(r[where]), where)
        # the same day on both sides: one English date, no "to" and no Arabic word «يوم»
        self.assertRegex(r["today"], EN_DAY + r"$")
        self.assertNotIn(" to ", r["today"])
        self.assertNotIn("/", r["today"])
        # and the paper of a screen that builds its line at the click
        self.assertRegex(r["print"], EN_DAY)
        self.assertNotIn("/", r["print"])


if __name__ == "__main__":
    unittest.main()
