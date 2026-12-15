"""The emoji map (design 10/12/2026) and the three defects it found in the code.

The rule is one meaning, one shape: ten symbols, each beside a word, and nothing else on a screen. The switch is
per person and starts on (owner 10/12/2026: «الإيموجي شغالة من الأول، وفيه مفتاح في الإعدادات يقفلها»); off is
exactly the screen as it was — so this file also pins the three defects that were wrong whether the switch is on
or off: symbols printed on the shift report, a warning sign on «مقفول», and the ← arrow sitting in 47 navigation
labels where the link text already says where it goes.

Synthetic data only: an invented pharmacy, an invented drawer and invented amounts."""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

from app.core import people
from app.printing import documents as docs, settings as rs
from app.sales.cash import CashDrawer
from tests.test_owner_plan_priority_1_2 import PlanCase

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "app" / "web"
APP_JS = (WEB / "app.js").read_text(encoding="utf-8")
APP_CSS = (WEB / "app.css").read_text(encoding="utf-8")

# every symbol the map has an opinion about: emoji blocks, dingbats, and the check/cross/warning marks
SYMBOL = re.compile("[\u2600-\u27bf\u2b00-\u2bff\U0001F300-\U0001FAFF]")


def _quoted(text: str) -> set:
    return set(re.findall(r'"([^"\\]*)"', text))


class TestTheSwitch(PlanCase):
    def test_it_starts_on_and_takes_only_off_or_on(self):
        # owner 10/12/2026: the symbols are on from the first day; the switch in «المظهر واللغة» turns them off
        self.assertEqual(people.get_prefs(self.db, self.ctx.user_id)["emoji"], "on")
        self.assertEqual(self.call("PUT", "/api/me/prefs", json={"emoji": "off"})["emoji"], "off")
        self.call("PUT", "/api/me/prefs", 422, json={"emoji": "yes"})                  # a made-up value is refused
        self.assertEqual(people.get_prefs(self.db, self.ctx.user_id)["emoji"], "off")

    def test_an_account_from_before_the_switch_reads_on(self):
        """No migration: the setting lives in the prefs JSON, and a person who never chose it reads the default."""
        with self.db.transaction():
            self.db.execute("UPDATE users SET prefs=? WHERE id=?",
                            (json.dumps({"theme": "dark", "font": "l"}), self.ctx.user_id))
        prefs = people.get_prefs(self.db, self.ctx.user_id)
        self.assertEqual((prefs["emoji"], prefs["theme"], prefs["font"]), ("on", "dark", "l"))


class TestTheTable(unittest.TestCase):
    """The map is one table in app.js; these read it as it is written, so the screen and the table cannot drift."""

    def block(self, start: str, end: str) -> str:
        return APP_JS[APP_JS.index(start):APP_JS.index(end)]

    def test_the_ten_symbols_are_the_whole_allowed_set(self):
        allowed = _quoted(self.block("const EMOJI_ALLOWED", "const EMOJI_SAME"))
        self.assertEqual(allowed, {"✓", "⚠", "✕", "⛔", "🖨", "🧾", "💰", "🛵", "🔔", "⚡"})

    @unittest.skipUnless(shutil.which("node"), "Node not available")
    def test_every_symbol_in_the_screens_is_answered_by_the_table(self):
        """When the switch is on, a symbol that is not one of the ten has to go: a check mark or a cross mark folds
        into ✓ ✕, and anything else is dropped — the word beside it always carries the meaning. A symbol the table
        has no answer for would survive on the screen by accident."""
        code = self.block("const EMOJI_ALLOWED", "function emojiNode")
        allowed = sorted(_quoted(self.block("const EMOJI_ALLOWED", "const EMOJI_SAME")))
        keep = sorted(_quoted(self.block("const EMOJI_KEEP", "const EMOJI_DROP")))   # ★ = «آخر صنف مُضاف», not «تم»
        symbols = sorted(set(SYMBOL.findall(APP_JS)))
        prog = code + "\nconst syms = " + json.dumps(symbols) + ";\n" \
               "process.stdout.write(JSON.stringify(syms.map((c) => [c, emojiText(c)])));\n"
        r = subprocess.run([shutil.which("node"), "-e", prog], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr[-1500:])
        left = [(c, out) for c, out in json.loads(r.stdout) if out not in ("", *allowed, *keep)]
        self.assertEqual(left, [], "symbols with no answer when the switch is on")

    @unittest.skipUnless(shutil.which("node"), "Node not available")
    def test_the_table_does_what_it_says(self):
        """The four check marks become ✓, the four cross marks ✕, ⚠️ becomes ⚠, and a symbol outside the ten goes —
        the word beside it stays. ★ marks the last line added to the invoice, which is not «تم», so it stays."""
        code = self.block("const EMOJI_ALLOWED", "function emojiNode")
        cases = [("✅ تم", "✓ تم"), ("✔ تم", "✓ تم"), ("❌ خطأ", "✕ خطأ"), ("✖ خطأ", "✕ خطأ"), ("✗ خطأ", "✕ خطأ"),
                 ("⚠️ زيادة", "⚠ زيادة"), ("🙈 مخفي", " مخفي"), ("🪙 مفيش فكة", " مفيش فكة"),
                 ("🤝 تعاقد", " تعاقد"), ("ℹ معلومة", " معلومة"),
                 ("⛔ حرجة", "⛔ حرجة"), ("🖨 طباعة", "🖨 طباعة"), ("🧾 إيصال", "🧾 إيصال"), ("★ آخر صنف", "★ آخر صنف")]
        prog = code + "\nprocess.stdout.write(JSON.stringify(cases.map(([a, b]) => [a, emojiText(a), b])));\n"
        prog = "const cases = " + json.dumps(cases) + ";\n" + prog
        r = subprocess.run([shutil.which("node"), "-e", prog], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr[-1500:])
        bad = [(a, got, want) for a, got, want in json.loads(r.stdout) if got != want]
        self.assertEqual(bad, [], "the table and the text it writes disagree")

    def test_the_list_symbol_stays_on_the_problem_line(self):
        """The ⛔/⚠ on an issue row comes from the stylesheet, and the row's own text does not carry it. v2 put a
        `content: none` on those rows for the switch being on — which is the default — so every problem line on
        the purchase and count screens lost its mark and only the colour was left saying it."""
        self.assertIn('.issues .err::before { content: "⛔ "; }', APP_CSS)
        self.assertIn(".issues .warn::before", APP_CSS)
        self.assertNotIn('data-emoji="on"] .issues', APP_CSS)     # nothing switches the list mark off


