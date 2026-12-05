"""Review full-2026-12-04 M-128: manifest.csv is written by the E-Stock reader and read back as data, so a
`file` value of `..\\..\\..\\outside.csv` (or an absolute path) made the import read a file outside the export
folder. Synthetic exports only."""
import csv
import io
import tempfile
import unittest
from pathlib import Path

from app.dataimport import estock_db
from tests.test_estock_db_import import base_tables, write_export


def rewrite_manifest(folder: Path, *, file_for: str, value: str) -> None:
    man = folder / "tables" / "manifest.csv"
    with open(man, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        if r["table"] == file_for:
            r["file"] = value
            break
    else:
        raise AssertionError(f"{file_for} not in the synthetic manifest")
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=list(rows[0]), quoting=csv.QUOTE_ALL, lineterminator="\r\n")
    w.writeheader()
    w.writerows(rows)
    man.write_bytes(b"\xef\xbb\xbf" + buf.getvalue().encode("utf-8"))


class TestManifestStaysInsideTheExport(unittest.TestCase):
    def test_a_file_that_climbs_out_of_the_export_folder_is_refused(self):
        folder = Path(tempfile.mkdtemp())
        write_export(folder, base_tables())
        outside = folder.parent / "outside-synthetic.csv"
        outside.write_text('"id"\r\n"1"\r\n', encoding="utf-8")
        rewrite_manifest(folder, file_for="Products", value="..\\..\\outside-synthetic.csv")
        with self.assertRaises(estock_db.ExportError) as refused:
            estock_db.Export(folder)
        self.assertIn("خارج مجلد القراية", refused.exception.message)

    def test_an_absolute_path_to_another_folder_is_refused(self):
        folder = Path(tempfile.mkdtemp())
        write_export(folder, base_tables())
        outside = folder.parent / "outside-synthetic-abs.csv"
        outside.write_text('"id"\r\n"1"\r\n', encoding="utf-8")
        rewrite_manifest(folder, file_for="Products", value=str(outside))
        with self.assertRaises(estock_db.ExportError):
            estock_db.Export(folder)

    def test_a_normal_export_still_loads(self):
        folder = Path(tempfile.mkdtemp())
        write_export(folder, base_tables())
        ex = estock_db.Export(folder)
        self.assertIn("products", ex.tables)
        self.assertTrue(ex.tables["products"]["path"].is_file())
