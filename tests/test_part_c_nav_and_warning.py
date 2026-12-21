"""The warning on the printing screen says what the program does, and the nav path is written down (جزء ج, 21/12).

Two sentences were wrong or missing:

1. With the shaping library absent, the bold warning promised «سيُطبع الإيصال من المتصفح». It does not: when a
   direct printer is configured the receipt is not printed and no page opens — the cashier is told to print the
   invoice from its own page. The sentence now says that. **The behaviour is unchanged**: this patch moves words,
   and the test below pins the words, not the print path.
2. The «المزيد» menu is a closed `<details>`, so a browser test cannot click the links inside it and the failure
   reads as if the screen were broken. `docs/UI-NAV.md` says to open the screen by its address instead.
"""
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class TestTheWarningTellsTheTruth(unittest.TestCase):
    def test_the_shaping_warning_no_longer_promises_browser_printing(self):
        js = (ROOT / "app" / "web" / "app.js").read_text(encoding="utf-8")
        self.assertNotIn("سيُطبع الإيصال من المتصفح", js)
        self.assertIn("فاطبعه من صفحة الفاتورة على الشاشة", js)      # what actually happens, and what he must do
        self.assertIn("ولا يُفتح الدرج إلا إذا اختيرت الطابعة", js)     # the drawer part was true and stays

    def test_the_english_says_the_same(self):
        js = (ROOT / "app" / "web" / "i18n-en.js").read_text(encoding="utf-8")
        self.assertNotIn("the receipt will print from the browser", js)
        self.assertIn("print it from the invoice page on screen", js)

    def test_the_old_promise_is_not_left_in_any_translation(self):
        js = (ROOT / "app" / "web" / "i18n-en.js").read_text(encoding="utf-8")
        for line in js.splitlines():
            if "تشكيل الحروف العربية" in line and ":" in line:
                self.assertNotIn("سيُطبع الإيصال من المتصفح", line, line[:120])


class TestTheNavPathIsWrittenDown(unittest.TestCase):
    def test_the_note_exists_and_names_the_address(self):
        doc = (ROOT / "docs" / "UI-NAV.md").read_text(encoding="utf-8")
        self.assertIn("#/system", doc)
        self.assertIn("navMore", doc)          # names the closed menu that causes it

    def test_the_page_points_at_the_note(self):
        html = (ROOT / "app" / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn("docs/UI-NAV.md", html)
        # the note sits beside the menu it is about
        before = html.split('id="navMore"')[0]
        self.assertIn("UI-NAV.md", before[-800:])

    def test_the_screens_the_note_names_exist_in_the_page(self):
        html = (ROOT / "app" / "web" / "index.html").read_text(encoding="utf-8")
        for view in ("system", "users", "audit"):
            self.assertIn(f'data-nav="{view}"', html, view)


if __name__ == "__main__":
    unittest.main()
