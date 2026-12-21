"""M-024 (receipt settings, from the code review): the printer was per device but the label calibration
(gap, shift, labels per page, DPI, flip, job variant) was one record for the whole pharmacy, so a second till
printed with the first till's numbers — the pain the owner meets when the pharmacy's device is swapped.
Each device now keeps its own, and a device that never saved one starts at the defaults. Synthetic data."""
import json
import shutil
import tempfile
from dataclasses import replace
from pathlib import Path

from starlette.testclient import TestClient

from app import config
from app.api.app import create_app
from app.core import accounts
from app.db import MIGRATIONS_DIR, Database
from app.printing import service as printing, settings as rs
from app.purchasing.service import Purchasing
from app.sales import registers
from tests.helpers import OWNER_PW, fresh_database
from tests.test_api import APICase, H

CALIBRATION = {"label_gap": 4, "label_shift": -3, "label_rows": 2, "label_dpi": 300,
               "label_flip": True, "label_variant": "tear"}


class TestOneCalibrationPerDevice(APICase):
    def setUp(self):
        super().setUp()
        registers.save(self.db, self.ctx, {"name": "الجهاز الفرعي"})          # id 2
        self.dev1 = replace(self.ctx, register_id=1)
        self.dev2 = replace(self.ctx, register_id=2)

    def label_cfg(self, ctx):
        cfg = printing.label_config(self.db, ctx)
        return {k: cfg[k] for k in rs.CALIBRATION_KEYS}

    def test_a_second_till_does_not_inherit_the_first_ones_numbers(self):
        rs.save(self.db, self.dev1, dict(CALIBRATION))
        self.assertEqual(self.label_cfg(self.dev1), CALIBRATION)
        # the defect: device 2 used to print with device 1's calibration
        self.assertEqual(self.label_cfg(self.dev2), rs.calibration())

    def test_each_device_keeps_its_own_numbers(self):
        rs.save(self.db, self.dev1, dict(CALIBRATION))
        rs.save(self.db, self.dev2, {"label_gap": 1, "label_shift": 0.5})
        self.assertEqual(self.label_cfg(self.dev1), CALIBRATION)
        self.assertEqual(self.label_cfg(self.dev2),
                         {**rs.calibration(), "label_gap": 1, "label_shift": 0.5})

    def test_the_pharmacy_record_keeps_the_defaults_a_new_device_starts_at(self):
        rs.save(self.db, self.dev1, dict(CALIBRATION))
        saved = rs.get(self.db, self.ctx.org_id)
        self.assertEqual({k: saved[k] for k in rs.CALIBRATION_KEYS}, rs.calibration())
        # a device added later starts there, not at the first till's numbers
        registers.save(self.db, self.ctx, {"name": "جهاز ثالث"})
        self.assertEqual(self.label_cfg(replace(self.ctx, register_id=3)), rs.calibration())

    def test_a_device_without_a_register_still_reads_the_pharmacy_record(self):
        """Before any device is bound the owner tunes the defaults once (the screen does this), and the
        device that binds later prints with them."""
        rs.save(self.db, replace(self.ctx, register_id=None), {"label_gap": 3})
        self.assertEqual(self.label_cfg(self.dev2)["label_gap"], 3)


    def test_a_restore_writes_only_this_branch_device(self):
        """Review finding: a register id is unique per branch (the key is org + branch + id), so restoring on
        one branch must not stamp its numbers on another branch's register with the same id."""
        from app.core import device_settings as dvs
        with self.db.transaction():
            self.db.execute("INSERT INTO branches (id, org_id, name) VALUES ('other-branch', ?, 'فرع تاني')",
                            (self.ctx.org_id,))
        # the trigger gives the new branch its own register 1, which starts at the defaults
        there = lambda: self.db.one(  # noqa: E731
            "SELECT label_gap FROM registers WHERE org_id=? AND branch_id='other-branch' AND id=1",
            (self.ctx.org_id,))["label_gap"]
        here = lambda: self.db.one(  # noqa: E731
            "SELECT label_gap FROM registers WHERE org_id=? AND branch_id=? AND id=1",
            (self.ctx.org_id, self.ctx.branch_id))["label_gap"]
        self.assertIsNone(there())
        with self.db.transaction():
            dvs._calibration_to_device(self.db, self.ctx.org_id, self.ctx.branch_id, 1,
                                       json.dumps({"label_gap": 5, "label_shift": 1.5}))
        self.assertEqual((here(), there()), (5, None))

