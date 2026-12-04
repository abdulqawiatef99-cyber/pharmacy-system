"""Review full-2026-12-04, M-065 (P2, carried f-estock 5): read_export parsed only the four known markers and
ignored the PowerShell reader's own reason, so a SQL login failure, a stopped service or a permission error
reached the screen as «قراية إي ستوك ما كملتش» with a reader code, and the reason stayed in summary.txt. Now the
cause is a key, the reader's own words are kept apart from the Arabic sentence, they are read back from
summary.txt (the file the reader writes them to), and the screen shows them as a second line. Fails on develop
3670561."""
import io
import re
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from starlette.testclient import TestClient

from app import config
from app.api.app import create_app
from app.dataimport import estock_db, estock_move
from tests.helpers import DBTestCase, OWNER_PW

URL = "/api/estock/move"
POST = {"X-Requested-With": "pharm", "Idempotency-Key": "synthetic-retry"}
SUMMARY_HEAD = "E-Stock database read (read only) 20261204-1200\n"


def fake_reader(lines=(), code=3, summary=None):
    """A reader process: prints these lines, writes summary.txt the way the script does, and exits with code.
    In -Guided mode the script's Say lines never reach the console, so summary.txt is the real source."""
    def popen(command, **kwargs):
        folder = Path(command[command.index("-OutputDirectory") + 1])
        folder.mkdir(parents=True, exist_ok=True)
        if summary is not None:
            (folder / "summary.txt").write_text(summary, encoding="utf-8")
        process = mock.MagicMock()
        process.__enter__.return_value = process
        process.stdout = io.StringIO("".join(line + "\n" for line in lines))
        process.wait.return_value = code
        return process
    return popen


class TestTheReason(unittest.TestCase):
    def test_the_readers_reason_is_read(self):
        self.assertEqual(estock_move.fail_reason("RESULT: FAIL - Login failed for user 'estock_ro'"),
                         "Login failed for user 'estock_ro'")
        self.assertEqual(estock_move.fail_reason("  RESULT: FAIL – permission denied on the database file  "),
                         "permission denied on the database file")
        self.assertIsNone(estock_move.fail_reason("RESULT: FAIL"))
        self.assertIsNone(estock_move.fail_reason("ESTOCK: TABLE sales"))

    def test_the_english_tail_is_stripped_in_both_forms(self):
        self.assertEqual(estock_move.reader_detail("A network-related error (nothing in E-Stock was changed)"),
                         "A network-related error")
        # scripts/windows/estock-db-read.ps1:56 prints the tail without parentheses
        self.assertEqual(estock_move.reader_detail("no earlier run found to retry. Nothing was read or changed."),
                         "no earlier run found to retry.")

    def test_a_long_reason_is_cut_at_a_word_with_an_ellipsis(self):
        detail = estock_move.reader_detail("word " * 200)
        self.assertLessEqual(len(detail), estock_move.READER_DETAIL_MAX)
        self.assertTrue(detail.endswith("…"))
        self.assertFalse(detail[:-1].endswith(" "))

    def test_the_causes_the_owner_can_act_on(self):
        cases = {
            "Login failed for user 'x'.": "login_failed",
            "A network-related or instance-specific error occurred": "service_stopped",
            "The service has stopped": "service_stopped",
            "Access is denied.": "permission_denied",
            "permission denied on the database file": "permission_denied",
            "something else entirely": "unknown",
        }
        for reason, cause in cases.items():
            self.assertEqual(estock_move.failure_cause(reason), cause, reason)

    def test_the_failure_is_data_and_the_sentence_is_written_where_the_arabic_is(self):
        failure = estock_move.read_failure(3, "Login failed for user 'secret'.")
        self.assertEqual(failure, {"cause": "login_failed", "detail": "Login failed for user 'secret'.", "code": 3})
        sentence = estock_move.failure_sentence(failure)
        self.assertIn("كود القارئ 3", sentence)
        self.assertIn("مش قادر يدخل", sentence)
        self.assertIsNone(re.search(r"[A-Za-z]{3,}", sentence), sentence)      # no English inside it
        self.assertNotIn("secret", sentence)

    def test_a_known_marker_wins_over_the_readers_own_line(self):
        failure = estock_move.read_failure(2, "could not open any database on a local SQL Server.", "not_found")
        self.assertEqual(failure["cause"], "not_found")
        self.assertEqual(failure["detail"], "")          # the log keeps it, the screen does not
        sentence = estock_move.failure_sentence(failure)
        self.assertIn("مقدرناش نلاقي قاعدة إي ستوك", sentence)
        self.assertNotIn("could not open", sentence)


