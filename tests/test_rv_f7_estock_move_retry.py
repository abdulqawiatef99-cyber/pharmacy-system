"""Review f7/f8/f9 on the E-Stock rehearsal (projects-hub reviews/f-estock.md items 7, 8, 9).

f7: «جرّب تاني» after a memory/disk failure in the rehearsal reuses the checked export instead of reading
    E-Stock again; a failure before the read completed still reads from scratch.
f8: start() must not refuse the rehearsal because an earlier real move used some export (it does not know the
    export yet); the run still refuses a different export.
f9: a manifest.csv with missing or extra columns gives a clear Arabic message, not KeyError/AttributeError.
All exports are synthetic."""
import json
import time
from dataclasses import replace
from pathlib import Path
from unittest import mock

from starlette.testclient import TestClient

from app import config
from app.api.app import create_app
from app.dataimport import estock_db, estock_move
from tests import test_estock_move
from tests.helpers import DBTestCase, OWNER_PW
from tests.test_estock_db_import import base_tables, write_export

URL, POST = test_estock_move.URL, test_estock_move.POST


class Move(DBTestCase):
    """The rehearsal screen through the API (same setup as tests/test_estock_move.py)."""
    export = staticmethod(test_estock_move.TestMove.export)

    def setUp(self):
        super().setUp()
        s = replace(config.load(), data_dir=self.tmp, db_path=Path(self.db.path),
                    upload_dir=self.tmp / "uploads", backup_dir=self.tmp / "backups")
        self.c = TestClient(create_app(self.db, s))
        response = self.c.post("/api/auth/login", json={"username": "owner", "password": OWNER_PW})
        self.assertEqual(response.status_code, 200, response.text)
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
        self.fail(f"Timed out waiting for {phase}: {state}")


def bad_manifest(folder, header, row):
    """A synthetic export whose manifest.csv has the given header and one data row."""
    write_export(folder, base_tables())
    (folder / "tables" / "manifest.csv").write_text(header + "\r\n" + row + "\r\n", encoding="utf-8-sig", newline="")
    (folder / "summary.txt").write_text("RESULT: PASS - synthetic\n", encoding="utf-8")


class RetryAfterFailure(Move):
    def test_memory_failure_in_rehearsal_retries_from_the_saved_read(self):
        real_run = estock_db.run
        with mock.patch.object(estock_move, "read_export", side_effect=self.export) as reader, \
             mock.patch.object(estock_db, "run", side_effect=MemoryError("synthetic")), \
             self.assertLogs("pharm.estock_move", level="ERROR"):
            self.assertEqual(self.c.post(URL, headers=POST).status_code, 202)
            failed = self.wait_for("failed")
            self.assertEqual(reader.call_count, 1)
        self.assertIn("MemoryError", failed["message"])
        with mock.patch.object(estock_move, "read_export") as reader, \
             mock.patch.object(estock_db, "run", side_effect=real_run):
            self.assertEqual(self.c.post(URL, headers=POST).status_code, 202)
            done = self.wait_for("done")
            reader.assert_not_called()
        self.assertEqual(done["id"], failed["id"])
        self.assertIn("تقرير نقل إي ستوك", done["report"])

    def test_failure_before_the_read_completed_reads_again(self):
        with mock.patch.object(estock_move, "read_export", side_effect=MemoryError("synthetic")), \
             self.assertLogs("pharm.estock_move", level="ERROR"):
            self.c.post(URL, headers=POST)
            failed = self.wait_for("failed")
        with mock.patch.object(estock_move, "read_export", side_effect=self.export) as reader:
            self.c.post(URL, headers=POST)
            done = self.wait_for("done")
            reader.assert_called_once()
        self.assertNotEqual(done["id"], failed["id"])

    def test_refused_rehearsal_reads_again(self):
        # A domain refusal (e.g. the database has sales) keeps no export to reuse.
        def refuse(*_a, **_k):
            raise estock_move.Conflict("synthetic refusal")

        with mock.patch.object(estock_move, "read_export", side_effect=self.export), \
             mock.patch.object(estock_db, "run", side_effect=refuse):
            self.c.post(URL, headers=POST)
            self.assertEqual(self.wait_for("failed")["message"], "synthetic refusal")
        state = json.loads((self.tmp / "estock-move" / self.ctx.org_id / "state.json").read_text("utf-8"))
        self.assertIsNone(state["fingerprint"])


class StartAfterRealMove(Move):
    def applied_move(self, export_sha):
        with self.db.transaction():
            self.db.execute("INSERT INTO import_runs(id,org_id,branch_id,kind,source_system,filename,file_sha256,"
                            "mapping,options,status) VALUES(?,?,?,?,?,?,?,?,?,?)",
                            ("synthetic-run", self.ctx.org_id, self.ctx.branch_id, "items", "estock_db", "x",
                             "synthetic-sha", "{}", json.dumps({"export_sha": export_sha}), "applied"))

    def test_start_is_not_refused_by_an_earlier_move(self):
        self.applied_move("a" * 64)
        self.assertIsNone(estock_db.refusal(self.db, self.ctx, None))
        self.assertIn("تصدير تاني", estock_db.refusal(self.db, self.ctx, "b" * 64))
        with mock.patch.object(estock_move, "read_export", side_effect=self.export) as reader:
            response = self.c.post(URL, headers=POST)
            self.assertEqual(response.status_code, 202, response.text)
            # the run still compares the real export with the earlier move
            self.assertIn("تصدير تاني", self.wait_for("failed")["message"])
            reader.assert_called_once()


class ManifestShape(Move):
    def test_missing_column_is_named(self):
        folder = self.tmp / "missing"
        bad_manifest(folder, '"instance","database","schema","table","rows"', '"PC","stock","dbo","Products","1"')
        with self.assertRaises(estock_db.ManifestError) as caught:
            estock_db.Export(folder)
        self.assertIn("ناقص فيه عمود file", caught.exception.message)

    def test_extra_cell_is_named(self):
        folder = self.tmp / "extra"
        bad_manifest(folder, '"instance","database","schema","table","rows","file"',
                     '"PC","stock","dbo","Products","1","01_PC\\001.csv","surplus"')
        with self.assertRaises(estock_db.ManifestError) as caught:
            estock_db.Export(folder)
        self.assertIn("السطر 2 في manifest.csv", caught.exception.message)

    def test_rehearsal_shows_the_manifest_reason(self):
        def read(folder, progress):
            bad_manifest(folder, '"instance","database","schema","rows","file"', '"PC","stock","dbo","1","a.csv"')

        with mock.patch.object(estock_move, "read_export", side_effect=read):
            self.c.post(URL, headers=POST)
            message = self.wait_for("failed")["message"]
        self.assertIn("manifest.csv", message)
        self.assertIn("عمود table", message)
        self.assertNotIn("KeyError", message)
