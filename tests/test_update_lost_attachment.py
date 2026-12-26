"""The picture of one old invoice was gone from the PC, and no update could be put on it: the backup before the update was refused, the program
closed, came back as it was, and said nothing (26/12/2026). The daily backup goes on in that case and names the file, and now this one does too.
Anything else that is wrong in that backup still stops the update, and he is told why. Synthetic data."""
import os
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

import release_bootstrap as releases
from app.core import backup, smart_update as su
from app.core.updater import UpdateError
from app.purchasing.service import Purchasing
from tests.fixtures.make_invoices import excel_invoice
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase


class Case(APICase):
    def setUp(self):
        super().setUp()
        self.s = replace(self.s, db_path=Path(self.db.path))
        self.home, self.bk = su.home_of(self.s.data_dir), self.tmp / "backups"
        self.files = [self.uploaded(self.ctx, n) for n in ("first invoice.xlsx", "second invoice.xlsx")]

    def uploaded(self, ctx, name):
        """An invoice's own file, as it was uploaded: where it stands on the disk."""
        iid = Purchasing(self.db, self.s).import_file(ctx, excel_invoice([(name, 10, 0, 40, 20, 32, 320, "P1", "05/2030", None)], invoice_no=name[:12]), name)
        return Path(self.db.one("SELECT f.storage_path FROM source_files f JOIN purchase_invoices p ON p.source_file_id=f.id WHERE p.id=?", (iid,))[0])

    def lost(self, org=None):
        return su.lost_files(self.s.data_dir, org or self.ctx.org_id)

    def apply(self, needs_db=False):
        """The update as the launcher asks for it, up to where the new code would be chosen."""
        releases.atomic_json(self.home / "prepared.json", {"release": "r1", "needs_db": needs_db})
        with mock.patch.object(su, "_verify_prepared", lambda *a: self.s.data_dir), mock.patch.object(su, "_select") as select:
            su.apply_prepared(self.s, self.s.data_dir, "r1", self.bk)
        return select.call_count


class TestALostAttachment(Case):
    def test_the_backup_is_kept_and_the_file_named(self):
        self.files[0].unlink()
        out = su._verified_backup(self.db, self.s, self.bk)
        self.assertTrue(out.is_file())
        self.assertEqual(self.lost(), ["first invoice.xlsx"])
        self.assertEqual(backup.verify_archive(out)["counts"], backup._counts(self.db))              # every row of the pharmacy is in it
        self.files[1].write_bytes(b"another file under its name")
        su._verified_backup(self.db, self.s, self.bk)
        self.assertEqual(sorted(self.lost()), ["first invoice.xlsx", "second invoice.xlsx"])

    def test_a_backup_that_holds_them_all_says_nothing(self):
        kept = self.files[0].read_bytes()
        self.files[0].unlink()
        su._verified_backup(self.db, self.s, self.bk)
        self.files[0].write_bytes(kept)
        su._verified_backup(self.db, self.s, self.bk)
        self.assertEqual((self.lost(), su.lost_files(self.tmp / "nowhere", self.ctx.org_id)), ([], []))

    def test_a_pharmacy_reads_its_own_names_alone(self):
        org, other = self.second_tenant()
        self.uploaded(other, "the other's.xlsx").unlink()
        su._verified_backup(self.db, self.s, self.bk)
        self.assertEqual((self.lost(), self.lost(org["org_id"] if isinstance(org, dict) else other.org_id)), ([], ["the other's.xlsx"]))

    def test_the_update_goes_on(self):
        self.files[0].unlink()
        self.assertEqual(self.apply(), 1)
        self.assertEqual((su.last_refusal(self.s.data_dir), self.lost()), ({}, ["first invoice.xlsx"]))
        self.http_login()
        with mock.patch.dict(os.environ, {"PHARM_TEST_OFFLINE_UPDATE": "1"}):
            self.assertEqual(self.c.get("/api/system/update").json()["backup_lost"], ["first invoice.xlsx"])


class TestAnythingElseStopsIt(Case):
    def test_with_a_lost_file_beside_it_or_without(self):
        real = backup.verify_archive
        for lost in (False, True):
            if lost:
                self.files[0].unlink()
            for problem in ("record counts differ from the manifest", "database checksum does not match the manifest", "sqlite integrity_check: malformed",
                            "duplicate members in backup archive", "corrupt member in zip: pharmacy.db.xz", "e-stock archive unreadable: LZMAError"):
                with mock.patch.object(backup, "verify_archive", lambda p, bad=problem: {**(i := real(p)), "problems": [*i["problems"], bad]}):
                    with self.assertRaises(UpdateError, msg=(problem, lost)):
                        self.apply()

    def test_a_database_that_is_broken_makes_no_backup(self):
        self.db.conn.execute("PRAGMA foreign_keys=OFF")
        self.db.conn.execute("UPDATE items SET org_id='nobody'")
        self.db.conn.execute("PRAGMA foreign_keys=ON")
        with self.assertRaises(RuntimeError):
            self.apply()
        said = su.last_refusal(self.s.data_dir)
        self.assertEqual((said["stopped"], said["release"], said["reason"]), (True, "r1", "سبب فني، التفاصيل في update-log.jsonl"))

    def test_he_is_told_why_until_he_asks_again(self):
        releases.atomic_json(self.home / "apply-request.json", {"release": "r1", "when": "now"})
        with mock.patch.object(backup, "verify_archive", return_value={"problems": ["record counts differ from the manifest"]}):
            with self.assertRaises(UpdateError):
                self.apply()
        self.assertEqual(su.pending_request(self.s.data_dir), {})
        said = su.last_refusal(self.s.data_dir)
        self.assertTrue(said["stopped"] and "فشلت في التحقق" in said["reason"], said)
        su.request(self.s.data_dir, "now", "owner")
        self.assertEqual(su.last_refusal(self.s.data_dir), {})


SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, shot] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async () => { const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); });
  await p.setViewportSize({ width: 1366, height: 768 });
  await p.goto('about:blank'); await p.goto(base + '/#/system'); await p.waitForSelector('#sysBox .totals');
  const said = await p.locator('#sysBox p.badge').allInnerTexts();
  if (shot) { await p.locator('#sysBox').scrollIntoViewIfNeeded(); await p.screenshot({ path: shot + '-system.png' }); }
  console.log(JSON.stringify(said.map((t) => t.replace(/\s+/g, ' ').trim())));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestOnTheUpdateScreen(Case):
    def test_both_are_read_there(self):
        self.files[0].unlink()
        self.apply()
        with mock.patch.object(backup, "verify_archive", return_value={"problems": ["record counts differ from the manifest"]}):
            with self.assertRaises(UpdateError):
                self.apply()
        with mock.patch.dict(os.environ, {"PHARM_TEST_OFFLINE_UPDATE": "1"}):
            said = run_node(self, SCRIPT, "owner", OWNER_PW, os.environ.get("PHARM_SHOTS", ""))
        self.assertTrue(any("التحديث وقف قبل ما يغيّر أي شيء" in t and "فشلت في التحقق" in t for t in said), said)
        self.assertTrue(any("فيها كل البيانات" in t and t.endswith("first invoice.xlsx") for t in said), said)


if __name__ == "__main__":
    unittest.main()
