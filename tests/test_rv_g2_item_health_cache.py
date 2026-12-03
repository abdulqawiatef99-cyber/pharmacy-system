"""Review g-speed 2: the item data health report must not re-parse every item name on each open."""
import unittest
from unittest import mock

from app.catalog import service as cat
from app.reports import item_health as ih
from tests.test_api import APICase


class TestItemHealthNamesParsedOnce(APICase):
    def test_second_open_parses_no_name_again(self):
        for i in range(25):
            cat.create_item(self.db, self.ctx, {"name_en": f"Healthcheck {i} 500mg 21 tab", "public_price": 1000 + i,
                                                "pack_size": 6})
        first = ih.item_health(self.db, self.ctx)
        with mock.patch.object(ih, "parse_name", wraps=ih.parse_name) as parsed:
            second = ih.item_health(self.db, self.ctx)
        self.assertEqual(parsed.call_count, 0)
        self.assertEqual(first["counts"], second["counts"])
        self.assertGreaterEqual(first["counts"].get("pack_vs_name", 0), 25)

    def test_a_handed_out_answer_cannot_change_the_kept_one(self):
        a = ih.pack_problem("Mutate 10mg 21 tab", 6, "شريط")
        a["suggest"].append(99); a["text"] = "x"
        b = ih.pack_problem("Mutate 10mg 21 tab", 6, "شريط")
        self.assertNotIn(99, b["suggest"]); self.assertNotEqual(b["text"], "x")


if __name__ == "__main__":
    unittest.main()
