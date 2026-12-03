"""Review f3: the E-Stock move on a PC with little RAM. Fingerprints stream each table file (same value as before,
one read per file), and a MemoryError in the command-line move or trial says RAM, never disk space.
Every export here is synthetic."""
import hashlib
import io
import os
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from app.dataimport import estock_db, estock_move
from tests.helpers import DBTestCase, OWNER_PW
from tests.test_estock_db_import import base_tables, write_export


def old_sha(ex: estock_db.Export, *names: str) -> str:
    """The fingerprint as it was computed before (whole file in memory), to prove the value did not change."""
    h = hashlib.sha256()
    for n in names:
        t = ex.tables.get(n.lower())
        h.update(n.lower().encode())
        if t and t["path"].is_file():
            h.update(hashlib.sha256(t["path"].read_bytes()).digest())
    return h.hexdigest()


def old_fingerprint(folder: Path) -> str:
    ex = estock_db.Export(folder)
    digest = hashlib.sha256()
    for path in (folder / "summary.txt", folder / "tables" / "manifest.csv"):
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    digest.update(old_sha(ex, *sorted(t["name"] for t in ex.tables.values())).encode("ascii"))
    return digest.hexdigest()


class TestFingerprints(DBTestCase):
    def export(self) -> Path:
        tables = base_tables()
        # a bigger synthetic table, so the file spans several read chunks
        tables["Customer"] = tables["Customer"] + [
            {"customer_id": str(1000 + i), "customer_name_ar": f"عميل تجربة {i}", "customer_name_en": f"Synthetic {i}"}
            for i in range(30000)]
        folder = write_export(Path(tempfile.mkdtemp(dir=self.tmp, prefix="exp")), tables)
        (folder / "summary.txt").write_text("RESULT: PASS - synthetic\n", encoding="utf-8")
        return folder

    def test_streamed_file_hash_equals_the_whole_file_hash(self):
        path = self.tmp / "synthetic.bin"
        for size in (0, 1, 4095, 4096, 4097, 3 * 4096 + 7, 1024 ** 2 + 3):
            path.write_bytes(os.urandom(size))
            want = hashlib.sha256(path.read_bytes()).digest()
            self.assertEqual(estock_db.file_sha256(path), want, size)
            self.assertEqual(estock_db.file_sha256(path, chunk=4096), want, size)

    def test_export_fingerprints_keep_their_old_values(self):
        folder = self.export()
        ex = estock_db.Export(folder)
        names = sorted(t["name"] for t in ex.tables.values())
        big = max(ex.tables.values(), key=lambda t: t["path"].stat().st_size)["path"]
        self.assertGreater(big.stat().st_size, 1024 ** 2)      # more than one chunk
        want_source = old_sha(ex, *names)
        want_items = old_sha(ex, "Products", "Companys")
        want_missing = old_sha(ex, "NoSuchTable")
        want_fp = old_fingerprint(folder)
        fresh = estock_db.Export(folder)
        self.assertEqual(fresh.source_sha(), want_source)
        self.assertEqual(fresh.sha("Products", "Companys"), want_items)
        self.assertEqual(fresh.sha("NoSuchTable"), want_missing)
        self.assertEqual(fresh.source_sha(), want_source)       # again, from the per-file memo
        self.assertEqual(estock_move.export_fingerprint(folder), want_fp)

    def test_fingerprints_never_load_a_whole_file(self):
        folder = self.export()
        want_source, want_fp = old_sha(estock_db.Export(folder), *sorted(
            t["name"] for t in estock_db.Export(folder).tables.values())), old_fingerprint(folder)

        def no_whole_file(self, *a, **kw):
            raise MemoryError("synthetic: a whole table file in memory")

        with mock.patch.object(Path, "read_bytes", no_whole_file):
            self.assertEqual(estock_db.Export(folder).source_sha(), want_source)
            self.assertEqual(estock_move.export_fingerprint(folder), want_fp)

    def test_each_table_file_is_read_once_per_export(self):
        folder = self.export()
        ex = estock_db.Export(folder)
        with mock.patch.object(estock_db, "file_sha256", wraps=estock_db.file_sha256) as read:
            ex.source_sha()
            ex.sha("Products", "Companys")
            ex.sha("Customer")
            ex.source_sha()
        paths = [c.args[0] for c in read.call_args_list]
        self.assertEqual(len(paths), len(set(paths)))
        self.assertEqual(set(paths), {t["path"] for t in ex.tables.values()})


class TestCommandOutOfMemory(DBTestCase):
    def cmd(self, **kw):
        import manage
        folder = write_export(Path(tempfile.mkdtemp(dir=self.tmp, prefix="exp")), base_tables())
        s = SimpleNamespace(data_dir=self.tmp / "data", upload_dir=self.tmp / "data" / "uploads",
                            backup_path=self.tmp / "backups")
        s.data_dir.mkdir(exist_ok=True)
        a = SimpleNamespace(username="owner", password=OWNER_PW, dir=str(folder), confirm=None, packs=None,
                            status=False, stock_source=None, store=None, database=None, out=str(self.tmp / "out"),
                            backup_dir=None, **kw)

        def broken(*args, **kwargs):
            raise MemoryError("synthetic secret path C:/patients.db")

        buf = io.StringIO()
        with mock.patch.object(manage, "_db", return_value=self.db), \
             mock.patch.object(estock_db, "run", side_effect=broken), redirect_stdout(buf), \
             self.assertLogs("pharm.estock_db", level="ERROR") as logs, self.assertRaises(SystemExit) as stop:
            manage.cmd_import_estock_db(a, s)
        message = str(stop.exception.code)
        self.assertIn("الرام", message)
        self.assertIn("MemoryError", message)
        self.assertNotIn("مساحة", message)
        self.assertNotIn("patients", message)
        self.assertIn("MemoryError", logs.output[0])
        self.assertNotIn("patients", "".join(logs.output))
        return message

    def test_dry_run(self):
        self.assertNotIn("النسخة الاحتياطية", self.cmd(apply=False))

    def test_apply_points_to_the_backup(self):
        self.assertIn("النسخة الاحتياطية", self.cmd(apply=True))

    def test_rehearsal_on_an_empty_database(self):
        self.cmd(apply=False, rehearsal=True)


if __name__ == "__main__":
    import unittest
    unittest.main()
