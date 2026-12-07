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
        self.assertIn('const NAV_MORE_EXTRA = [["hikma-claim", "مطالبة الحكمة", ["costs.read", "sales.totals"]]];', JS)

    def test_the_entry_sits_in_the_more_menu_at_the_first_level(self):
        block = slice_from("function applyNav()", "const all = ")
        self.assertIn("menu.append(a);", block)                                # the first-level menu, not a submenu
        self.assertIn('a.href = `#/${k}`;', block)

    def test_the_entry_is_added_once_and_only_for_who_may_open_it(self):
        block = slice_from("function applyNav()", "const all = ")
        self.assertIn("if (!a) {", block)                                      # no duplicate on every navigation
        self.assertIn("a.hidden = !perms.every(", block)

    # Codex P2 on #694, first finding: the entry may have been moved to the bar by the person's own order, and then
    # «المزيد» does not hold it any more. Looking for it in the menu alone made a second link on every navigation.
    def test_the_entry_is_looked_for_in_the_whole_bar_not_only_in_the_more_menu(self):
        block = slice_from("function applyNav()", "const all = ")
        self.assertIn('let a = nav.querySelector(`a[data-nav="${k}"]`);', block)
        self.assertNotIn("menu.querySelector", block)                          # the menu alone is not where it lives

    # Codex P2 on #694, second finding: the claim's screen needs costs.read AND sales.totals
    # (app/reports/hikma_claim.py:157-158), so a link shown on costs.read alone opens on a refusal.
    def test_the_entry_needs_both_permissions_the_report_itself_needs(self):
        self.assertIn('const NAV_MORE_EXTRA = [["hikma-claim", "مطالبة الحكمة", ["costs.read", "sales.totals"]]];', JS)
        block = slice_from("function applyNav()", "const all = ")
        self.assertIn("a.hidden = !perms.every((p) => ME.permissions.includes(p));", block)
        claim = (ROOT / "app/reports/hikma_claim.py").read_text(encoding="utf-8")
        self.assertIn('ctx.require("costs.read")', claim)                      # the report's own two, not one
        self.assertIn('ctx.require("sales.totals")', claim)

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
