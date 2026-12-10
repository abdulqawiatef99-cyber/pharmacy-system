"""Codex audit 2026-12-10, U4 (P1): the command-line restore can run while the program is writing.

`manage.py restore --yes` printed "stop the program first" and then restored anyway: it never checked. A
restore that swaps the database under a running program loses whatever the cashier wrote after the swap, and
the running program keeps writing into a file nobody reads. Synthetic data only.
"""
import argparse
import os
from dataclasses import replace
from pathlib import Path
from unittest import mock

import manage
import release_bootstrap as releases
from app import config
from app.core import backup
from app.db import Database
from tests.helpers import DBTestCase


class CliRestoreLock(DBTestCase):
    def setUp(self):
        super().setUp()
        self.db_path = Path(self.db.path)
        self.up = self.tmp / "uploads"
        self.s = replace(config.load(), data_dir=self.tmp / "data", db_path=self.db_path,
                         upload_dir=self.up, backup_dir=self.tmp / "backups")
        self.add_item("Panadol 500mg 24 tab")
        self.bk = backup.create(self.db, self.up, self.tmp / "bk")     # the backup holds one item
        self.add_item("Brufen 400mg 30 tab")                          # the live data holds two
        self.db.close()

    def add_item(self, name):
        from app.catalog import service as cat
        cat.create_item(self.db, self.ctx, {"name_en": name, "pack_size": 2, "public_price": 4000})

    def items(self):
        db = Database(self.db_path)
        try:
            return db.one("SELECT count(*) n FROM items")["n"]
        finally:
            db.close()

    def args(self):
        return argparse.Namespace(archive=str(self.bk), yes=True, pre_dir=None,
                                  allow_missing_attachments=False, accept_warnings=False)

    def test_a_restore_while_the_program_is_running_is_refused(self):
        lock = releases.stage0_lock(releases.code_home(self.s.data_dir))   # the running program holds this
        lock.__enter__()
        try:
            with self.assertRaises(SystemExit) as caught:
                manage.cmd_restore(self.args(), self.s)
        finally:
            lock.__exit__(None, None, None)
        self.assertEqual(caught.exception.code, 2)
        self.assertEqual(self.items(), 2, "the command-line restore replaced the data of a running program")

    def test_the_launchers_own_restore_runs_under_the_lock_it_holds(self):
        # Codex P1 on #769: the launcher holds the lock for its whole life and runs `manage.py restore` itself for a
        # restore asked from the first-run screen; that restore must run, not be refused by the launcher's own lock.
        lock = releases.stage0_lock(releases.code_home(self.s.data_dir))   # held by the launcher
        lock.__enter__()
        try:
            with mock.patch.dict(os.environ, {"PHARM_LAUNCHER": "1"}):
                manage.cmd_restore(self.args(), self.s)
        finally:
            lock.__exit__(None, None, None)
        self.assertEqual(self.items(), 1, "the launcher's restore was refused by its own lock")

    # Codex P1 on #769: the serve lock itself is pinned, not only the restore's side of it.
    def serve(self, launcher: bool, during):
        env = {k: v for k, v in os.environ.items() if k != "PHARM_LAUNCHER"}
        if launcher:
            env["PHARM_LAUNCHER"] = "1"
        seen = []
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch("uvicorn.run", side_effect=lambda *a, **k: seen.append(during())), \
                mock.patch("app.core.tools_folder.refresh"):
            manage.cmd_serve(argparse.Namespace(host="127.0.0.1", port=0), self.s)
        return seen

    def lock_free(self):
        """True when the stage-0 lock can be taken right now (and gives it back at once)."""
        lock = releases.stage0_lock(releases.code_home(self.s.data_dir))
        try:
            lock.__enter__()
        except releases.ReleaseError:
            return False
        lock.__exit__(None, None, None)
        return True

    def test_a_direct_serve_holds_the_lock_while_it_runs(self):
        self.assertEqual(self.serve(False, self.lock_free), [False], "the direct serve ran without the lock")

    def test_a_second_direct_serve_is_refused(self):
        lock = releases.stage0_lock(releases.code_home(self.s.data_dir))   # the first copy, already running
        lock.__enter__()
        try:
            with mock.patch("uvicorn.run") as run, self.assertRaises(SystemExit):
                env = {k: v for k, v in os.environ.items() if k != "PHARM_LAUNCHER"}
                with mock.patch.dict(os.environ, env, clear=True):
                    manage.cmd_serve(argparse.Namespace(host="127.0.0.1", port=0), self.s)
            run.assert_not_called()
        finally:
            lock.__exit__(None, None, None)

    def test_the_launchers_serve_does_not_take_the_lock_again(self):
        # the launcher holds the lock itself for its whole life; its serve must not try to take it a second time
        self.assertEqual(self.serve(True, self.lock_free), [True])


if __name__ == "__main__":
    import unittest
    unittest.main()
