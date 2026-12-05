"""Review full-2026-12-04 M-039, follow-up: with the cost fields gone from the server, the purchases screen still
drew an empty «الإجمالي» column and an «المعتمد: …» line with no figure for a user without costs.read. Both are
now drawn only for a user who may see cost, like the rest of the cost UI in this file."""
from pathlib import Path
import unittest

JS = (Path(__file__).resolve().parents[1] / "app" / "web" / "app.js").read_text(encoding="utf-8")


class TestThePurchasesScreenHidesCostWhenItCannotSeeIt(unittest.TestCase):
    def screen(self) -> str:
        at = JS.index("const drawList = () => {")
        return JS[at:at + 4000]

    def test_the_total_column_is_drawn_only_with_costs_read(self):
        screen = self.screen()
        self.assertIn('${can("costs.read") ? th("total", "الإجمالي") : ""}', screen)
        self.assertIn('${can("costs.read") ? `<td>${money(amt(i))}</td>` : ""}', screen)

    def test_the_approved_line_is_drawn_only_with_costs_read(self):
        screen = self.screen()
        self.assertIn('can("costs.read") && n ? `<p><b>المعتمد:', screen)

    def test_the_estock_total_below_the_list_needs_cost_too(self):
        self.assertIn('if (asked && can("costs.read") && !purchaseQuery()', JS)
