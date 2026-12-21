"""A swapped PC carries the numbers its labels were printed with (0067, M-024).

0067 moved the six receipt-calibration numbers onto the device row and reset the pharmacy's receipt record to the
program defaults. Printing reads the device first, so the pharmacy PC keeps printing exactly as it did. But
`manage.py export-device-settings` (the carry file a clean start writes before the data folder is renamed) reads
the receipt record — the one 0067 just reset — and carried no device numbers at all. A swapped or reinstalled PC
therefore printed labels with gap 2, one label per page and variant current, and said nothing: the pharmacy found
out by looking at a label.

The carry file now carries the main device's six numbers, and the first-run setup puts them on the new machine's
own device row. These tests assert the numbers are in the file, not that the export ran.
"""
import json
import secrets
from dataclasses import replace

from app import config
from app.api.app import create_app
from app.core import device_settings, security
from app.purchasing.service import Purchasing
from unittest import mock

from tests.helpers import DBTestCase

CAL = {"label_gap": 4, "label_shift": -1.5, "label_rows": 2, "label_dpi": 300, "label_flip": 1,
       "label_variant": "tear_clamp"}


class TestCarryCarriesTheCalibration(DBTestCase):
    def setUp(self):
        super().setUp()
        self.s = replace(config.load(), upload_dir=self.tmp / "up", anthropic_api_key=None,
                         data_dir=self.tmp, backup_dir=self.tmp / "backups")
        (self.tmp / "up").mkdir(exist_ok=True)
        (self.tmp / "backups").mkdir(exist_ok=True)
        create_app(self.db, self.s, Purchasing(self.db, self.s))     # the app is what creates the schema the tests read
        # the screens read the carry files from the app's data folder; in a test that folder is this tmp one
        patcher = mock.patch("app.config.load", return_value=self.s)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.pw = "test-only-" + secrets.token_hex(10)
        with self.db.transaction():
            self.db.execute("UPDATE users SET password_hash=? WHERE username='owner'",
                            (security.hash_password(self.pw),))
            self.branch = self.db.one("SELECT id FROM branches WHERE org_id=? LIMIT 1", (self.ctx.org_id,))["id"]
            if not self.db.one("SELECT 1 FROM registers WHERE org_id=? AND branch_id=? AND id=1",
                               (self.ctx.org_id, self.branch)):
                self.db.execute("INSERT INTO registers (org_id, branch_id, id, name, active) VALUES (?,?,?,?,1)",
                                (self.ctx.org_id, self.branch, 1, "Drawer 1"))
            self.db.execute("UPDATE registers SET " + ", ".join(f"{k}=?" for k in CAL)
                            + " WHERE org_id=? AND branch_id=? AND id=1",
                            (*CAL.values(), self.ctx.org_id, self.branch))

    def test_the_numbers_are_in_the_carried_file(self):
        """The database here is migrated to the latest schema (0067 included), which is the state the pharmacy's
        copy is in when the carry file is written."""
        out = self.tmp / device_settings.CARRY_FILE
        device_settings.carry_out(self.db, out)
        data = json.loads(out.read_text(encoding="utf-8"))
        self.assertIn("registers", data, "the carry file says nothing about the device's calibration")
        carried = [r for r in data["registers"] if r["id"] == 1]
        self.assertEqual(len(carried), 1, data["registers"])
        for k, v in CAL.items():
            self.assertEqual(carried[0]["values"][k], v, k)
        self.assertEqual(carried[0]["name"], "الجهاز الرئيسي")      # a person reading the file sees which device it was

    def test_a_clean_start_puts_them_on_the_new_machine(self):
        out = self.tmp / device_settings.CARRY_FILE
        device_settings.carry_out(self.db, out)
        # the new machine: the same pharmacy, its device row back at the program defaults
        with self.db.transaction():
            self.db.execute("UPDATE registers SET label_gap=2, label_shift=0, label_rows=1, label_dpi=203,"
                            " label_flip=0, label_variant='current' WHERE id=1 AND branch_id=? AND org_id=?",
                            (self.branch, self.ctx.org_id))
        device_settings.carry_in(self.db, self.tmp, self.ctx.org_id, None)
        row = self.db.one("SELECT * FROM registers WHERE id=1 AND branch_id=? AND org_id=?", (self.branch, self.ctx.org_id))
        for k, v in CAL.items():
            self.assertEqual(row[k], v, k)

    def test_a_second_till_is_carried_by_its_own_numbers(self):
        """Two devices on one drawer print with different numbers; the file carries both, each named, and each
        lands on the device with the same branch and id — never the first device's numbers on the second."""
        with self.db.transaction():
            self.db.execute("INSERT INTO registers (org_id, branch_id, id, name, active, label_gap, label_shift,"
                            " label_rows, label_dpi, label_flip, label_variant) VALUES (?,?,?,?,1,7,0.5,2,203,0,'tear')",
                            (self.ctx.org_id, self.branch, 2, "Drawer 2"))
        out = self.tmp / device_settings.CARRY_FILE
        device_settings.carry_out(self.db, out)
        data = json.loads(out.read_text(encoding="utf-8"))
        by_id = {r["id"]: r for r in data["registers"]}
        self.assertEqual(by_id[1]["values"]["label_gap"], 4)
        self.assertEqual(by_id[2]["values"]["label_gap"], 7)
        self.assertEqual(by_id[2]["values"]["label_variant"], "tear")
        # the new machine knows only its own drawer (id 1): the second till is not poured onto it
        with self.db.transaction():
            self.db.execute("DELETE FROM registers WHERE id=2 AND branch_id=? AND org_id=?", (self.branch, self.ctx.org_id))
            self.db.execute("UPDATE registers SET label_gap=2, label_shift=0, label_rows=1, label_dpi=203,"
                            " label_flip=0, label_variant='current' WHERE id=1 AND branch_id=? AND org_id=?",
                            (self.branch, self.ctx.org_id))
        device_settings.carry_in(self.db, self.tmp, self.ctx.org_id, None)
        row = self.db.one("SELECT label_gap FROM registers WHERE id=1 AND branch_id=? AND org_id=?",
                          (self.branch, self.ctx.org_id))
        self.assertEqual(row["label_gap"], 4)                 # its own numbers, not the second till's
        self.assertIsNone(self.db.one("SELECT 1 FROM registers WHERE id=2 AND branch_id=? AND org_id=?",
                                      (self.branch, self.ctx.org_id)))

    def test_a_machine_that_kept_only_the_second_till_gets_its_own_numbers(self):
        """The mirror of the first-till case, and the one that pins the matching rule: with only register 2 left
        on the machine, a rule that pours the file's first entry onto whatever register exists would give it
        register 1's numbers. Matching by branch and id gives it its own — 7, not 4."""
        with self.db.transaction():
            self.db.execute("INSERT INTO registers (org_id, branch_id, id, name, active, label_gap, label_shift,"
                            " label_rows, label_dpi, label_flip, label_variant) VALUES (?,?,?,?,1,7,0.5,2,203,0,'tear')",
                            (self.ctx.org_id, self.branch, 2, "Drawer 2"))
        out = self.tmp / device_settings.CARRY_FILE
        device_settings.carry_out(self.db, out)
        with self.db.transaction():
            self.db.execute("DELETE FROM registers WHERE id=1 AND branch_id=? AND org_id=?",
                            (self.branch, self.ctx.org_id))
            self.db.execute("UPDATE registers SET label_gap=2, label_shift=0, label_rows=1, label_dpi=203,"
                            " label_flip=0, label_variant='current' WHERE id=2 AND branch_id=? AND org_id=?",
                            (self.branch, self.ctx.org_id))
        device_settings.carry_in(self.db, self.tmp, self.ctx.org_id, None)
        row = self.db.one("SELECT * FROM registers WHERE id=2 AND branch_id=? AND org_id=?",
                          (self.branch, self.ctx.org_id))
        self.assertEqual(row["label_gap"], 7)                 # its own number, not the first device's 4
        self.assertEqual(row["label_variant"], "tear")
        self.assertEqual(row["label_dpi"], 203)

    def test_two_tills_on_one_machine_both_get_their_own_numbers(self):
        """Codex P2 on #884: the file names every device, and the clean start wrote only the device that was
        restoring. A pharmacy that runs two tills on one drawer brings both back and one of them silently printed
        with the record's defaults."""
        with self.db.transaction():
            self.db.execute("INSERT INTO registers (org_id, branch_id, id, name, active, label_gap, label_shift,"
                            " label_rows, label_dpi, label_flip, label_variant) VALUES (?,?,?,?,1,7,0.5,2,203,0,'tear')",
                            (self.ctx.org_id, self.branch, 2, "Drawer 2"))
        out = self.tmp / device_settings.CARRY_FILE
        device_settings.carry_out(self.db, out)
        with self.db.transaction():
            self.db.execute("UPDATE registers SET label_gap=2, label_shift=0, label_rows=1, label_dpi=203,"
                            " label_flip=0, label_variant='current' WHERE branch_id=? AND org_id=?",
                            (self.branch, self.ctx.org_id))
        device_settings.carry_in(self.db, self.tmp, self.ctx.org_id, None)
        rows = {r["id"]: r for r in self.db.all(
            "SELECT * FROM registers WHERE branch_id=? AND org_id=?", (self.branch, self.ctx.org_id))}
        self.assertEqual(rows[1]["label_gap"], 4)                  # the restoring device, as before
        self.assertEqual(rows[2]["label_gap"], 7)                  # the second till: was left at the default 2
        self.assertEqual(rows[2]["label_variant"], "tear")
        after = json.loads(self.db.one("SELECT after_json FROM audit_log WHERE action='settings.restore_devices'"
                                       " ORDER BY rowid DESC LIMIT 1")["after_json"])
        self.assertEqual(sorted(after["registers_carried"]), [1, 2])

    def test_the_same_register_number_in_two_branches_is_two_devices(self):
        """A register id is only unique inside its branch: a log keyed by the number alone lost one of the two."""
        with self.db.transaction():
            for b in ("br2", "br3"):
                self.db.execute("INSERT INTO branches (id, org_id, name) VALUES (?,?,?)", (b, self.ctx.org_id, b))
                if not self.db.one("SELECT 1 FROM registers WHERE org_id=? AND branch_id=? AND id=1", (self.ctx.org_id, b)):
                    self.db.execute("INSERT INTO registers (org_id, branch_id, id, name, active) VALUES (?,?,1,?,1)",
                                    (self.ctx.org_id, b, b))
            snap = {"calibration": [{"branch_id": "br2", "id": 1, "name": "a", "values": {"label_gap": 5}},
                                    {"branch_id": "br3", "id": 1, "name": "b", "values": {"label_gap": 6}}]}
            wrote = device_settings._write_carried_devices(self.db, self.ctx.org_id, snap, None)
        self.assertEqual([(d["branch_id"], d["id"], d["values"]["label_gap"]) for d in wrote],
                         [("br2", 1, 5), ("br3", 1, 6)])

    def test_the_log_names_only_the_registers_that_got_numbers(self):
        """Review of 0884b: an old-format file can carry a device whose values are empty. That device writes
        nothing (_write_calibration returns {}), and the audit named it anyway — carried: [1, 2] while device 2 got
        nothing. A record that says something happened that did not is the P2 itself in miniature."""
        with self.db.transaction():
            self.db.execute("INSERT INTO registers (org_id, branch_id, id, name, active, label_gap, label_shift,"
                            " label_rows, label_dpi, label_flip, label_variant) VALUES (?,?,?,?,1,7,0.5,2,203,0,'tear')",
                            (self.ctx.org_id, self.branch, 2, "Drawer 2"))
        out = self.tmp / device_settings.CARRY_FILE
        device_settings.carry_out(self.db, out)
        data = json.loads(out.read_text(encoding="utf-8"))
        second = [r for r in data["registers"] if r["id"] == 2][0]
        second["values"] = {}                       # an old-format entry with no numbers in it
        out.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        with self.db.transaction():
            self.db.execute("UPDATE registers SET label_gap=2, label_shift=0, label_rows=1, label_dpi=203,"
                            " label_flip=0, label_variant='current' WHERE branch_id=? AND org_id=?",
                            (self.branch, self.ctx.org_id))
        device_settings.carry_in(self.db, self.tmp, self.ctx.org_id, None)
        after = json.loads(self.db.one("SELECT after_json FROM audit_log WHERE action='settings.restore_devices'"
                                       " ORDER BY rowid DESC LIMIT 1")["after_json"])
        self.assertEqual(after["registers_carried"], [1])      # not [1, 2]: device 2 got nothing written
        row2 = self.db.one("SELECT label_gap FROM registers WHERE id=2 AND branch_id=? AND org_id=?",
                           (self.branch, self.ctx.org_id))
        self.assertEqual(row2["label_gap"], 2)                 # it keeps what it had; nothing was written to it

    def test_a_device_that_lands_nowhere_is_written_in_the_log(self):
        """A pharmacy carrying two tills onto a machine that has one must not read a clean success."""
        with self.db.transaction():
            self.db.execute("INSERT INTO registers (org_id, branch_id, id, name, active, label_gap, label_shift,"
                            " label_rows, label_dpi, label_flip, label_variant) VALUES (?,?,?,?,1,7,0.5,2,203,0,'tear')",
                            (self.ctx.org_id, self.branch, 2, "Drawer 2"))
        out = self.tmp / device_settings.CARRY_FILE
        device_settings.carry_out(self.db, out)
        with self.db.transaction():
            self.db.execute("DELETE FROM registers WHERE id=2 AND branch_id=? AND org_id=?",
                            (self.branch, self.ctx.org_id))
        device_settings.carry_in(self.db, self.tmp, self.ctx.org_id, None)
        row = self.db.one("SELECT after_json FROM audit_log WHERE action='settings.restore_devices'"
                          " ORDER BY rowid DESC LIMIT 1")
        after = json.loads(row["after_json"])
        self.assertEqual(after["registers_carried"], [1])
        self.assertEqual(after["registers_skipped"], [2])

    def test_a_renamed_till_still_carries_its_numbers(self):
        """The machine that starts after a clean start is not the machine that wrote the file: a new branch id and
        a register called «الجهاز الرئيسي». A pharmacy that named its till «تيل الكاشير» must still get its numbers
        — this machine has a single drawer, and the file's own device is the one being restored onto it."""
        with self.db.transaction():
            self.db.execute("UPDATE registers SET name=? WHERE org_id=? AND branch_id=? AND id=1",
                            ("تيل الكاشير", self.ctx.org_id, self.branch))
        out = self.tmp / device_settings.CARRY_FILE
        device_settings.carry_out(self.db, out)
        # the machine the clean start built: new branch id, one register, factory values
        other = "01a29999-0000-7000-8000-000000000001"
        with self.db.transaction():
            # 0050's branch_main_register trigger makes the new branch's one register, «الجهاز الرئيسي», at factory values
            self.db.execute("INSERT INTO branches (id, org_id, name) VALUES (?,?,?)", (other, self.ctx.org_id, "Shebin"))
            self.db.execute("DELETE FROM registers WHERE org_id=? AND branch_id=? AND id=1",
                            (self.ctx.org_id, self.branch))
        device_settings.carry_in(self.db, self.tmp, self.ctx.org_id, None)
        row = self.db.one("SELECT * FROM registers WHERE org_id=? AND branch_id=? AND id=1", (self.ctx.org_id, other))
        self.assertEqual(row["name"], "الجهاز الرئيسي")
        for k, v in CAL.items():
            self.assertEqual(row[k], v, k)
        self.assertEqual(device_settings.skipped_devices(self.tmp), [], "the file's only device landed nowhere")

    def test_the_screen_is_told_which_device_landed_nowhere(self):
        with self.db.transaction():
            self.db.execute("INSERT INTO registers (org_id, branch_id, id, name, active, label_gap, label_shift,"
                            " label_rows, label_dpi, label_flip, label_variant) VALUES (?,?,?,?,1,7,0.5,2,203,0,'tear')",
                            (self.ctx.org_id, self.branch, 2, "Drawer 2"))
        out = self.tmp / device_settings.CARRY_FILE
        device_settings.carry_out(self.db, out)
        with self.db.transaction():
            self.db.execute("DELETE FROM registers WHERE id=2 AND branch_id=? AND org_id=?",
                            (self.branch, self.ctx.org_id))
        device_settings.carry_in(self.db, self.tmp, self.ctx.org_id, None)
        self.assertEqual([d["name"] for d in device_settings.skipped_devices(self.tmp)], ["Drawer 2"])

    def test_a_machine_whose_only_till_has_its_own_name_is_not_poured_onto(self):
        """The narrow hole: a file moved by hand from one till to another, arriving at a machine that has a single
        register the pharmacy named («كاشير الوحيد»). "One register and no match" must NOT be enough — a chosen
        name is a device the pharmacy knows. The file's numbers land nowhere, and the screen says so."""
        with self.db.transaction():
            self.db.execute("UPDATE registers SET name=? WHERE org_id=? AND branch_id=? AND id=1",
                            ("تيل الكاشير", self.ctx.org_id, self.branch))
        out = self.tmp / device_settings.CARRY_FILE
        device_settings.carry_out(self.db, out)
        other = "01a29999-0000-7000-8000-000000000002"
        with self.db.transaction():
            self.db.execute("INSERT INTO branches (id, org_id, name) VALUES (?,?,?)", (other, self.ctx.org_id, "Shebin"))
            self.db.execute("UPDATE registers SET name=? WHERE org_id=? AND branch_id=? AND id=1",
                            ("كاشير الوحيد", self.ctx.org_id, other))
            self.db.execute("DELETE FROM registers WHERE org_id=? AND branch_id=? AND id=1",
                            (self.ctx.org_id, self.branch))
        device_settings.carry_in(self.db, self.tmp, self.ctx.org_id, None)
        row = self.db.one("SELECT * FROM registers WHERE org_id=? AND branch_id=? AND id=1", (self.ctx.org_id, other))
        self.assertIsNone(row["label_gap"], "another till's numbers were poured onto a named till")
        self.assertEqual([d["name"] for d in device_settings.skipped_devices(self.tmp)], ["تيل الكاشير"])

    def test_setting_the_labels_here_clears_the_line(self):
        """The line is about numbers that landed nowhere. Once the owner sets this machine's label numbers the
        matter is settled by hand, so the screen stops saying it — and a save that changes nothing does not hide it."""
        with self.db.transaction():
            self.db.execute("INSERT INTO registers (org_id, branch_id, id, name, active, label_gap) VALUES (?,?,?,?,1,7)",
                            (self.ctx.org_id, self.branch, 2, "تيل الكاشير"))
        out = self.tmp / device_settings.CARRY_FILE
        device_settings.carry_out(self.db, out)
        with self.db.transaction():
            self.db.execute("DELETE FROM registers WHERE org_id=? AND branch_id=? AND id=2", (self.ctx.org_id, self.branch))
        device_settings.carry_in(self.db, self.tmp, self.ctx.org_id, None)
        self.assertTrue(device_settings.skipped_devices(self.tmp))
        from app.printing import settings as rs
        with self.db.transaction():
            rs.save_calibration(self.db, self.ctx, {"label_gap": 3})          # the owner sets it by hand
        self.assertEqual(device_settings.skipped_devices(self.tmp), [])

    def test_the_printing_screen_payload_names_the_skipped_device(self):
        """The settings screen asks /api/print/printers what to draw; the skipped device is in that answer, so the
        screen can say it. A file on disk nobody reads would be the same silence as before."""
        from app.printing import service as printing_service
        with self.db.transaction():
            self.db.execute("INSERT INTO registers (org_id, branch_id, id, name, active, label_gap) VALUES (?,?,?,?,1,7)",
                            (self.ctx.org_id, self.branch, 2, "تيل الكاشير"))
        out = self.tmp / device_settings.CARRY_FILE
        device_settings.carry_out(self.db, out)
        with self.db.transaction():
            self.db.execute("DELETE FROM registers WHERE org_id=? AND branch_id=? AND id=2",
                            (self.ctx.org_id, self.branch))
        device_settings.carry_in(self.db, self.tmp, self.ctx.org_id, None)
        payload = printing_service.printers_payload(self.db, self.ctx)
        self.assertEqual([d["name"] for d in payload["calibration_skipped"]], ["تيل الكاشير"])

    def test_the_carry_folder_is_the_data_folder_not_the_database_folder(self):
        """PHARM_DB_PATH may point outside the data folder. The carry file is written to the data folder, so the
        screen must read it there — reading the database file's folder would hide the warning silently."""
        from dataclasses import replace as _replace
        out = self.tmp / device_settings.SKIPPED_FILE
        out.write_text('[{"id": 2, "name": "تيل الكاشير"}]', encoding="utf-8")
        db = _replace(self.s)                     # a copy of the settings is enough; only data_dir matters here
        with mock.patch("app.config.load", return_value=db):
            self.db.path = str(self.tmp / "elsewhere" / "pharmacy.db")
            self.assertEqual([d["name"] for d in device_settings.skipped_devices(device_settings.data_dir_for(self.db))],
                             ["تيل الكاشير"])

    def test_an_older_carry_file_without_a_register_still_applies(self):
        """A file written before this change has no `register`: it must apply exactly as it did, and the device
        keeps the program defaults rather than failing the clean start."""
        with self.db.transaction():                     # the new machine: its device at the program defaults
            self.db.execute("UPDATE registers SET label_gap=2, label_shift=0, label_rows=1, label_dpi=203,"
                            " label_flip=0, label_variant='current' WHERE id=1 AND branch_id=? AND org_id=?",
                            (self.branch, self.ctx.org_id))
        f = self.tmp / device_settings.CARRY_FILE
        f.write_text(json.dumps({"format": 1, "pharmacy": "x", "settings": {}, "channels": []}), encoding="utf-8")
        res = device_settings.carry_in(self.db, self.tmp, self.ctx.org_id, None)
        self.assertTrue(res["applied"], res)
        row = self.db.one("SELECT label_gap FROM registers WHERE id=1 AND branch_id=? AND org_id=?",
                          (self.branch, self.ctx.org_id))
        self.assertEqual(row["label_gap"], 2)
