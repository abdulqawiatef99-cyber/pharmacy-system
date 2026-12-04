"""Review f10 (f-estock item 10): several E-Stock-like databases, none named `stock`. The move screen showed
«اتأكد إن إي ستوك شغال»; now it names the databases and lets the owner choose (or takes the only one with
sales). All exports are synthetic."""
import csv
import io
import os
import subprocess
import sys
import tempfile
import time
from dataclasses import replace
from pathlib import Path
from unittest import mock, skipUnless

from starlette.testclient import TestClient

from app import config
from app.api.app import create_app
from app.dataimport import estock_db, estock_move
from tests.helpers import DBTestCase, OWNER_PW
from tests.test_estock_db_import import base_tables, write_export
from tests import test_estock_move as move_tests

URL = "/api/estock/move"
POST = {"X-Requested-With": "pharm", "Idempotency-Key": "synthetic-f10"}


def two_databases(folder: Path, sales=(True, True)) -> Path:
    """One synthetic export listed as two databases (PharmaA, PharmaB) on the same instance."""
    write_export(folder, base_tables())
    man = folder / "tables" / "manifest.csv"
    with open(man, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    out = []
    for name, sold in zip(("PharmaA", "PharmaB"), sales):
        for r in rows:
            r = dict(r, database=name)
            if r["table"] == "Sales_header" and not sold:
                r["rows"] = "0"
            out.append(r)
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=list(rows[0]), quoting=csv.QUOTE_ALL, lineterminator="\r\n")
    w.writeheader()
    w.writerows(out)
    man.write_bytes(b"\xef\xbb\xbf" + buf.getvalue().encode("utf-8"))
    (folder / "summary.txt").write_text("RESULT: PASS - synthetic\n", encoding="utf-8")
    return folder


class TestExportChoice(DBTestCase):
    def test_two_databases_with_sales_ask_which_one(self):
        folder = two_databases(Path(tempfile.mkdtemp(dir=self.tmp)))
        with self.assertRaises(estock_db.DatabaseChoice) as asked:
            estock_db.Export(folder)
        self.assertNotIsInstance(asked.exception, estock_db.ExportError)
        self.assertEqual([d["name"] for d in asked.exception.details["databases"]], ["PC/PharmaA", "PC/PharmaB"])
        self.assertIn("PC/PharmaA", asked.exception.message)
        self.assertIn("PC/PharmaB", asked.exception.message)
        self.assertEqual(estock_db.Export(folder, "PC/PharmaB").database, "PharmaB")

    def test_the_only_database_with_sales_is_taken(self):
        folder = two_databases(Path(tempfile.mkdtemp(dir=self.tmp)), sales=(False, True))
        self.assertEqual(estock_db.Export(folder).database, "PharmaB")


class TestMoveChoice(DBTestCase):
    def setUp(self):
        super().setUp()
        s = replace(config.load(), data_dir=self.tmp, db_path=Path(self.db.path),
                    upload_dir=self.tmp / "uploads", backup_dir=self.tmp / "backups")
        self.c = TestClient(create_app(self.db, s))
        self.assertEqual(self.c.post("/api/auth/login", json={"username": "owner", "password": OWNER_PW}).status_code, 200)
        supported = mock.patch.object(estock_move, "supported", return_value=True)
        supported.start()
        self.addCleanup(supported.stop)

    def wait_for(self, phase):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            state = self.c.get(URL).json()
            if state["phase"] == phase:
                return state
            if state["phase"] in {"done", "failed"}:
                self.fail(state)
            time.sleep(.02)
        self.fail(f"Timed out waiting for {phase}")


AMBIGUOUS = ("ESTOCK: AMBIGUOUS\nESTOCK: CANDIDATE 120 35 PC\\SQLEXPRESS/PharmaA\n"
             "ESTOCK: CANDIDATE 80 -1 PC\\SQLEXPRESS/Pharma B\n")