class ReaderCase(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def run_reader(self, **kwargs):
        folder = Path(self.tmp.name) / "read"
        folder.mkdir(parents=True, exist_ok=True)
        with mock.patch.dict("os.environ", {"SystemRoot": str(folder.parent)}), \
             mock.patch.object(estock_move.subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True), \
             mock.patch.object(estock_move.subprocess, "Popen", side_effect=fake_reader(**kwargs)), \
             self.assertLogs("pharm.estock_move", level="WARNING") as logs:
            with self.assertRaises(estock_move.ValidationFailed) as caught:
                estock_move.read_export(folder, lambda *_: None)
        return caught.exception, logs


class TestReadExport(ReaderCase):
    def test_the_reason_comes_from_summary_txt_not_the_console(self):
        # -Guided: the script's Say lines never reach the console, so this is the real flow
        exc, logs = self.run_reader(
            lines=[],
            summary=SUMMARY_HEAD + "RESULT: FAIL - Login failed for user 'secret'."
                                   " (nothing in E-Stock was changed)\n")
        self.assertIn("كود القارئ 3", exc.message)
        self.assertIn("مش قادر يدخل", exc.message)
        self.assertNotIn("secret", exc.message)
        self.assertEqual(exc.details["cause"], "login_failed")
        self.assertEqual(exc.details["reader_detail"], "Login failed for user 'secret'.")
        self.assertIn("Login failed for user 'secret'.", logs.output[0])     # the log keeps the reason

    def test_a_wrapped_reason_becomes_one_line(self):
        exc, _ = self.run_reader(
            lines=[],
            summary=SUMMARY_HEAD + "RESULT: FAIL - A network-related error occurred\n"
                                   "while connecting to instance SQLEXPRESS.\n"
                                   "(nothing in E-Stock was changed)\n")
        self.assertEqual(exc.details["reader_detail"],
                         "A network-related error occurred while connecting to instance SQLEXPRESS.")
        self.assertEqual(exc.details["cause"], "service_stopped")

    def test_a_known_marker_still_logs_the_readers_reason(self):
        exc, logs = self.run_reader(
            lines=["ESTOCK: NOT FOUND"], code=2,
            summary=SUMMARY_HEAD + "RESULT: FAIL - could not open any database on a local SQL Server."
                                   " Nothing was read or changed.\n")
        self.assertIn("مقدرناش نلاقي قاعدة إي ستوك", exc.message)
        self.assertIn("كود القارئ 2", exc.message)
        self.assertNotIn("could not open", exc.message)
        self.assertEqual(exc.details["reader_detail"], "")
        self.assertIn("could not open any database", logs.output[0])

    def test_ambiguous_without_candidates_still_reads_as_it_did(self):
        exc, _ = self.run_reader(
            lines=["ESTOCK: AMBIGUOUS"], code=2,
            summary=SUMMARY_HEAD + "RESULT: FAIL - expected one local E-Stock database.\n")
        self.assertIn("اتلاقى أكتر من قاعدة بيانات", exc.message)
        self.assertNotIn("expected one local", exc.message)

    def test_an_unknown_reason_keeps_the_old_message(self):
        exc, _ = self.run_reader(lines=[], summary=SUMMARY_HEAD + "RESULT: FAIL - something else entirely\n")
        self.assertIn("قراية إي ستوك ما كملتش", exc.message)
        self.assertEqual(exc.details["reader_detail"], "something else entirely")


class TestTheScreenGetsIt(DBTestCase):
    """The second line needs the reader's words when the screen reads the state, and the state file must not
    hold them: a SQL driver can put the connection string in its message."""

    def setUp(self):
        super().setUp()
        self.s = replace(config.load(), data_dir=self.tmp, db_path=Path(self.db.path),
                         upload_dir=self.tmp / "uploads", backup_dir=self.tmp / "backups")
        self.c = TestClient(create_app(self.db, self.s))
        self.c.cookies.clear()
        self.assertEqual(self.c.post("/api/auth/login",
                                     json={"username": "owner", "password": OWNER_PW}).status_code, 200)
        for patcher in (mock.patch.object(estock_move, "supported", return_value=True),
                        mock.patch.dict("os.environ", {"SystemRoot": str(self.tmp)}),
                        mock.patch.object(estock_move.subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True),
                        mock.patch.object(estock_move.subprocess, "Popen", side_effect=fake_reader(
                            summary=SUMMARY_HEAD + "RESULT: FAIL - Login failed for user 'secret'."
                                                   " (nothing in E-Stock was changed)\n"))):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_the_words_reach_the_screen_but_not_the_state_file(self):
        self.assertEqual(self.c.post(URL, headers=POST).status_code, 202)
        deadline, state = time.monotonic() + 10, {}
        while time.monotonic() < deadline:
            state = self.c.get(URL).json()
            if state["phase"] in {"failed", "done"}:
                break
            time.sleep(.02)
        self.assertEqual(state["phase"], "failed", state)
        self.assertIn("كود القارئ 3", state["message"])
        self.assertNotIn("secret", state["message"])
        self.assertEqual(state["reader_detail"], "Login failed for user 'secret'.")
        state_file = next(self.tmp.rglob("state.json"))
        self.assertNotIn("secret", state_file.read_text(encoding="utf-8"))
        self.assertIn("login_failed", state_file.read_text(encoding="utf-8"))


class TestSecretsNeverTravel(ReaderCase):
    """The reader's words are arbitrary driver output: a SQL client can print the connection string, password
    included. The screen sits at the counter and the log line goes to support, so only the value disappears
    (review of M-065 v3, finding 1)."""

    DRIVER = "The connection string was 'Server=SQLEXPRESS;User Id=svc;Password=hunter2'."

    def test_the_value_is_masked_and_the_rest_of_the_sentence_stays(self):
        masked = estock_db.mask_secrets(self.DRIVER)
        self.assertNotIn("hunter2", masked)
        self.assertIn("Password=***", masked)
        self.assertIn("Server=SQLEXPRESS", masked)              # support still reads the sentence
        self.assertEqual(estock_db.mask_secrets("pwd = s3cret;"), "pwd=***;")
        self.assertEqual(estock_db.mask_secrets("nothing to hide here"), "nothing to hide here")
        self.assertEqual(estock_db.mask_secrets(None), "")

    def test_the_shapes_the_driver_actually_emits(self):
        """.NET quotes a value holding ; or ", and emits a value with a space unquoted: the three shapes the
        driver produces must lose the value, not the first word of it (review of M-065 v4)."""
        for raw, expected in {
            'Server=SQLEXPRESS;Password="hunter2";User Id=svc': "Server=SQLEXPRESS;Password=***;User Id=svc",
            "Server=SQLEXPRESS;Password='hun;ter2';User Id=svc": "Server=SQLEXPRESS;Password=***;User Id=svc",
            "Server=SQLEXPRESS;Password=hun ter2;User Id=svc": "Server=SQLEXPRESS;Password=***;User Id=svc",
        }.items():
            masked = estock_db.mask_secrets(raw)
            self.assertEqual(masked, expected, raw)
            self.assertNotIn("hunter2", masked)
            self.assertNotIn("ter2", masked)
            self.assertIn("User Id=svc", masked)                  # the rest of the sentence survives

    def test_the_screen_line_is_masked_before_it_is_cut(self):
        detail = estock_move.reader_detail(self.DRIVER + " (nothing in E-Stock was changed)")
        self.assertNotIn("hunter2", detail)
        self.assertEqual(detail, "The connection string was 'Server=SQLEXPRESS;User Id=svc;Password=***'.")

    def test_summary_txt_is_masked_when_it_is_read_and_kept_raw_on_disk(self):
        folder = Path(self.tmp.name) / "read"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "summary.txt").write_text(
            SUMMARY_HEAD + "RESULT: FAIL - " + self.DRIVER + " (nothing in E-Stock was changed)\n", encoding="utf-8")
        summary = estock_db.read_summary(folder)
        self.assertNotIn("hunter2", summary["reason"])
        self.assertIn("Password=***", summary["reason"])
        self.assertIn("hunter2", (folder / "summary.txt").read_text(encoding="utf-8"))   # the reader's own file

    def test_the_console_path_shows_and_logs_no_password(self):
        exc, logs = self.run_reader(lines=["RESULT: FAIL - " + self.DRIVER])
        self.assertNotIn("hunter2", exc.details["reader_detail"])
        self.assertNotIn("hunter2", logs.output[0])
        self.assertIn("Password=***", exc.details["reader_detail"])
        self.assertIn("Password=***", logs.output[0])

    def test_the_summary_txt_path_shows_and_logs_no_password(self):
        exc, logs = self.run_reader(lines=[], summary=SUMMARY_HEAD + "RESULT: FAIL - " + self.DRIVER
                                                         + " (nothing in E-Stock was changed)\n")
        self.assertNotIn("hunter2", exc.details["reader_detail"])
        self.assertNotIn("hunter2", logs.output[0])
        self.assertIn("Password=***", exc.details["reader_detail"])
        self.assertIn("Password=***", logs.output[0])
        self.assertIn("كود القارئ 3", exc.message)


if __name__ == "__main__":
    unittest.main()
