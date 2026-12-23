"""Owner 07/12/2026 (ease-of-use report, item 19-3): a «ملصق» button beside every item in the quick-add results of a
purchase invoice and on every invoice line, printing the count that item was last printed with. The count lives on
this PC (localStorage) beside the remembered tick of the invoice labels dialog: no endpoint, no server setting.
Read as text out of app/web/app.js, like the other screen tests. Synthetic data only."""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
JS = (ROOT / "app/web/app.js").read_text(encoding="utf-8")


def slice_from(start, end):
    i = JS.index(start)
    return JS[i:JS.index(end, i)]


class TestItemLabelButton(unittest.TestCase):
    def test_the_button_carries_the_item_and_the_count_it_was_last_printed_with(self):
        btn = slice_from("const labelBtn = (id)", "const printItemLabel")
        self.assertIn('data-lbl-item="${esc(id)}"', btn)          # not data-label: the cells use that for layout
        self.assertIn("${lblCount(id)}", btn)                     # the count the person last printed
        self.assertIn(">ملصق <b>", btn)

    def test_the_first_time_is_one_and_the_printer_limit_is_kept(self):
        helpers = slice_from("const lblCount = (id)", "// data-lbl-item")
        self.assertIn("return n > 0 ? Math.min(500, n) : 1;", helpers)
        said = slice_from("const lblSaid = (id, n)", "// data-lbl-item")
        self.assertIn("Math.max(1, Math.min(500, parseInt(n, 10) || 1))", said)
        self.assertIn("localStorage.setItem(LBL_COUNT_KEY", said)

    def test_the_button_sits_beside_every_search_result_and_every_line(self):
        results = slice_from('$("#qaRes").innerHTML = (code ?', '.join("")')
        self.assertIn("${labelBtn(r.id)}", results)
        line = slice_from("function renderLine(l)", "\n}\n")
        self.assertIn('${l.item_id ? labelBtn(l.item_id) : ""}', line)

    def test_it_prints_through_the_existing_label_path(self):
        fn = slice_from("const printItemLabel = (id)", "\n")
        self.assertIn("printLabels([[id, lblCount(id)]])", fn)
        self.assertNotIn("api(", fn)                              # no new endpoint, no new request shape

    def test_one_handler_prints_for_any_of_them(self):
        handler = slice_from('document.addEventListener("click", (e) => {\n  const b = e.target.closest?.("[data-lbl-item]");',
                             "});")
        self.assertIn("printItemLabel(b.dataset.lblItem);", handler)

    def test_the_count_is_remembered_where_it_is_typed(self):
        dialog = slice_from("const picks = rows.map((r, i) =>", "if (!waits")
        self.assertIn("printed.forEach((k, id) => lblSaid(id, k));", dialog)      # the labels dialog: what was printed
        card = slice_from('$("#lbGo")?.addEventListener', "  });")
        self.assertIn("lblSaid(id, n);", card)                    # the item card's own label print

    # Codex P2 on #695: the number was written once, when the line was drawn, so a count set afterwards (the invoice
    # labels dialog, the item card) left the button reading «1» while its press printed 30.
    def test_every_button_on_the_screen_follows_the_stored_count(self):
        paint = slice_from("const lblPaint = () =>", "const lblSaid")
        self.assertIn('document.querySelectorAll("[data-lbl-item]")', paint)
        self.assertIn("n.textContent = lblCount(b.dataset.lblItem);", paint)

    def test_a_count_set_from_any_place_repaints_the_buttons(self):
        said = slice_from("const lblSaid = (id, n)", "// data-lbl-item")
        self.assertIn("lblPaint();", said)                        # the buttons follow the number where it is stored
        dialog = slice_from("const picks = rows.map((r, i) =>", "if (!waits")
        self.assertIn("printed.forEach((k, id) => lblSaid(id, k));", dialog)      # the labels dialog: what was printed
        card = slice_from('$("#lbGo")?.addEventListener', "  });")
        self.assertIn("lblSaid(id, n);", card)                    # the item card's own label print
        btn = slice_from("const printItemLabel = (id)", "\n")
        self.assertIn(".then(lblPaint)", btn)                     # and the button's own press

    def test_the_label_has_english(self):
        en = (ROOT / "app/web/i18n-en.js").read_text(encoding="utf-8")
        self.assertIn('"ملصق":', en)


if __name__ == "__main__":
    unittest.main()