def reader_process(stdout, code, write=None):
    """A stand-in for the PowerShell reader: its output lines, its exit code, and the export it writes."""
    def popen(command, **_):
        if write:
            write(Path(command[command.index("-OutputDirectory") + 1]))
        process = mock.MagicMock()
        process.__enter__.return_value = process
        process.stdout = io.StringIO(stdout)
        process.wait.return_value = code
        return process
    return popen


def synthetic_export(folder):
    move_tests.TestMove.export(folder, lambda *_: None)


def windows(test):
    """Run read_export's Windows-only bits on any OS."""
    test.enterContext(mock.patch.dict(os.environ, {"SystemRoot": str(test.tmp)}))
    test.enterContext(mock.patch.object(estock_move.subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True))


class TestReaderChoice(DBTestCase):
    """Codex P1 on #571: the guided reader itself stops on several databases, so the choice has to come
    back from it and go to it."""

    def setUp(self):
        super().setUp()
        windows(self)

    def test_reader_lists_the_databases_it_found(self):
        with mock.patch.object(estock_move.subprocess, "Popen", side_effect=reader_process(AMBIGUOUS, 2)):
            with self.assertRaises(estock_db.DatabaseChoice) as asked:
                estock_move.read_export(self.tmp / "exp", mock.Mock())
        self.assertEqual(asked.exception.details["databases"],
                         [{"name": "PC\\SQLEXPRESS/PharmaA", "products": 120, "sales": 35},
                          {"name": "PC\\SQLEXPRESS/Pharma B", "products": 80, "sales": -1}])
        self.assertIn("PC\\SQLEXPRESS/Pharma B (أصناف 80، فواتير بيع ؟)", asked.exception.message)

    def test_the_choice_reaches_the_reader(self):
        with mock.patch.object(estock_move.subprocess, "Popen",
                               side_effect=reader_process("ESTOCK: FOUND\n", 0, synthetic_export)) as popen:
            estock_move.read_export(self.tmp / "exp", mock.Mock(), "PC\\SQLEXPRESS/PharmaB")
        command = popen.call_args[0][0]
        self.assertEqual(command[command.index("-Database") + 1], "PC\\SQLEXPRESS/PharmaB")


class TestMoveReaderChoice(TestMoveChoice):
    def setUp(self):
        super().setUp()
        windows(self)

    def test_screen_names_the_databases_and_the_owner_chooses(self):
        commands = []

        def popen(command, **options):
            commands.append(command)
            if "-Database" not in command:
                return reader_process(AMBIGUOUS, 2)(command, **options)
            return reader_process("ESTOCK: FOUND\n", 0, synthetic_export)(command, **options)

        with mock.patch.object(estock_move.subprocess, "Popen", side_effect=popen):
            self.assertEqual(self.c.post(URL, headers=POST).status_code, 202)
            state = self.wait_for("failed")
            self.assertNotIn("اتأكد إن إي ستوك شغال", state["message"])
            self.assertNotIn("الدعم", state["message"])
            self.assertEqual([d["name"] for d in state["databases"]],
                             ["PC\\SQLEXPRESS/PharmaA", "PC\\SQLEXPRESS/Pharma B"])
            ok = self.c.post(URL, headers=POST, json={"database": "PC\\SQLEXPRESS/Pharma B"})
            self.assertEqual(ok.status_code, 202, ok.text)
            done = self.wait_for("done")
        self.assertEqual(commands[-1][commands[-1].index("-Database") + 1], "PC\\SQLEXPRESS/Pharma B")
        self.assertEqual(done["database"], "PC\\SQLEXPRESS/Pharma B")
        # «اعمل تجربة جديدة» keeps the choice: the reader gets it again without asking
        with mock.patch.object(estock_move.subprocess, "Popen", side_effect=popen):
            self.assertEqual(self.c.post(URL, headers=POST, json={"replace_id": done["id"]}).status_code, 202)
            self.wait_for("done")
        self.assertEqual(commands[-1][commands[-1].index("-Database") + 1], "PC\\SQLEXPRESS/Pharma B")


