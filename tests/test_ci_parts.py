"""CI runs the suite in parts, each on a machine of its own: every test file is in exactly one of them."""
import importlib.util
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("ci_test_part", ROOT / "scripts" / "ci" / "test_part.py")
test_part = importlib.util.module_from_spec(spec)
spec.loader.exec_module(test_part)


class TestTheParts(unittest.TestCase):
    def test_every_file_the_full_suite_reads_is_in_one_part(self):
        ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        numbers = [int(n) for n in re.search(r"part: \[([\d, ]+)\]", ci)[1].split(",")]
        self.assertEqual(numbers, list(range(1, len(numbers) + 1)))
        parts = test_part.parts(len(numbers))
        self.assertEqual(sorted(n for p in parts for n in p), sorted(p.stem for p in (ROOT / "tests").rglob("test*.py")))
        self.assertTrue(all(parts))

    def test_the_parts_are_the_same_on_every_machine_and_about_as_long(self):
        self.assertEqual(test_part.parts(4), test_part.parts(4))
        load = [sum(test_part.weight(ROOT / "tests" / f"{n}.py") for n in p) for p in test_part.parts(4)]
        self.assertLess(max(load), 1.2 * min(load))


if __name__ == "__main__":
    unittest.main()
