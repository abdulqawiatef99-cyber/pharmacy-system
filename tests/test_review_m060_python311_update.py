"""Review full-2026-12-04, M-060 (P2): the update verifier hashed the archive members with
hashlib.file_digest, which only exists from Python 3.12, while manage.py's preflight accepts 3.11. On 3.11
every prepare died with AttributeError and the update button answered 500 instead of an Arabic reason.
The test removes the attribute for its duration, exactly as a 3.11 interpreter lacks it, so it fails on
develop 3670561 on any Python and passes with the fix."""
import hashlib
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path

from app.core import smart_update


class TestUpdateVerifierOnPython311(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pharm-m060-"))
        self.archive = self.tmp / "bundle.zip"
        with zipfile.ZipFile(self.archive, "w") as z:
            z.writestr("program/app.py", "print(1)")
            z.writestr("program/docs/readme.txt", "x")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_archive_files_hashes_without_hashlib_file_digest(self):
        saved = getattr(hashlib, "file_digest", None)
        if saved is not None:
            del hashlib.file_digest
        try:
            files = smart_update._archive_files(self.archive, packages=True)
        finally:
            if saved is not None:
                hashlib.file_digest = saved
        self.assertEqual(files["program/app.py"], hashlib.sha256(b"print(1)").hexdigest())
        self.assertEqual(files["program/docs/readme.txt"], hashlib.sha256(b"x").hexdigest())
