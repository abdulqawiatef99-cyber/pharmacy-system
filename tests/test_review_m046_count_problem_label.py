"""Review full-2026-12-04, M-046 (P2): the variance screen labelled every problem code it did not know as
«رصيد سالب» and hid the server's own problem_message. The label is now one small function; this test runs it
in Node, as the screen does. Fails on develop 3670561."""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "app" / "web" / "app.js").read_text(encoding="utf-8")


def function_source():
    m = re.search(r"function countProblemLabel\(problem, message\) \{.*?\n\}", JS, re.S)
    assert m, "countProblemLabel is not in app.js"
    return m.group(0)


@unittest.skipUnless(shutil.which("node"), "Node not available")
class TestCountProblemLabel(unittest.TestCase):
    def labels(self, cases):
        script = function_source() + "\nconst cases = " + json.dumps(cases) + ";\n" + \
                 "console.log(JSON.stringify(cases.map(([p, m]) => countProblemLabel(p, m))));"
        r = subprocess.run([shutil.which("node"), "-e", script], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr[-1000:])
        return json.loads(r.stdout)

    def test_known_codes_keep_their_own_words(self):
        self.assertEqual(self.labels([["mixed_levels", None], ["adjusted_since_count", None],
                                      ["moved_between_counts", None]]),
                         ["جرد بالتشغيلة وبدونها معًا", "اتعدّل بعد العدّ: أعد عدّه", "اتباع بين عدّتين: أعد عدّه"])

    def test_a_negative_balance_keeps_its_own_words_even_over_a_stale_message(self):
        # the server sends no message for this code, so it must not fall back to the generic line (M-046)
        self.assertEqual(self.labels([["negative_after_sales", None], ["negative_after_sales", "رسالة قديمة"]]),
                         ["رصيد سالب", "رصيد سالب"])

    def test_an_unknown_code_shows_the_server_message_not_a_negative_balance(self):
        got = self.labels([["surplus_requires_batch", "الزيادة محتاجة تشغيلة"], ["surplus_requires_batch", None]])
        self.assertEqual(got, ["الزيادة محتاجة تشغيلة", "مشكلة في السطر"])
        for label in got:
            self.assertNotIn("رصيد سالب", label)
