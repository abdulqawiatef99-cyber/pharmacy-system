"""Review e-backup 2: a restore refused at start-up was renamed "restored-..." and the program opened on the
empty first-run screen; the reason was only in logs/restore.log. Synthetic files only."""
import json
import os
import shutil
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from starlette.testclient import TestClient

import launcher
from app import config
from tests.helpers import needs_browser
from tests.pos_browser import run_node
from app.api.app import create_app
from app.db import Database

FAKE = 'import sys\nprint("RESTORE REFUSED: backup failed verification, nothing restored")\nsys.exit({code})\n'


class TestRestoreFailureShown(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.h, self.program = self.tmp / "home", self.tmp / "program"
        (self.h / "data").mkdir(parents=True)
        self.program.mkdir()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_restore(self, code):
        (self.program / "manage.py").write_text(FAKE.format(code=code), encoding="utf-8")
        (self.h / "data" / "pending_restore.zip").write_bytes(b"synthetic")
        return launcher.run_pending_restore(self.program, self.h, dict(os.environ), 0)

    def test_a_refused_restore_is_kept_as_failed_with_its_reason(self):
        self.assertFalse(self.run_restore(1))
        backups = sorted(p.name for p in (self.h / "backups").iterdir())
        self.assertFalse([n for n in backups if n.startswith("restored-")], backups)
        self.assertTrue([n for n in backups if n.startswith("restore-FAILED-")], backups)
        marker = json.loads((self.h / "data" / launcher.RESTORE_FAILED).read_text(encoding="utf-8"))
        self.assertIn("RESTORE REFUSED", marker["reason"])
        self.assertIn("RESTORE REFUSED", (self.h / "logs" / "restore.log").read_text(encoding="utf-8"))
        # the first-run screen is told
        db = Database(self.tmp / "t.db")
        db.migrate()
        try:
            app = create_app(db, replace(config.load(), upload_dir=self.tmp / "up", data_dir=self.h / "data"))
            got = TestClient(app, base_url="http://127.0.0.1:8000").get("/api/setup").json()
        finally:
            db.close()
        self.assertTrue(got["needed"])
        self.assertIn("RESTORE REFUSED", got["restore_failed"]["reason"])

    def test_a_good_restore_clears_an_old_failure(self):
        self.run_restore(1)
        self.assertTrue(self.run_restore(0))
        self.assertTrue([p for p in (self.h / "backups").iterdir() if p.name.startswith("restored-")])
        self.assertFalse((self.h / "data" / launcher.RESTORE_FAILED).exists())


SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base] = process.argv.slice(1);
  const b = await chromium.launch();
  const p = await b.newPage();
  await p.goto(base + '/#/setup');
  await p.waitForSelector('#restoreForm .badge', { timeout: 15000 });
  const text = await p.textContent('#restoreForm .badge');
  await b.close();
  console.log(JSON.stringify({ text }));
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestSetupShowsTheSavedFailure(unittest.TestCase):
    """Codex P2 on #527: a refusal while the window was closed is shown on opening setup."""
    def test_opening_setup_shows_the_last_refusal(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            (tmp / "data").mkdir()
            (tmp / "data" / launcher.RESTORE_FAILED).write_text(json.dumps(
                {"at": "20261203-010000", "reason": "RESTORE REFUSED: synthetic reason"}), encoding="utf-8")
            db = Database(tmp / "t.db")
            db.migrate()
            self.app = create_app(db, replace(config.load(), upload_dir=tmp / "up", data_dir=tmp / "data"))
            try:
                out = run_node(self, SCRIPT)
            finally:
                db.close()
            self.assertIn("synthetic reason", out["text"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
