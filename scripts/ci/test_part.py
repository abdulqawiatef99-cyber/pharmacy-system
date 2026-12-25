"""One part of the test suite: python scripts/ci/test_part.py PART OF

The whole suite takes 35 minutes on one machine, and a slow one was stopped at the job's limit with nothing wrong in
the code (22/12/2026). In parts, each on its own machine, a pull request has its answer in about ten. Every test module
goes to exactly one part: the parts are worked out from the files, heaviest first, so that they end together, and
tests/test_ci_parts.py checks that nothing is left out. The full suite on one machine stays
`python -m unittest discover -s tests -t .`
"""
from __future__ import annotations

import ast
import importlib
import sys
import time
import traceback
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def weight(path: Path) -> float:
    """Seconds, roughly: a test in a real browser takes some three, and none on Windows, where there is no browser; another some eight
    hundredths."""
    seconds, in_browser = 0.5, 0.01 if sys.platform == "win32" else 3
    for c in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(c, ast.ClassDef):
            browser = any("browser" in ast.unparse(d) for d in c.decorator_list)
            seconds += (in_browser if browser else 0.08) * sum(getattr(f, "name", "").startswith("test") for f in c.body)
    return seconds


def modules() -> list[str]:
    return [p.stem for p in sorted((ROOT / "tests").glob("test*.py"))]


def parts(of: int) -> list[list[str]]:
    out: list[tuple[float, list[str]]] = [(0.0, []) for _ in range(of)]
    for heavy, name in sorted(((weight(ROOT / "tests" / f"{n}.py"), n) for n in modules()), reverse=True):
        n = min(range(of), key=lambda i: out[i][0])
        out[n] = (out[n][0] + heavy, [*out[n][1], name])
    return [sorted(names) for _, names in out]


class _Timed(unittest.TextTestResult):
    """Says at the end which modules took longest, so that a part that grows is seen."""
    took: dict[str, float] = {}

    def startTest(self, test):
        self._start = time.perf_counter()
        super().startTest(test)

    def stopTest(self, test):
        name = type(test).__module__
        self.took[name] = self.took.get(name, 0.0) + time.perf_counter() - self._start
        super().stopTest(test)


def today() -> date:
    """The day on the clock the suite runs on: the pharmacy's (tests/__init__.py)."""
    return date.today()


class _EachOnItsDay(unittest.TestSuite):
    """The files one after the other, each read when its turn comes. Many of them take «today» while they are read: read all at once, a run
    begun before midnight and ended after it was red in 41 tests of nine files, with nothing wrong in the code (26/12/2026). So when the day has
    turned, what was read the day before is read again."""

    def __init__(self, names: list[str]):
        super().__init__()
        self.names = names

    def run(self, result, debug=False):
        tests = importlib.import_module("tests")            # it sets the clock
        day = today()
        for name in self.names:
            if day != today():
                day = today()
                for old in [m for m in sys.modules if m.startswith("tests.")]:
                    del sys.modules[old]
                    vars(tests).pop(old[6:], None)          # `from tests import x` looks here first
            unittest.defaultTestLoader.loadTestsFromName(f"tests.{name}").run(result)
        return result


def main(part: int, of: int) -> int:
    names = parts(of)[part - 1]
    print(f"part {part} of {of}: {len(names)} of {len(modules())} test files", flush=True)
    try:
        result = unittest.TextTestRunner(resultclass=_Timed).run(_EachOnItsDay(names))
    except SystemExit:          # a file that calls sys.exit() while it is read would end the part as if it had passed
        traceback.print_exc()
        return 1
    for name, seconds in sorted(_Timed.took.items(), key=lambda x: -x[1])[:15]:
        print(f"{seconds:7.1f} s  {name}")
    return 0 if result.wasSuccessful() and result.testsRun else 1


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    sys.exit(main(int(sys.argv[1]), int(sys.argv[2])))