@skipUnless(move_tests.POWERSHELL, "PowerShell executable unavailable")
class TestShippedReaderChoice(DBTestCase):
    """The shipped .ps1 with synthetic SQL metadata (tests/test_estock_move.py): a restored copy and the live
    database on one instance."""

    def test_reader_prints_the_candidates(self):
        result = move_tests.TestMove.synthetic_sql_reader(self, "Live")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("ESTOCK: AMBIGUOUS", result.stdout)
        self.assertRegex(result.stdout, r"ESTOCK: CANDIDATE -?\d+ -?\d+ SYNTHETIC/Live")
        self.assertRegex(result.stdout, r"ESTOCK: CANDIDATE -?\d+ -?\d+ SYNTHETIC/Restored")

    def test_reader_takes_the_chosen_database(self):
        result = move_tests.TestMove.synthetic_sql_reader(self, "Live", "-Database", "SYNTHETIC/Live")
        self.assertIn("ESTOCK: FOUND", result.stdout, result.stdout + result.stderr)
        self.assertIn("SYNTHETIC PERMITTED QUERY", result.stdout)


class TestReaderUnknownSales(DBTestCase):
    """Codex P2 on #571: a database whose sales the reader could not count (-1) is not ruled out, so the
    reader does not pick the other one by itself; the owner chooses."""

    def test_unknown_sales_count_blocks_the_automatic_pick(self):
        text = (Path(__file__).resolve().parents[1] / "scripts" / "windows" / "estock-db-read.ps1").read_text(
            encoding="utf-8-sig")
        self.assertIn("$unknown = @($keys | Where-Object { $sales[$_] -lt 0 })", text)
        self.assertIn("if ($sold.Count -eq 1 -and $unknown.Count -eq 0) { $keys = $sold }", text)
        self.assertNotIn("if ($sold.Count -eq 1) { $keys = $sold }", text)

def two_databases_sales_unread(folder: Path, mode="missing") -> Path:
    """Live PharmaB whose Sales_header the reader could not read (mode "missing": no manifest row, the
    night-0312 review #5 scenario; mode "uncounted": a row the reader could not count), old copy PharmaA
    fully read with sales. Export() must never pick PharmaA silently: the owner chooses."""
    write_export(folder, base_tables())
    man = folder / "tables" / "manifest.csv"
    with open(man, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    out = []
    for name in ("PharmaA", "PharmaB"):
        for r in rows:
            r = dict(r, database=name)
            if name == "PharmaB" and r["table"] == "Sales_header":
                if mode == "missing":
                    continue                     # the live one's sales table failed to read: no manifest row
                r["rows"] = "-1"                 # read, but the reader could not count it
            out.append(r)
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=list(rows[0]), quoting=csv.QUOTE_ALL, lineterminator="\r\n")
    w.writeheader()
    w.writerows(out)
    man.write_bytes(b"\xef\xbb\xbf" + buf.getvalue().encode("utf-8"))
    (folder / "summary.txt").write_text("RESULT: PASS - synthetic\n", encoding="utf-8")
    return folder


