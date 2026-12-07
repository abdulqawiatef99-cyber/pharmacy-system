"""Owner 07/12/2026 (ease-of-use report, item 19-1): eight task tiles on the home screen — مرتجع، مخزن الحكمة، طباعة
باركود، تعديل سعر، مطالبة، الجرد، شراء، بيع. Links only: no logic behind a tile, and a tile whose screen this person
may not open is not drawn. Read as text out of app/web/app.js, like the other screen tests. Synthetic data only."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
JS = (ROOT / "app/web/app.js").read_text(encoding="utf-8")
EN = (ROOT / "app/web/i18n-en.js").read_text(encoding="utf-8")

ORDER = [("exchange", "مرتجع"), ("hospital-store", "مخزن الحكمة"), ("items", "طباعة باركود"),
         ("items", "تعديل سعر"), ("hikma-claim", "مطالبة"), ("counts", "الجرد"),
         ("purchases", "شراء"), ("pos", "بيع")]


def slice_from(start, end):
    i = JS.index(start)
    return JS[i:JS.index(end, i)]


class TestHomeTaskTiles(unittest.TestCase):
    def test_the_eight_tasks_in_the_owner_order(self):
        found = re.findall(r'\["([a-z-]+)", "([^"]+)"\]', slice_from("const HOME_TASKS = [", "const homeTasksHtml"))
        self.assertEqual(found, ORDER)

    def test_every_tile_opens_a_screen_the_program_knows(self):
        for key, _ in ORDER:
            self.assertTrue(re.search(rf'^\s+"?{re.escape(key)}"?: \[', JS, re.M),
                            f"no screen {key} for the tile")

    def test_a_tile_is_a_link_with_no_logic_behind_it(self):
        block = slice_from("const homeTasksHtml", "\n};")
        self.assertIn('<a class="tile" href="#/${k}">', block)
        self.assertNotIn("addEventListener", block)
        self.assertNotIn("api(", block)
        self.assertNotIn("onclick", block)

    def test_a_screen_this_person_may_not_open_has_no_tile(self):
        block = slice_from("const homeTasksHtml", "\n};")
        self.assertIn("HOME_TASKS.filter(([k]) => canScreen(k))", block)

    def test_the_home_screen_draws_the_tiles(self):
        self.assertIn("${homeTasksHtml()}", slice_from("async function viewHome", "\n}\n"))

    def test_every_tile_label_has_english(self):
        for _, label in ORDER:
            self.assertIn(f'"{label}":', EN, f"no English for {label}")


if __name__ == "__main__":
    unittest.main()
