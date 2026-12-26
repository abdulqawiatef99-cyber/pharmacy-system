"""A supplier's sheet whose discounts are all 1 or less (issue 284): 1 is one per cent, never a free invoice, and 0.5 is what the
sheet's own net prices or line totals say it is. Invented data."""
import random
import unittest
from decimal import Decimal

from app.purchasing.importers.table import grid_to_invoice

HEAD = ["الصنف", "الكمية", "سعر الجمهور", "الخصم"]


def discounts(head, *rows):
    return [line.discount_pct for line in grid_to_invoice([head, *rows]).lines]


class TestDiscountOfOne(unittest.TestCase):
    def test_a_column_of_ones_is_one_per_cent(self):
        self.assertEqual(discounts(HEAD, ["Zantab 20 tab", 2, 100, 1]), [1])
        self.assertEqual(discounts(HEAD, ["Zantab 20 tab", 2, 100, 1], ["Zancap 20 cap", 1, 50, 0], ["Zansyr 60 ml", 1, 40, 1.0]), [1, 0, 1])

    def test_a_one_beside_a_total_of_nothing_is_a_free_line(self):
        for name, free, paid in (("الاجمالي", 0, 198), ("صافي السعر", 0, 99)):
            self.assertEqual(discounts(HEAD + [name], ["Zantab 20 tab", 2, 100, 1, free]), [100], name)
            self.assertEqual(discounts(HEAD + [name], ["Zantab 20 tab", 2, 100, 1, paid]), [1], name)
            self.assertEqual(discounts(HEAD + [name], ["Zantab 20 tab", 2, 100, 1, free], ["Zancap 20 cap", 2, 100, 20, 160 if paid == 198 else 80]), [1, 20], name)      # a column of per cents

    def test_the_sheets_own_figures_say_what_a_half_is(self):
        for name, value in (("الاجمالي", 199), ("صافي السعر", 99.5)):
            self.assertEqual(discounts(HEAD + [name], ["Zantab 20 tab", 2, 100, 0.5, value]), [Decimal("0.5")], name)
        self.assertEqual(discounts(HEAD + ["الاجمالي"], ["Zantab 20 tab", "2+1", 100, 0.5, 100]), [50])

    def test_fractions_are_read_as_before(self):
        free = ["Zancap 20 cap", 1, 50, 1]
        self.assertEqual(discounts(HEAD, ["Zantab 20 tab", 2, 100, 0.25], free), [25, 100])
        self.assertEqual(discounts(HEAD + ["الاجمالي"], ["Zantab 20 tab", 2, 100, 0.25, 150], free + [0]), [25, 100])
        # totals with the tax on top fit neither reading: they do not vote
        self.assertEqual(discounts(HEAD + ["الاجمالي"], ["Zantab 20 tab", 2, 100, 0.25, 171]), [25])

    def test_random_sheets_read_back_what_was_written(self):
        rnd = random.Random(284)
        for n in range(400):
            fractions = rnd.random() < 0.5
            real = [Decimal(rnd.randint(500, 4500) if fractions else rnd.randint(10, 100)) / 100 for _ in range(rnd.randint(1, 6))]
            rows = []
            for i, pct in enumerate(real):
                qty, price = rnd.randint(1, 20), Decimal(rnd.randint(1000, 90000)) / 100
                total = round(qty * price * (100 - pct) / 100, 2)
                rows.append([f"Zan {i} tab", qty, float(price), float(pct / 100 if fractions else pct), float(total)])
            self.assertEqual(discounts(HEAD + ["الاجمالي"], *rows), real, (n, fractions, rows))


if __name__ == "__main__":
    unittest.main()
