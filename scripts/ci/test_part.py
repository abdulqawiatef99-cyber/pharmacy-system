"""One part of the test suite: python scripts/ci/test_part.py PART OF

The whole suite takes 35 minutes on one machine, and a slow one was stopped at the job's limit with nothing wrong in
the code (22/12/2026). In parts, each on its own machine, a pull request has its answer in about ten. Every test module
goes to exactly one part: the parts are worked out from the files, heaviest first, so that they end together, and
tests/test_ci_parts.py checks that nothing is left out. The full suite on one machine stays
`python -m unittest discover -s tests -t .`
"""
from __future__ import annotations

import ast
import sys
import time
import traceback
import unittest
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


def main(part: int, of: int) -> int:
    names = parts(of)[part - 1]
    print(f"part {part} of {of}: {len(names)} of {len(modules())} test files", flush=True)
    try:
        suite = unittest.defaultTestLoader.loadTestsFromNames([f"tests.{n}" for n in names])
        result = unittest.TextTestRunner(resultclass=_Timed).run(suite)
    except SystemExit:          # a file that calls sys.exit() while it is read would end the part as if it had passed
        traceback.print_exc()
        return 1
    for name, seconds in sorted(_Timed.took.items(), key=lambda x: -x[1])[:15]:
        print(f"{seconds:7.1f} s  {name}")
    return 0 if result.wasSuccessful() and result.testsRun else 1


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    sys.exit(main(int(sys.argv[1]), int(sys.argv[2])))
