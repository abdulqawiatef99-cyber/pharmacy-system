"""Review f10 (f-estock item 10): several E-Stock-like databases, none named `stock`. The move screen showed
«اتأكد إن إي ستوك شغال»; now it names the databases and lets the owner choose (or takes the only one with
sales). All exports are synthetic."""
import csv
import io
import tempfile
import time
from dataclasses import replace
from pathlib import Path
from unittest import mock

from starlette.testclient import TestClient

from app import config
from app.api.app import create_app
from app.dataimport import estock_db, estock_move
from tests.helpers import DBTestCase, OWNER_PW
from tests.test_estock_db_import import base_tables, write_export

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

    def test_screen_names_the_databases_and_the_owner_chooses(self):
        read = lambda folder, progress: two_databases(folder)
        with mock.patch.object(estock_move, "read_export", side_effect=read):
            self.assertEqual(self.c.post(URL, headers=POST).status_code, 202)
            state = self.wait_for("failed")
            self.assertNotIn("اتأكد إن إي ستوك شغال", state["message"])
            self.assertIn("PC/PharmaA", state["message"])
            self.assertEqual([d["name"] for d in state["databases"]], ["PC/PharmaA", "PC/PharmaB"])
            refused = self.c.post(URL, headers=POST, json={"database": "PC/Other"})
            self.assertEqual(refused.status_code, 422, refused.text)
            self.assertEqual(self.c.post(URL, headers=POST, json={"database": "PC/PharmaB"}).status_code, 202)
            done = self.wait_for("done")
        self.assertEqual(done["database"], "PC/PharmaB")             # remembered for the next attempts
        export = self.tmp / "estock-move" / self.ctx.org_id / done["id"] / "export"
        self.assertEqual(estock_db.Export(export).database, "PharmaB")   # the rehearsal read the chosen one
