"""Owner 14/12/2026 (Telegram, 6:47 PM), the sale screen and the invoices list:

- «المفروض الحاجات دي زي اطبع اخر ايصال او التوصيلات المفتوحة يبقى ليها زراير ع الشاشة»: both are buttons on the
  screen, not links folded inside «روابط البيع».
- «المفروض لما اختار مثلاً في الصيدلية تبقى اوضح من كده و العكس» / «الالوان تكون اوضح من كده بكتير»: the chosen
  side of a two-way choice is a filled brand button.
- «البحث ده يكون متظبط اوتوماتيك مثلاً انه يرجع اسبوع»: the invoices list opens on the last 7 days.

Read as text out of app/web/app.js and app.css, like the other screen tests.
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
JS = (ROOT / "app/web/app.js").read_text(encoding="utf-8")
CSS = (ROOT / "app/web/app.css").read_text(encoding="utf-8")
EN = (ROOT / "app/web/i18n-en.js").read_text(encoding="utf-8")


def between(start, end):
    i = JS.index(start)
    return JS[i:JS.index(end, i)]


class TestSaleScreenButtons(unittest.TestCase):
    def test_the_two_links_are_buttons_outside_the_folded_block(self):
        row = between('<div class="row pos-actions noprint">', '</div>\n      <details id="posTools"')
        self.assertIn('id="posDeliv"', row)
        self.assertIn('id="posLast"', row)
        self.assertIn("التوصيلات المفتوحة", row)
        self.assertIn("اطبع آخر إيصال", row)

    def test_the_old_links_are_gone_from_the_folded_block(self):
        tools = between('<details id="posTools"', "</details>")
        self.assertNotIn('id="posDeliv"', tools)          # one element per id, and it is the button
        self.assertNotIn('id="posLast"', tools)

    def test_the_buttons_still_open_the_panel_they_fill(self):
        block = between("function bindPosExtras()", "// ------------------------------------------------------------------ shift:")
        self.assertIn('$("#posDeliv").addEventListener', block)
        self.assertIn('$("#posLast")?.addEventListener', block)
        self.assertIn("showTools();", block)              # a compact screen opens the block first

    def test_the_button_labels_have_english(self):
        self.assertIn('"🧾 اطبع آخر إيصال (رقم 0)":', EN)


class TestTheChosenSideIsClear(unittest.TestCase):
    def test_the_chosen_side_is_a_filled_button(self):
        self.assertIn(".seg2 button.on { background: var(--brand); color: var(--brand-ink);", CSS)

    def test_the_buttons_row_has_its_own_style(self):
        self.assertIn(".pos-actions {", CSS)


class TestTheInvoicesListOpensOnAWeek(unittest.TestCase):
    def test_the_advanced_list_starts_on_the_last_seven_days(self):
        block = between("async function viewSalesAdvanced()", "  const reportBox")
        self.assertIn('class="${k === "week" ? "on" : ""}"', block)
        self.assertIn("now.getDate() - 6", block)

    def test_the_simple_list_starts_on_a_week_too(self):
        block = between("async function viewSalesSimple()", "  let rows = []")
        self.assertIn('rangeBar("sRange", "week")', block)


if __name__ == "__main__":
    unittest.main()