class TestExportChoiceUnreadSales(DBTestCase):
    """night-0312 independent review, item 5 (#571 not closed by #577): a database whose Sales_header the
    reader could not read may be the live one, so the automatic «only one with sales» pick must not rule
    it out. Same rule the reader itself follows ($unknown in estock-db-read.ps1)."""

    def test_failed_sales_read_never_picks_the_other_database(self):
        folder = two_databases_sales_unread(Path(tempfile.mkdtemp(dir=self.tmp)))
        with self.assertRaises(estock_db.DatabaseChoice) as asked:
            estock_db.Export(folder)
        self.assertEqual([d["name"] for d in asked.exception.details["databases"]],
                         ["PC/PharmaA", "PC/PharmaB"])
        unread = asked.exception.details["databases"][1]
        self.assertEqual(unread["sales"], -1)    # the owner sees «فواتير بيع ؟», not a misleading 0
        self.assertIn("PC/PharmaB", asked.exception.message)
        # the owner can still open the live one explicitly
        self.assertEqual(estock_db.Export(folder, "PC/PharmaB").database, "PharmaB")

    def test_uncounted_sales_rows_blocks_the_automatic_pick(self):
        folder = two_databases_sales_unread(Path(tempfile.mkdtemp(dir=self.tmp)), mode="uncounted")
        with self.assertRaises(estock_db.DatabaseChoice):
            estock_db.Export(folder)

def two_runs_recount_failed(root: Path) -> Path:
    """Reviewer note 2 on the night-0312 fix: run01 (a full read) read both databases, PharmaB with sales;
    run02 (a retry of run01) re-read PharmaB's Sales_header but could not count it (a manifest row with no
    count). Latest-read-wins must see the failed recount, so PharmaB is never ruled out: the owner chooses."""
    run1 = root / "20261203_01"
    write_export(run1, base_tables())
    man1 = run1 / "tables" / "manifest.csv"
    with open(man1, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    out1 = []
    for name, sold in (("PharmaA", 5), ("PharmaB", 35)):
        for r in rows:
            r = dict(r, database=name)
            if r["table"] == "Sales_header":
                r["rows"] = str(sold)
            out1.append(r)
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=list(rows[0]), quoting=csv.QUOTE_ALL, lineterminator="\r\n")
    w.writeheader()
    w.writerows(out1)
    man1.write_bytes(b"\xef\xbb\xbf" + buf.getvalue().encode("utf-8"))
    (run1 / "summary.txt").write_text("RESULT: PASS - synthetic\n", encoding="utf-8")
    run2 = root / "20261203_02"
    (run2 / "tables").mkdir(parents=True)
    retry = []
    for r in rows:
        if r["table"] == "Sales_header":
            retry.append(dict(r, database="PharmaB", rows=""))    # the recount failed: a row without a count
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=list(rows[0]), quoting=csv.QUOTE_ALL, lineterminator="\r\n")
    w.writeheader()
    w.writerows(retry)
    (run2 / "tables" / "manifest.csv").write_bytes(b"\xef\xbb\xbf" + buf.getvalue().encode("utf-8"))
    (run2 / "summary.txt").write_text("retry of run 20261203_01:\nRESULT: PASS - synthetic\n",
                                      encoding="utf-8")
    return root


class TestExportChoiceLatestReadWins(DBTestCase):
    """Reviewer notes on the night-0312 fix: unknown counts display as «؟» (-1), and the pick guard follows
    the same latest-read-wins rule as the row counting."""

    def test_uncounted_sales_rows_shows_unknown_in_the_choice_list(self):
        folder = two_databases_sales_unread(Path(tempfile.mkdtemp(dir=self.tmp)), mode="uncounted")
        with self.assertRaises(estock_db.DatabaseChoice) as asked:
            estock_db.Export(folder)
        dbs = {d["name"]: d for d in asked.exception.details["databases"]}
        self.assertEqual(dbs["PC/PharmaB"]["sales"], -1)          # «فواتير بيع ؟», not a misleading 0
        self.assertEqual(dbs["PC/PharmaA"]["sales"], 2)

    def test_a_failed_recount_after_a_good_read_never_rules_the_database_out(self):
        folder = two_runs_recount_failed(Path(tempfile.mkdtemp(dir=self.tmp)))
        with self.assertRaises(estock_db.DatabaseChoice) as asked:
            estock_db.Export(folder)
        dbs = {d["name"]: d for d in asked.exception.details["databases"]}
        self.assertEqual(dbs["PC/PharmaB"]["sales"], -1)

