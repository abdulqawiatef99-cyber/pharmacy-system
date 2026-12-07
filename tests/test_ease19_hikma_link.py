"""Owner 07/12/2026 (ease-of-use report, item 19-2): «مطالبة الحكمة» gets its own entry in «المزيد» at the first
level, and opening it shows the latest period straight away instead of an empty form waiting for «اعرض».
Read as text out of app/web/app.js, like the other screen tests. Synthetic data only."""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
JS = (ROOT / "app/web/app.js").read_text(encoding="utf-8")


def slice_from(start, end):
    i = JS.index(start)
    return JS[i:JS.index(end, i)]


class TestHikmaClaimInMore(unittest.TestCase):
    def test_the_claim_has_its_own_entry(self):
        self.assertIn('const NAV_MORE_EXTRA = [["hikma-claim", "مطالبة الحكمة"]];', JS)

    def test_the_entry_sits_in_the_more_menu_at_the_first_level(self):
        block = slice_from("function applyNav()", "const all = ")
        self.assertIn('menu.querySelector(`a[data-nav="${k}"]`)', block)      # the first-level menu, not a submenu
        self.assertIn("menu.append(a);", block)
        self.assertIn('a.href = `#/${k}`;', block)

    def test_the_entry_is_added_once_and_only_for_who_may_open_it(self):
        block = slice_from("function applyNav()", "const all = ")
        self.assertIn("if (!a) {", block)                                      # no duplicate on every navigation
        self.assertIn("a.hidden = !canScreen(k);", block)

    def test_the_claim_opens_on_the_latest_period(self):
        block = slice_from("async function viewHikmaClaim", "\n}\n")
        self.assertIn("اعرض", block)                                           # the period bar is still there
        # the last thing the screen does is read the period: opening it shows a figure, not a form waiting for a click
        self.assertIn("load().catch(", block[-200:])

    def test_the_label_has_english(self):
        en = (ROOT / "app/web/i18n-en.js").read_text(encoding="utf-8")
        self.assertIn('"مطالبة الحكمة":', en)


if __name__ == "__main__":
    unittest.main()
