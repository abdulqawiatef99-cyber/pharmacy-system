"""CI runs the suite in parts, each on a machine of its own: every test file is in exactly one of them."""
import importlib.util
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("ci_test_part", ROOT / "scripts" / "ci" / "test_part.py")
test_part = importlib.util.module_from_spec(spec)
spec.loader.exec_module(test_part)


class TestTheParts(unittest.TestCase):
    def test_every_file_the_full_suite_reads_is_in_one_part(self):
        ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        jobs = re.findall(r"part: \[([\d, ]+)\]", ci)
        self.assertEqual(len(jobs), 2, "Linux and Windows")
        for job in jobs:
            numbers = [int(n) for n in job.split(",")]
            self.assertEqual(numbers, list(range(1, len(numbers) + 1)))
            parts = test_part.parts(len(numbers))
            self.assertEqual(sorted(n for p in parts for n in p), sorted(p.stem for p in (ROOT / "tests").rglob("test*.py")))
            self.assertTrue(all(parts))
        # the parts are counted by the matrix: a second key beside «part» would double it and leave half the files out
        self.assertEqual(len(re.findall(r"\n      matrix:\n        part: \[[\d, ]+\]\n    \S", ci)), 2)
        self.assertEqual(ci.count("${{ matrix.part }}"), 2)
        self.assertEqual(ci.count("${{ strategy.job-total }}"), 2)

    def test_the_parts_are_the_same_on_every_machine_and_about_as_long(self):
        self.assertEqual(test_part.parts(4), test_part.parts(4))
        load = [sum(test_part.weight(ROOT / "tests" / f"{n}.py") for n in p) for p in test_part.parts(4)]
        self.assertLess(max(load), 1.2 * min(load))

    def part_of(self, files: dict) -> subprocess.CompletedProcess:
        """The whole of a small suite of these files, run as one part."""
        with tempfile.TemporaryDirectory() as tmp:
            for folder in ("tests", "scripts/ci"):
                (Path(tmp) / folder).mkdir(parents=True)
            for name, text in {"__init__.py": "", **files}.items():
                (Path(tmp) / "tests" / name).write_text(text, encoding="utf-8")
            shutil.copy(ROOT / "scripts" / "ci" / "test_part.py", Path(tmp) / "scripts" / "ci")
            return subprocess.run([sys.executable, "scripts/ci/test_part.py", "1", "1"], cwd=tmp, capture_output=True, text=True)

    def test_a_part_that_did_not_run_its_tests_is_red(self):
        passes = "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_a(self):\n        pass\n"
        fails = passes.replace("pass\n", "self.fail()\n")
        for name, files, code in (("passes", [passes], 0), ("ends the run itself", [passes + "\n\nraise SystemExit(0)\n"], 1), ("no tests in it", [""], 1),
                                  ("the first of two fails", [fails, passes], 1), ("the last of two cannot be read", [passes, "import nothing_of_that_name\n"], 1)):
            with self.subTest(name):
                got = self.part_of({f"test_{n}.py": text for n, text in enumerate(files)})
                self.assertEqual(got.returncode, code, got.stderr)

    def test_a_run_that_crosses_midnight_takes_the_new_day(self):
        """The first file ends the day; the second took «today» from the file the two share, read before midnight."""
        took = "import unittest\n\nimport __main__\nfrom tests import shared\nfrom tests.shared import TODAY\n\n\nclass T(unittest.TestCase):\n    def test_it(self):\n" \
               "        self.assertEqual((TODAY, shared.TODAY), (__main__.today(),) * 2)\n"
        got = self.part_of({"shared.py": "import __main__\n\nTODAY = __main__.today()\n", "test_1.py": took + "        __main__.today = lambda: 'the day after'\n", "test_2.py": took})
        self.assertEqual((got.returncode, re.findall(r"Ran \d+ tests?", got.stderr)), (0, ["Ran 2 tests"]), got.stderr)


if __name__ == "__main__":
    unittest.main()
