"""The oldest Python the program runs on is said in one place, and the gate, the install file and the README say that one (26/12/2026). They said
3.11, which cannot read one of the program's own files: it was let in, and stopped at the first screen that needs that file."""
import ast
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

import manage

ROOT = Path(__file__).resolve().parent.parent
OLDEST = "%d.%d" % manage.OLDEST_PYTHON
PROGRAM = [*ROOT.glob("*.py"), *(ROOT / "app").rglob("*.py")]


class TestOldestPython(unittest.TestCase):
    def test_the_words_say_it(self):
        readme, bat = ((ROOT / f).read_text(encoding="utf-8") for f in ("README.md", "scripts/windows/install.bat"))
        self.assertEqual(re.findall(r"Python (\d\.\d+) أو أحدث", readme), [OLDEST])
        self.assertEqual(re.findall(r"Python (\d\.\d+)(?:\+| or newer)", bat), [OLDEST, OLDEST])
        self.assertIn("sys.exit(sys.version_info < (%d, %d))" % manage.OLDEST_PYTHON, bat)

    def test_the_gate_holds_it(self):
        major, minor = manage.OLDEST_PYTHON
        for version in ((major, minor - 1, 9), (3, 8, 10), (2, 7, 18)):
            with self.assertRaises(RuntimeError, msg=version):
                manage._python_gate(version)
        for version in ((major, minor, 0), (major, minor + 1, 2), (4, 0, 0), sys.version_info):
            self.assertIsNone(manage._python_gate(version))

    def test_that_python_can_read_every_file_of_the_program(self):
        self.assertGreater(len(PROGRAM), 100)
        for f in PROGRAM:
            ast.parse(f.read_text(encoding="utf-8"), str(f), feature_version=manage.OLDEST_PYTHON)

    @unittest.skipUnless(shutil.which(f"python{OLDEST}"), f"Python {OLDEST} is not on this machine")
    def test_that_python_itself_reads_them(self):
        r = subprocess.run([shutil.which(f"python{OLDEST}"), "-c", "import sys\nfor f in sys.stdin.read().splitlines(): compile(open(f, encoding='utf-8').read(), f, 'exec')"],
                           input="\n".join(map(str, PROGRAM)), capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr[-1500:])


if __name__ == "__main__":
    unittest.main()
