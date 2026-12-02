"""Owner request 2 Dec 2026: when an item is also in another open sales invoice, the sales screen says so
(note only: no reservation, no change to any sales rule). Synthetic data only."""
from pathlib import Path

from tests.test_sales import SalesCase


class TestOpenInvoiceNote(SalesCase):
    def test_line_carries_quantity_held_in_other_open_invoice(self):
        a = self.s.create(self.ctx)
        b = self.s.create(self.ctx)
        self.s.add_line(self.ctx, a, self.pan, units=3)
        da = self.s.get(self.ctx, a)
        self.assertNotIn("other_open_qty", da["lines"][0])        # nothing elsewhere yet
        db_ = self.s.add_line(self.ctx, b, self.pan, units=2)
        self.assertEqual(db_["lines"][0]["other_open_qty"], 3)     # b sees a's 3 units
        self.assertEqual(self.s.get(self.ctx, a)["lines"][0]["other_open_qty"], 2)

    def test_note_only_no_reservation_and_no_rule_change(self):
        a = self.s.create(self.ctx)
        b = self.s.create(self.ctx)
        self.s.add_line(self.ctx, a, self.pan, units=10)
        d = self.s.add_line(self.ctx, b, self.pan, units=3)       # 13 on hand: still sellable though a holds 10
        self.assertEqual(d["lines"][0]["other_open_qty"], 10)
        self.assertNotIn("problem", d["lines"][0])
        d = self.s.complete(self.ctx, b, paid_cash=d["total"], safety_decisions=self.ack_all(b))
        self.assertEqual(d["status"], "completed")

    def test_screen_shows_the_note_text(self):
        js = (Path(__file__).parent.parent / "app" / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn("موجود في فاتورة مفتوحة تانية: ${esc(fmtStock(l.other_open_qty", js)
