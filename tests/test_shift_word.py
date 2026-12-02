"""Review h-ux 3 (owner 29/11): the word is «الشيفت» and stays; «الوردية» never reaches a screen, a message or
the glossary that every later wording review follows."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class TestShiftWord(unittest.TestCase):
    def test_no_screen_or_message_says_the_old_word(self):
        found = []
        for f in [ROOT / "app" / "web" / "app.js", *(ROOT / "app").rglob("*.py")]:
            for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
                if "الوردية" in line:
                    found.append(f"{f.relative_to(ROOT)}:{n}")
        self.assertEqual(found, [])

    def test_the_glossary_keeps_the_shift(self):
        rows = [l for l in (ROOT / "docs" / "GLOSSARY.md").read_text(encoding="utf-8").splitlines()
                if re.match(r"\|\s*\S", l) and "الشيفت" in l]
        self.assertTrue(rows)
        self.assertTrue(all(re.match(r"\|\s*الوردية\s*\|\s*الشيفت\s*\|", r) for r in rows), rows)


if __name__ == "__main__":
    unittest.main()
