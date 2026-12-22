"""M-024 (review of PR 867): the label calibration moved to the device (registers, 0067), and the two paths
that bring settings back still read only org_settings. So a backup restore, and the carry file of a clean
start, handed every device the program defaults and the numbers the owner tuned were gone.

The test proves the thing itself: set a device's calibration, take a real backup, wipe the numbers the way a
fresh start does, restore, and read what the device prints with. Synthetic data only.
"""
from __future__ import annotations

import json
from dataclasses import replace

from app.core import accounts, backup, device_settings as dvs
from app.db import Database
from app.printing import service as printing, settings as rs
from tests.helpers import DBTestCase, OWNER_PW

CALIBRATION = {"label_gap": 4, "label_shift": -3, "label_rows": 2, "label_dpi": 300,
               "label_flip": True, "label_variant": "tear"}
WIPE = ("UPDATE registers SET label_gap=NULL, label_shift=NULL, label_rows=NULL, label_dpi=NULL,"
        " label_flip=NULL, label_variant=NULL WHERE org_id=?")


class TestTheDeviceCalibrationComesBack(DBTestCase):
    def setUp(self):
        super().setUp()
        self.home = self.tmp / "home"
        self.data = self.home / "data"
        self.data.mkdir(parents=True)
        self.bk = self.home / "backups"
        self.upload = self.tmp / "up"
        self.upload.mkdir()
        self.dev = replace(self.ctx, register_id=1)          # the till that is restoring

    def label_cfg(self, ctx=None):
        cfg = printing.label_config(self.db, ctx or self.dev)
        return {k: cfg[k] for k in rs.CALIBRATION_KEYS}

    def defaults(self):
        return {k: rs.DEFAULTS[k] for k in rs.CALIBRATION_KEYS}

    # ------------------------------------------------------------------ a backup restore
    def test_a_backup_restore_brings_the_devices_own_numbers_back(self):
        rs.save(self.db, self.dev, dict(CALIBRATION))
        self.assertEqual(self.label_cfg(), CALIBRATION)
        backup.create(self.db, self.upload, self.bk)                     # a real backup of this database
        with self.db.transaction():                                      # the wipe: what a restore used to leave
            self.db.execute(WIPE, (self.ctx.org_id,))
        self.assertEqual(self.label_cfg(), self.defaults())
        src = [r for r in dvs.sources(self.data, self.bk) if r["kind"] == "backup"][0]
        dvs.restore(self.db, self.dev, src, ["printing"])
        self.assertEqual(self.label_cfg(), CALIBRATION, "the till prints with the numbers it was tuned to")

    def test_the_preview_says_the_devices_numbers_will_change(self):
        """The group used to read «نفس الإعدادات» (the record's defaults either side), so the owner would leave
        it unticked and lose the calibration: the device's numbers are part of the comparison now."""
        rs.save(self.db, self.dev, dict(CALIBRATION))
        backup.create(self.db, self.upload, self.bk)
        with self.db.transaction():
            self.db.execute(WIPE, (self.ctx.org_id,))
        src = [r for r in dvs.sources(self.data, self.bk) if r["kind"] == "backup"][0]
        g = {x["key"]: x for x in dvs.preview(self.db, self.dev, src)["groups"]}["printing"]
        self.assertFalse(g["same"], "the device's numbers differ, so the group is not «same»")
        self.assertTrue(any("ملصقات هذا الجهاز" in line for line in g["lines"]), g["lines"])

    def test_a_copy_from_before_0067_still_lands_on_the_device(self):
        """The record path the older copies use is unchanged: the numbers inside the receipt record go to the
        device that restores, and the record keeps the defaults."""
        with self.db.transaction():
            self.db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?, 'receipt', ?)"
                            " ON CONFLICT(org_id, key) DO UPDATE SET value=excluded.value",
                            (self.ctx.org_id, json.dumps({**rs.DEFAULTS, **CALIBRATION})))
        backup.create(self.db, self.upload, self.bk)
        with self.db.transaction():
            self.db.execute(WIPE, (self.ctx.org_id,))
        src = [r for r in dvs.sources(self.data, self.bk) if r["kind"] == "backup"][0]
        dvs.restore(self.db, self.dev, src, ["printing"])
        self.assertEqual(self.label_cfg(), CALIBRATION)
        kept = json.loads(self.db.one("SELECT value FROM org_settings WHERE org_id=? AND key='receipt'",
                                      (self.ctx.org_id,))["value"])
        self.assertEqual(kept["label_gap"], rs.DEFAULTS["label_gap"], "a device added later starts at the defaults")

    # ------------------------------------------------------------------ the clean-start carry file
    def test_the_carry_file_of_a_clean_start_keeps_it_too(self):
        rs.save(self.db, self.dev, dict(CALIBRATION))
        carry = self.data / dvs.CARRY_FILE
        dvs.carry_out(self.db, carry)
        self.assertEqual(json.loads(carry.read_text(encoding="utf-8"))["calibration"]["label_gap"], 4)
        fresh = Database(self.tmp / "fresh.db")
        self.addCleanup(fresh.close)
        fresh.migrate()
        org = accounts.create_organization(fresh, name="Synthetic", owner_username="fixture",
                                           owner_full_name="Fixture", owner_password=OWNER_PW)
        self.assertIsNone(fresh.one("SELECT label_gap FROM registers WHERE org_id=?", (org["org_id"],))["label_gap"],
                          "a new device row is empty: it prints with the pharmacy's record")
        out = dvs.carry_in(fresh, self.data, org["org_id"], None)
        self.assertTrue(out["applied"], out)
        row = fresh.one("SELECT label_gap, label_shift, label_rows, label_dpi, label_flip, label_variant"
                        " FROM registers WHERE org_id=?", (org["org_id"],))
        self.assertEqual(dict(row), CALIBRATION, "the new install prints with the numbers of the old one")

    def test_a_bad_carried_number_is_dropped_not_written(self):
        """The carried file is on disk between two runs: a value outside the screen's own limits is dropped and
        the device keeps the default, never a number the screen would have refused."""
        rs.save(self.db, self.dev, dict(CALIBRATION))
        carry = self.data / dvs.CARRY_FILE
        dvs.carry_out(self.db, carry)
        data = json.loads(carry.read_text(encoding="utf-8"))
        data["calibration"].update({"label_gap": 99, "label_dpi": 600, "label_variant": "gone"})
        carry.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        fresh = Database(self.tmp / "fresh2.db")
        self.addCleanup(fresh.close)
        fresh.migrate()
        org = accounts.create_organization(fresh, name="Synthetic", owner_username="fixture2",
                                           owner_full_name="Fixture", owner_password=OWNER_PW)
        self.assertTrue(dvs.carry_in(fresh, self.data, org["org_id"], None)["applied"])
        row = fresh.one("SELECT " + ", ".join(rs.CALIBRATION_KEYS) + " FROM registers WHERE org_id=?",
                        (org["org_id"],))
        eff = rs.calibration(dict(row))          # an empty column means: the pharmacy's record, here the defaults
        self.assertEqual((eff["label_gap"], eff["label_dpi"], eff["label_variant"], eff["label_rows"]),
                         (rs.DEFAULTS["label_gap"], rs.DEFAULTS["label_dpi"], rs.DEFAULTS["label_variant"], 2))


if __name__ == "__main__":
    import unittest
    unittest.main()