class TestTheScreenShowsTheDevicesOwnCalibration(APICase):
    def setUp(self):
        super().setUp()
        self.settings = replace(config.load(), data_dir=self.tmp, upload_dir=self.tmp / "up",
                                backup_dir=self.tmp / "backups", allowed_hosts=("main-fixture",))
        app = create_app(self.db, self.settings, Purchasing(self.db, self.settings))
        self.main = TestClient(app, client=("127.0.0.1", 41000), base_url="http://127.0.0.1")
        self.sub = TestClient(app, base_url="http://main-fixture:8765", client=("192.0.2.2", 41001))
        for client in (self.main, self.sub):
            self.http_login(client=client)
        self.sub_id = self.main.post("/api/settings/registers", json={"name": "الجهاز الفرعي"}, headers=H).json()["id"]
        for client, rid in ((self.main, 1), (self.sub, self.sub_id)):
            self.assertEqual(client.post("/api/settings/registers/bind", json={"register_id": rid}, headers=H).status_code,
                             200)

    def receipt(self, client):
        r = client.get("/api/settings/receipt", headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_each_screen_shows_its_own_device(self):
        r = self.main.put("/api/settings/receipt", json=dict(CALIBRATION), headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        first = self.receipt(self.main)
        self.assertEqual({k: first[k] for k in rs.CALIBRATION_KEYS}, CALIBRATION)
        self.assertEqual(first["device_register"]["id"], 1)
        second = self.receipt(self.sub)
        self.assertEqual({k: second[k] for k in rs.CALIBRATION_KEYS}, rs.calibration())
        self.assertEqual(second["device_register"]["id"], self.sub_id)

    def test_the_sub_till_tuning_its_own_label_leaves_the_first_one_alone(self):
        self.main.put("/api/settings/receipt", json=dict(CALIBRATION), headers=H)
        self.sub.put("/api/settings/receipt", json={"label_gap": 0, "label_flip": False}, headers=H)
        self.assertEqual(self.receipt(self.main)["label_gap"], 4)
        self.assertEqual(self.receipt(self.sub)["label_gap"], 0)


class TestUpgradeKeepsTheCalibrationOfEveryDevice(APICase):
    def test_the_migration_moves_the_pharmacy_numbers_onto_each_device(self):
        folder = Path(tempfile.mkdtemp(prefix="pharm-0066-"))
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        old = folder / "through-0065"
        old.mkdir()
        for f in MIGRATIONS_DIR.glob("*.sql"):
            if int(f.name[:4]) <= 65:
                (old / f.name).write_bytes(f.read_bytes())
        db = Database(folder / "upgrade.db")
        self.addCleanup(db.close)
        db.migrate(old)
        accounts.create_organization(db, name="Synthetic", owner_username="fixture",
                                     owner_full_name="Fixture", owner_password=OWNER_PW)
        org, branch = tuple(db.one("SELECT org_id, id FROM branches"))
        with db.transaction():
            db.execute("INSERT INTO registers (org_id, branch_id, id, name) VALUES (?,?,2,'Secondary')", (org, branch))
            db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?, 'receipt', ?)",
                       (org, '{"label_gap": 3, "label_shift": -2.5, "label_rows": 2, "label_dpi": 300,'
                             ' "label_flip": true, "label_variant": "tear"}'))
        self.assertIn("0067_device_label_calibration", db.migrate())
        rows = db.all("SELECT id, label_gap, label_shift, label_rows, label_dpi, label_flip, label_variant"
                      " FROM registers ORDER BY id")
        for row in rows:                       # both devices keep exactly what they printed with before
            self.assertEqual(tuple(row)[1:], (3, -2.5, 2, 300, 1, "tear"))
        kept = db.one("SELECT value FROM org_settings WHERE org_id=? AND key='receipt'", (org,))["value"]
        self.assertNotIn('"label_gap":3', kept)          # the pharmacy record holds the defaults now
        self.assertIn('"label_gap":2', kept)
