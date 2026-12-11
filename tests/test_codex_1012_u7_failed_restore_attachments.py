"""Codex audit 2026-12-10, U7 (P1): a restore that fails after its attachments were copied leaves the live
attachments folder changed.

restore() installs the backup's invoice files into the live uploads folder before it swaps the database. When
anything after that failed (the swap, the E-Stock history, the journal), the files stayed: the live folder no
longer matched the live database, and the restore screen said nothing was restored. And when taking them back
out failed in its turn, the failure was swallowed. Synthetic data only.
"""
import hashlib
from pathlib import Path
from unittest import mock

from app.core import backup
from app.db import Database, new_id
from tests.helpers import DBTestCase

ARCH = b"synthetic E-Stock history, old " * 400
LIVE_ARCH = b"synthetic E-Stock history, live " * 500


class FailedRestoreKeepsAttachments(DBTestCase):
    def setUp(self):
        super().setUp()
        self.up = self.tmp / "uploads"
        self.db_path = Path(self.db.path)
        self.arch = self.db_path.parent / backup.ESTOCK_ARCHIVE
        self.put_archive(ARCH)
        self.content = b"name,qty\nSynthetic item,1\n"
        self.sha = hashlib.sha256(self.content).hexdigest()
        self.file = self.up / self.ctx.org_id / (self.sha + ".csv")
        self.file.parent.mkdir(parents=True)
        self.file.write_bytes(self.content)
        with self.db.transaction():
            self.db.execute(
                "INSERT INTO source_files (id,org_id,sha256,filename,mime_type,size_bytes,storage_path,uploaded_by)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (new_id(), self.ctx.org_id, self.sha, "synthetic.csv", "text/csv",
                 len(self.content), str(self.file), self.ctx.user_id))
        self.bk = backup.create(self.db, self.up, self.tmp / "bk")     # the backup carries the invoice file
        self.put_archive(LIVE_ARCH)                                    # the live history differs from the backup's
        self.file.unlink()                                             # the live copy is gone
        self.db.close()

    def tearDown(self):
        if self.arch.exists():
            self.arch.chmod(0o644)
        super().tearDown()

    def put_archive(self, data):
        if self.arch.exists():
            self.arch.chmod(0o644)
            self.arch.unlink()
        for f in (self.arch.with_name(backup.ARCHIVE_MEMBER), self.arch.with_name(backup.ARCHIVE_MEMBER + ".sha256")):
            f.unlink(missing_ok=True)
        self.arch.write_bytes(data)
        self.arch.chmod(0o444)

    def files(self):
        return sorted(p.relative_to(self.up).as_posix() for p in self.up.rglob("*") if p.is_file())

    def restore(self):
        return backup.restore(self.bk, self.db_path, self.up, self.tmp / "pre")

    def test_a_restore_that_fails_at_the_swap_takes_its_attachment_files_back_out(self):
        real_replace = Path.replace

        def failing_replace(p, target):
            if str(p).endswith(".restoring"):        # the live database file is locked: the swap cannot happen
                raise OSError("simulated: the live database file is locked by another program")
            return real_replace(p, target)

        with mock.patch.object(Path, "replace", failing_replace):
            with self.assertRaises(OSError):
                self.restore()
        self.assertEqual(self.files(), [],
                         "a restore that failed left the backup's invoice files in the live folder")

    def test_a_restore_that_fails_preparing_the_estock_history_takes_them_back_too(self):
        real_copy = backup.shutil.copy2

        def history_copy_fails(src, dst, **kw):
            # the E-Stock history is written next to the live database, after the attachments went in
            if str(dst).endswith(".part") and Path(str(dst)).parent == self.db_path.parent:
                raise OSError("simulated: the E-Stock history cannot be written")
            return real_copy(src, dst, **kw)

        with mock.patch("app.core.backup.shutil.copy2", history_copy_fails):
            with self.assertRaises(OSError):
                self.restore()
        self.assertEqual(self.files(), [],
                         "a restore that failed after installing the attachments left them in the live folder")

    def test_a_file_that_cannot_be_taken_back_out_is_named_in_the_error(self):
        installed = str(self.file)
        real_unlink, real_replace = Path.unlink, Path.replace

        def failing_unlink(p, missing_ok=False):
            if str(p) == installed:                 # e.g. the file is open in another program
                raise OSError("simulated: the file cannot be removed")
            return real_unlink(p, missing_ok)

        def failing_replace(p, target):
            if str(p).endswith(".restoring"):
                raise OSError("simulated: the live database file is locked")
            return real_replace(p, target)

        with mock.patch.object(Path, "replace", failing_replace), \
                mock.patch.object(Path, "unlink", failing_unlink):
            with self.assertRaises(RuntimeError) as caught:
                self.restore()
        self.assertIn(installed, str(caught.exception),
                      "a file left behind in the owner's folder was not named in the error")
        self.assertTrue(self.file.exists(), "the file is still there; the owner has to be told which one")

    def test_a_live_file_that_cannot_be_put_back_is_named_in_the_error(self):
        self.file.parent.mkdir(parents=True, exist_ok=True)
        self.file.write_bytes(b"damaged bytes that were on the disk before the restore")
        target = str(self.file)
        real_unlink, real_replace = Path.unlink, Path.replace

        def failing_replace(p, dest):
            if str(p).endswith(".restoring"):
                raise OSError("simulated: the live database file is locked")
            if "replaced" in Path(str(p)).parts:    # the saved copy cannot go back over the restored one
                raise OSError("simulated: the saved copy cannot be put back")
            return real_replace(p, dest)

        with mock.patch.object(Path, "replace", failing_replace):
            with self.assertRaises(RuntimeError) as caught:
                self.restore()
        self.assertIn(target, str(caught.exception),
                      "a live file that could not be put back was not named in the error")

    def test_the_rollback_never_touches_a_file_outside_the_uploads_folder(self):
        outside = self.tmp / "outside.csv"
        outside.write_bytes(b"not an attachment")
        left = backup._undo_attachments([(outside, None)], self.up)
        self.assertEqual(left, [outside], "a file outside the uploads folder was treated as a restored one")
        self.assertTrue(outside.exists(), "the rollback deleted a file outside the uploads folder")


if __name__ == "__main__":
    import unittest
    unittest.main()
