"""Release 38: a restore of the printer settings (and a clean start carrying them) dropped six of the owner's
receipt settings on the way in.

`_clean_receipt` in app/core/device_settings.py copies the receipt settings of an older copy field by field
through the same checks the settings screen uses, and keeps only the fields it has a check for. `receipt_lang`
(the language of the customer's copy, جزء ج 21/12) and `footer_own` (whether the last line is the owner's own
words) had no check, so they were skipped in silence: the receipt went back to Arabic and the program's own
footer replaced the line he wrote.

The same file also proves the filter still filters: a value that fails its check is dropped and named, and a key
this version does not know is never carried. Synthetic data only.
"""
import json
import unittest
from dataclasses import replace

from starlette.testclient import TestClient

from app import config
from app.api.app import create_app
from app.core import device_settings as dvs
from app.db import Database
from app.printing import settings as rs
from app.purchasing.service import Purchasing
from tests.helpers import DBTestCase, OWNER_PW
from tests.test_u4_device_settings import H, make_old


class TheTwoFieldsSurviveTheClean(unittest.TestCase):
    """No database: `_clean_receipt` is pure."""

    def test_the_receipt_language_and_the_owners_footer_flag_come_back(self):
        raw = json.dumps({"receipt_lang": "en", "footer_own": True, "footer": "خط الصيدلية بتاعنا"})
        out, dropped = dvs._clean_receipt(raw)
        self.assertEqual(dropped, [])
        got = json.loads(out)
        self.assertEqual(got["receipt_lang"], "en")
        self.assertIs(got["footer_own"], True)
        self.assertEqual(got["footer"], "خط الصيدلية بتاعنا")

    def test_a_receipt_language_of_arabic_comes_back_too(self):
        out, dropped = dvs._clean_receipt(json.dumps({"receipt_lang": "ar", "footer_own": False}))
        self.assertEqual(dropped, [])
        self.assertEqual(json.loads(out), {"receipt_lang": "ar", "footer_own": False})

    def test_a_record_written_before_the_flag_existed_keeps_its_unknown(self):
        """`footer_own: null` means «this copy predates the flag»: get() reads that as not known and works the
        answer out from the footer itself. Turning it into False here would claim the words are the program's."""
        out, dropped = dvs._clean_receipt(json.dumps({"footer": "خط الصيدلية بتاعنا", "footer_own": None}))
        self.assertEqual(dropped, [])
        self.assertIsNone(json.loads(out)["footer_own"])

    def test_the_template_and_the_three_receipt_lines_come_back(self):
        raw = json.dumps({"template": "compact", "show_item_discount": False, "show_invoice_discount": False,
                          "show_rounding": True})
        out, dropped = dvs._clean_receipt(raw)
        self.assertEqual(dropped, [])
        self.assertEqual(json.loads(out), {"template": "compact", "show_item_discount": False,
                                           "show_invoice_discount": False, "show_rounding": True})

    def test_every_template_the_screen_offers_comes_back(self):
        from app.printing.escpos import RECEIPT_TEMPLATES
        for t in RECEIPT_TEMPLATES:
            out, dropped = dvs._clean_receipt(json.dumps({"template": t}))
            self.assertEqual((json.loads(out)["template"], dropped), (t, []), t)

    def test_a_template_the_screen_cannot_offer_is_dropped_and_named(self):
        out, dropped = dvs._clean_receipt(json.dumps({"template": "fancy"}))
        self.assertEqual(dropped, ["template"])
        self.assertNotIn("template", json.loads(out))

    def test_a_receipt_line_that_is_not_a_boolean_is_dropped_not_coerced(self):
        for value in ("no", 0, 1, None, [], "false"):
            out, dropped = dvs._clean_receipt(json.dumps({"show_item_discount": value}))
            self.assertEqual(dropped, ["show_item_discount"], repr(value))
            self.assertNotIn("show_item_discount", json.loads(out), repr(value))

    def test_the_filter_still_drops_what_it_does_not_accept(self):
        raw = json.dumps({"receipt_lang": "fr", "footer_own": "yes", "receipt_target": "C:\\Windows\\evil.txt",
                          "paper": 999, "show_cashier": "yes", "made_up_field": 1, "template": "fancy",
                          "show_invoice_discount": "yes", "show_rounding": 1})
        out, dropped = dvs._clean_receipt(raw)
        got = json.loads(out)
        self.assertEqual(sorted(dropped), ["footer_own", "paper", "receipt_lang", "receipt_target",
                                           "show_cashier", "show_invoice_discount", "show_rounding", "template"])
        for k in ("receipt_lang", "footer_own", "receipt_target", "paper", "show_cashier", "template",
                  "show_invoice_discount", "show_rounding"):
            self.assertNotIn(k, got, k)
        self.assertNotIn("made_up_field", got)