class TestTheThreeDefects(PlanCase):
    def test_the_shift_report_has_no_symbol_on_it(self):
        """The roll the thermal printer draws cannot print these at all, and the A4 page is the paper a pharmacy
        with no printer keeps. Both say the result as a word."""
        self.call("POST", "/api/cash/open", 201, json={"opening_cash": 10000})
        r = self.call("POST", "/api/cash/close", json={"shift_id": self.open_shift_id(), "float_ack": True,
                                                      "denominations": {"5000": 1}, "note": "نقص فكة"})
        rows = docs.shift_rows("صيدلية الاختبار", CashDrawer(self.db).report(self.ctx, r["id"]),
                               rs.get(self.db, self.ctx.org_id))
        text = " ".join(f"{label} {value}" for _kind, label, value in rows)
        self.assertEqual(SYMBOL.findall(text), [])
        self.assertIn("عجز", text)                       # the fact stays, as a word
        self.assertIn("الفكة للشيفت الجاي ناقصة", text)

    def test_the_shift_report_page_says_it_in_words_too(self):
        self.call("POST", "/api/cash/open", 201, json={"opening_cash": 10000})
        r = self.call("POST", "/api/cash/close", json={"shift_id": self.open_shift_id(), "float_ack": True,
                                                      "denominations": {"5000": 1}, "note": "نقص فكة"})
        page = self.c.get(f"/shift-report/{r['id']}", headers={"X-Requested-With": "pharm"}).text
        self.assertEqual(SYMBOL.findall(page), [])
        self.assertIn("عجز", page)

    def test_closed_is_a_word_and_not_a_warning(self):
        """«مقفول» on the hospital store is a switch the owner closed himself, not a fault: a warning sign there
        says «something is wrong» about something that is not."""
        self.assertNotIn('"⚠ مقفول"', APP_JS)
        self.assertIn('"مقفول"', APP_JS)

    def test_no_arrow_sits_in_a_navigation_label(self):
        """The link text already says where it goes; in an Arabic screen a left arrow beside «رجوع» points away."""
        self.assertEqual(re.findall(r">← ", APP_JS), [])
        self.assertEqual(re.findall(r" ←</a>", APP_JS), [])
        self.assertNotIn(">→ السابق<", APP_JS)
        self.assertNotIn(">التالي ←<", APP_JS)

    def test_a_direction_arrow_is_isolated_and_never_markup(self):
        """«09/12 10:00 ← 09/12 23:59» is data, not decoration: the arrow stays, isolated with invisible bidi marks so
        an RTL line cannot turn the two numbers around. <bdi> is HTML: inside a string that is escaped, printed or
        exported the user would read the tag itself, so those strings carry the isolates and no tag."""
        self.assertIn("${money(p[id].old)} <bdi>←</bdi> <b>", APP_JS)               # old price to new price (innerHTML)
        self.assertIn("${money(h.previous_price)} <bdi>←</bdi>", APP_JS)            # price history (innerHTML)
        self.assertIn("${tm(x.check_in)} <bdi>←</bdi> ${tm(x.check_out)}", APP_JS)  # attendance (innerHTML)
        self.assertIn('isoDir = (t) => `\\u2068${t}\\u2069`', APP_JS)             # the plain-text isolation itself
        for anchor in ("const sub = () =>", "رصيد ${l.qty}"):
            line = next((ln for ln in APP_JS.splitlines() if anchor in ln), "")
            self.assertTrue(line, anchor)
            self.assertIn('isoDir("←")', line)
            self.assertNotIn("<bdi>", line)

    def test_no_markup_reaches_esc_or_a_sheet(self):
        """The report range goes to esc() on the screen header, to the printout and to the Excel sheet: a tag in it
        would be read out as «<bdi>» by the user."""
        self.assertIn("${esc(sub())}", APP_JS)                      # the header of the sales-invoices screen
        self.assertIn('exportXlsx("فواتير البيع", sub()', APP_JS)   # the same range in the sheet
        self.assertIn("printPreview(box,", APP_JS)
        for ln in APP_JS.splitlines():
            if "exportXlsx(" in ln:
                self.assertNotIn("<bdi>", ln, ln[:80])

    def test_no_symbol_rides_inside_the_printed_count_report(self):
        """#cntVarBox is the element reportTools(\"count\") prints, so a ✕ inside its cells lands on the paper."""
        body = APP_JS[APP_JS.index("function countDiffCell(l) {"):]
        body = body[:body.index("\n}")]
        self.assertNotIn("✕", body)
        self.assertNotIn("PREFS.emoji", body)


if __name__ == "__main__":
    unittest.main()
