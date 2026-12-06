"""Review full-2026-12-04, M-064 (P2), the update path: a failed candidate check pasted the candidate's own
English after an Arabic prefix - the raw traceback tail, or «items: 120 -> 118 rows» - so the owner read English
on the update screen. The screen now gets one Arabic sentence that says nothing changed and names
update-log.jsonl, and the candidate's English goes to that file, which the next start copies into the audit log.
Fails on develop 3670561."""
import json
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from app.core import smart_update as su
from tests.helpers import DBTestCase

TRACEBACK = "Traceback (most recent call last):\n  File \"manage.py\", line 1, in <module>\nKeyError: 'x'\n"
REPORT = 'CANDIDATE-CHECK {"ok": false, "problems": ["items: 120 -> 118 rows"]}\n'


def _failed(stdout="", stderr="", code=1):
    """A candidate run that failed, without starting a process."""
    return lambda *a, **k: SimpleNamespace(returncode=code, stdout=stdout, stderr=stderr)


class TestUpdateMessages(unittest.TestCase):
    def copy_failed(self, problems):
        """What the owner reads when the candidate's check on the copy fails with these problems."""
        report = 'CANDIDATE-CHECK {"ok": false, "problems": %s}\n' % json.dumps(problems, ensure_ascii=False)
        with self.assertRaises(su.UpdateError) as caught:
            su.check_copy(Path("/nonexistent"), Path("/nonexistent/db.sqlite"), None, _failed(report))
        return str(caught.exception)

    def test_a_row_count_problem_is_arabic(self):
        out = su.candidate_problems_ar(["items: 120 -> 118 rows", "foreign key violations"])
        self.assertEqual(out[0], "جدول items: عدد السجلات اتغيّر من 120 لـ 118")
        self.assertIn("روابط مكسورة", out[1])
        for line in out:                       # no English sentence left in what the owner reads
            self.assertIsNone(re.search(r"[A-Za-z]{6,}\s+[A-Za-z]{3,}", line), line)
        self.assertIn("عدد السجلات اتغيّر من 120 لـ 118", self.copy_failed(["items: 120 -> 118 rows"]))
        self.assertNotIn("120 -> 118 rows", self.copy_failed(["items: 120 -> 118 rows"]))

    def test_a_failed_health_check_is_arabic(self):
        # the candidate writes problems.append(f"health {r.status_code}")
        text = self.copy_failed(["health 500"])
        self.assertIn("فحص الصحة فشل", text)
        self.assertNotIn("health 500", text)

    def test_a_table_that_disappeared_is_arabic(self):
        # after.get(t) is None when the table is gone: «items: 120 -> None rows»
        text = self.copy_failed(["items: 120 -> None rows"])
        self.assertIn("الجدول اختفى بعد التحديث", text)
        self.assertNotIn("None rows", text)

    def test_the_english_tail_goes_to_update_log_not_the_screen(self):
        with tempfile.TemporaryDirectory() as d:
            home = su.home_of(Path(d) / "data")            # the code home: data/code-releases
            with self.assertRaises(su.UpdateError) as caught:
                su._run_candidate(Path(d), ["update", "--self-check"], {}, 60, _failed(TRACEBACK), home=home)
            text = str(caught.exception)
            self.assertNotIn("KeyError", text)             # the owner reads one Arabic sentence
            self.assertIn("لسه مفيش شيء اتغير", text)
            self.assertIn("update-log.jsonl", text)
            lines = (home / "update-log.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 1)
        event = json.loads(lines[0])
        self.assertEqual(event["step"], "candidate_check_failed")
        self.assertIn("KeyError: 'x'", event["detail"])

    def test_a_full_disk_does_not_replace_the_reason(self):
        # manage.py turns an OSError into «التحديث فشل: {exc}», so the log must never raise it
        with tempfile.TemporaryDirectory() as d, \
             mock.patch.object(su.releases, "log_event", side_effect=OSError(28, "No space left on device")), \
             self.assertLogs("pharm.update", level="ERROR"):
            with self.assertRaises(su.UpdateError) as caught:
                su._run_candidate(Path(d), ["update", "--self-check"], {}, 60, _failed(TRACEBACK),
                                  home=su.home_of(Path(d) / "data"))
        text = str(caught.exception)
        self.assertIn("لسه مفيش شيء اتغير", text)
        self.assertNotIn("space", text.lower())


class TestTheAuditLogGetsIt(DBTestCase):
    def test_a_failed_candidate_check_reaches_the_audit_log(self):
        data = self.tmp / "data"
        with self.assertRaises(su.UpdateError):
            su._run_candidate(self.tmp, ["update", "--self-check"], {}, 60, _failed(TRACEBACK),
                              home=su.home_of(data))
        self.assertEqual(su.import_log(self.db, data), 1)
        row = self.db.one("SELECT action, after_json FROM audit_log WHERE action LIKE 'system.update.%'"
                          " ORDER BY seq DESC LIMIT 1")
        self.assertEqual(row["action"], "system.update.candidate_check_failed")
        self.assertIn("KeyError: 'x'", row["after_json"])


if __name__ == "__main__":
    unittest.main()