class TheRestorePathKeepsThem(DBTestCase):
    """The whole way the owner takes: an older copy of the data, the restore, then the receipt settings he reads."""

    def setUp(self):
        super().setUp()
        self.home = self.tmp / "home"
        self.data = self.home / "data"
        self.data.mkdir(parents=True)
        self.s = replace(config.load(), upload_dir=self.tmp / "up", anthropic_api_key=None, data_dir=self.data,
                         backup_dir=self.home / "backups")

    def _old_copy_with(self, **receipt):
        db_path = make_old(self.home)
        old = Database(db_path)
        try:
            org = old.one("SELECT id FROM organizations")["id"]
            row = old.one("SELECT value FROM org_settings WHERE org_id=? AND key='receipt'", (org,))
            cfg = json.loads(row["value"])
            cfg.update(receipt)
            with old.transaction():
                old.execute("UPDATE org_settings SET value=? WHERE org_id=? AND key='receipt'",
                            (json.dumps(cfg, ensure_ascii=False), org))
        finally:
            old.close()

    def _restore(self):
        c = TestClient(create_app(self.db, self.s, Purchasing(self.db, self.s)))
        c.post("/api/auth/login", json={"username": "owner", "password": OWNER_PW}, headers=H)
        src = c.get("/api/settings/device-restore/sources").json()["sources"]
        r = c.post("/api/settings/device-restore/apply", json={"source": src[0]["id"], "groups": ["printing"]},
                   headers={**H, "Idempotency-Key": "k1"})
        self.assertEqual(r.status_code, 200, r.text)
        return c

    def test_the_language_and_the_owners_footer_come_back_with_the_printing_settings(self):
        self._old_copy_with(receipt_lang="en", footer_own=True, footer="خط الصيدلية بتاعنا")
        c = self._restore()
        cfg = c.get("/api/settings/receipt").json()
        self.assertEqual(cfg["receipt_lang"], "en")
        self.assertIs(cfg["footer_own"], True)
        self.assertEqual(cfg["footer"], "خط الصيدلية بتاعنا")
        # what the counter prints: his own line on the English copy, not the program's sentence
        self.assertEqual(rs.footer_for(cfg, "en"), "خط الصيدلية بتاعنا")

    def test_an_english_receipt_from_before_the_flag_still_keeps_the_owners_footer(self):
        self._old_copy_with(receipt_lang="en", footer="خط الصيدلية بتاعنا")
        c = self._restore()
        cfg = c.get("/api/settings/receipt").json()
        self.assertEqual(cfg["receipt_lang"], "en")
        self.assertIsNone(cfg["footer_own"])                  # still unknown, as the old copy had it
        self.assertEqual(rs.footer_for(cfg, "en"), "خط الصيدلية بتاعنا")

    def test_all_six_come_back_and_the_receipt_prints_with_them(self):
        """One restore, the six settings, and the paper the printer gets: the compact template, no discount lines,
        the rounding line, the customer's copy in English and the owner's own footer."""
        from app.printing import escpos
        from tests.test_ux26_receipt_options import SALE
        self._old_copy_with(receipt_lang="en", footer_own=True, footer="خط الصيدلية بتاعنا", template="compact",
                            show_item_discount=False, show_invoice_discount=False, show_rounding=True)
        c = self._restore()
        cfg = c.get("/api/settings/receipt").json()
        self.assertEqual(cfg["template"], "compact")
        self.assertIs(cfg["show_item_discount"], False)
        self.assertIs(cfg["show_invoice_discount"], False)
        self.assertIs(cfg["show_rounding"], True)
        self.assertEqual(cfg["receipt_lang"], "en")
        self.assertIs(cfg["footer_own"], True)

        sale = {**SALE, "rounding": 250}
        rows = escpos.receipt_lines("صيدلية", sale, "اليوم", {**rs.get(self.db, self.ctx.org_id),
                                                              "receipt_lang": cfg["receipt_lang"]})
        money = {r[1]: r[2] for r in rows if r[0] in ("row", "total")}
        self.assertIn("Total due", money)                      # the customer's copy is in English again
        self.assertNotIn("Item discount", money)               # show_item_discount False
        self.assertNotIn("Invoice discount", money)            # show_invoice_discount False
        self.assertIn("Rounding", money)                       # show_rounding True
        self.assertFalse(any(r[0] == "detail" and r[1].startswith("Discount") for r in rows),  # template compact
                         "the compact template does not print the per-line discount")
        self.assertEqual(rs.footer_for(cfg, "en"), "خط الصيدلية بتاعنا")

    def test_a_receipt_language_the_program_does_not_know_never_lands(self):
        self._old_copy_with(receipt_lang="fr")
        c = self._restore()
        cfg = c.get("/api/settings/receipt").json()
        self.assertEqual(cfg["receipt_lang"], "ar")            # the default, not the unusable value


if __name__ == "__main__":
    unittest.main()
