"""Codex audit 2026-12-10, U5 (P1): a restore must not become runnable before its request is committed.

The backup screen moved the file to `pending_restore.zip` (the name the launcher runs at the next start) and
wrote the owner's go-ahead marker before the audit row that records the request was committed. A power cut
between the two left a restore the program had no record of, and the next start ran it over the data.
Synthetic data only.
"""
import os
from unittest import mock

from starlette.testclient import TestClient

from app.core import backup
from tests.helpers import OWNER_PW
from tests.test_backup_restore_screen import H, _RestoreCase


class Killed(BaseException):
    """A power cut at that line: the process dies, so no `except Exception` runs."""


class RestoreRunnableOnlyAfterItsRequestIsCommitted(_RestoreCase):
    def test_a_restore_killed_before_the_commit_never_becomes_runnable(self):
        c = TestClient(self.app, base_url="http://127.0.0.1:8000", raise_server_exceptions=False)
        c.post("/api/auth/login", json={"username": "owner", "password": OWNER_PW}, headers=H)
        r = c.post("/api/backup/inspect", headers=H, files={"file": ("b.zip", self.archive.read_bytes())})
        self.assertEqual(r.status_code, 200, r.text)
        token = r.json()["token"]
        with mock.patch.dict(os.environ, {"PHARM_LAUNCHER": "1"}), \
                mock.patch("app.api.app.audit.record", side_effect=Killed()):
            try:                      # the kill lands here, wrapped or not: the process is gone either way
                c.post("/api/backup/restore", headers=H,
                       json={"confirm": backup.RESTORE_WORDS[0], "token": token})
            except BaseException:     # noqa: BLE001 - a power cut is not an exception the server can answer
                pass
        self.assertFalse((self.tmp / "data" / "pending_restore.zip").exists(),
                         "a restore whose request was never committed is runnable at the next start")
        self.assertFalse((self.tmp / "data" / backup.RESTORE_ACCEPTED).exists(),
                         "the owner's go-ahead outlived the request it was given for")

    def test_the_normal_restore_is_still_staged_and_accepted(self):
        c = TestClient(self.app, base_url="http://127.0.0.1:8000", raise_server_exceptions=False)
        c.post("/api/auth/login", json={"username": "owner", "password": OWNER_PW}, headers=H)
        r = c.post("/api/backup/inspect", headers=H, files={"file": ("b.zip", self.archive.read_bytes())})
        token = r.json()["token"]
        with mock.patch.dict(os.environ, {"PHARM_LAUNCHER": "1"}), \
                mock.patch("app.api.app.threading.Timer") as timer:
            r = c.post("/api/backup/restore", headers=H,
                       json={"confirm": backup.RESTORE_WORDS[0], "token": token})
        self.assertEqual(r.status_code, 200, r.text)
        pending = self.tmp / "data" / "pending_restore.zip"
        self.assertTrue(pending.is_file(), "the accepted restore was not staged for the next start")
        self.assertEqual(backup.archive_sha256(pending), token)
        self.assertTrue((self.tmp / "data" / backup.RESTORE_ACCEPTED).is_file())
        self.assertEqual(timer.call_count, 1, "the program was not restarted to run the restore")


if __name__ == "__main__":
    import unittest
    unittest.main()
