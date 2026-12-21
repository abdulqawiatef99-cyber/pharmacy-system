"""The receipt's words are the customer's, not the cashier's (daily review 21/12, part C).

The receipt page had its Arabic headings typed into the page builder, so a pharmacy selling the program to another
pharmacy printed an Arabic receipt for an English-speaking customer, and there was no way to change it without
editing the code. The words now follow a print setting of their own, `receipt_lang`, whose default is Arabic: an
untouched pharmacy prints exactly what it printed before this change, byte for byte, and that is what the first
test proves.
"""
import re
import secrets
from dataclasses import replace

from starlette.testclient import TestClient

from app import config
from app.api.app import create_app
from app.core import security
from app.catalog import service as cat
from app.purchasing.service import Purchasing
from tests.helpers import DBTestCase

H = {"X-Requested-With": "pharm"}


class TestReceiptLanguage(DBTestCase):
    def setUp(self):
        super().setUp()
        self.s = replace(config.load(), upload_dir=self.tmp / "up", anthropic_api_key=None,
                         data_dir=self.tmp, backup_dir=self.tmp / "backups")
        (self.tmp / "up").mkdir(exist_ok=True)
        (self.tmp / "backups").mkdir(exist_ok=True)
        self.app = create_app(self.db, self.s, Purchasing(self.db, self.s))
        self.c = TestClient(self.app)
        # a password generated for this throwaway database and thrown away with it: nothing real is in this file
        self.pw = "test-only-" + secrets.token_hex(10)
        with self.db.transaction():
            self.db.execute("UPDATE users SET password_hash=? WHERE username='owner'",
                            (security.hash_password(self.pw),))
        self.c.post("/api/auth/login", json={"username": "owner", "password": self.pw}, headers=H)
        self.c.post("/api/cash/open", json={"counts": {"10000": 5}}, headers=H)
        # a completed sale needs a drawer bound to this device, the way the counter has one
        self.c.post("/api/settings/registers", json={"name": "Drawer 1", "receipt_printer": "browser"}, headers=H)
        self.c.post("/api/settings/registers/bind", json={"register_id": 1}, headers=H)
        self.item = cat.create_item(self.db, self.ctx, {"name_en": "Service visit", "is_service": 1,
                                                        "public_price": 5000})

    def completed_sale(self):
        sale = self.c.post("/api/sales", json={}, headers=H).json()
        self.c.post(f"/api/sales/{sale['id']}/lines", json={"item_id": self.item, "packs": 1}, headers=H)
        total = self.c.get(f"/api/sales/{sale['id']}", headers=H).json()["total"]
        done = self.c.post(f"/api/sales/{sale['id']}/complete",
                           json={"payments": [{"method": "cash", "amount": total}], "paid_cash": total},
                           headers=H)
        self.assertEqual(done.status_code, 200, done.text)
        return sale["id"]

    def page(self, sale_id):
        r = self.c.get(f"/receipt/{sale_id}?w=64", headers=H)
        self.assertEqual(r.status_code, 200, r.text[:300])
        return r.text

    def test_an_untouched_pharmacy_prints_the_arabic_receipt_it_prints_today(self):
        cfg = self.c.get("/api/settings/receipt", headers=H).json()
        self.assertEqual(cfg["receipt_lang"], "ar")          # the default, before anyone touches the screen
        page = self.page(self.completed_sale())
        self.assertIn('<html lang="ar" dir="rtl">', page)
        for heading in ("المطلوب", "الإجمالي", "عدد الأصناف"):
            self.assertIn(heading, page)
        self.assertNotIn("Total due", page)
        # saving the setting as it already is changes nothing on the paper: the same sale, rendered again
        sale_id = self.completed_sale()
        first = self.page(sale_id)
        saved = self.c.put("/api/settings/receipt", json={"receipt_lang": "ar"}, headers=H)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(self.page(sale_id), first)

    def test_english_receipt_when_the_pharmacy_sets_it(self):
        saved = self.c.put("/api/settings/receipt", json={"receipt_lang": "en"}, headers=H)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["receipt_lang"], "en")
        page = self.page(self.completed_sale())
        self.assertIn('<html lang="en" dir="ltr">', page)
        for word in ("Total due", "Subtotal", "Items"):
            self.assertIn(word, page)
        self.assertNotIn("المطلوب", page)

    def test_a_language_the_program_does_not_print_is_refused(self):
        r = self.c.put("/api/settings/receipt", json={"receipt_lang": "fr"}, headers=H)
        self.assertGreaterEqual(r.status_code, 400)
        self.assertEqual((r.json().get("error") or {}).get("message"), "لغة الإيصال: عربي أو إنجليزي")
        en = self.c.put("/api/settings/receipt", json={"receipt_lang": "fr"}, headers={**H, "X-UI-Lang": "en"})
        self.assertEqual((en.json().get("error") or {}).get("message"), "The receipt language is Arabic or English")
        self.assertEqual(self.c.get("/api/settings/receipt", headers=H).json()["receipt_lang"], "ar")

    def test_an_english_sale_receipt_carries_no_arabic_of_the_programs_own(self):
        """The paper a patient takes home: on English, every word the program writes is English. What stays Arabic
        is only what the owner typed; here nothing, because the pharmacy name is English and the footer untouched."""
        with self.db.transaction():
            self.db.execute("UPDATE organizations SET name=? WHERE id=?", ("Test Pharmacy", self.ctx.org_id))
        self.c.put("/api/settings/receipt", json={"receipt_lang": "en"}, headers=H)
        page = self.page(self.completed_sale())
        body = page.split("<body", 1)[1]
        arabic = re.findall(r"[\u0600-\u06FF]+", body)
        self.assertEqual(arabic, [], f"Arabic left on the English receipt: {arabic}")
        self.assertIn("Thank you for your visit", body)

    def test_an_english_return_receipt_carries_no_arabic_of_the_programs_own(self):
        with self.db.transaction():
            self.db.execute("UPDATE organizations SET name=? WHERE id=?", ("Test Pharmacy", self.ctx.org_id))
        self.c.put("/api/settings/receipt", json={"receipt_lang": "en"}, headers=H)
        sale_id = self.completed_sale()
        sale = self.c.get(f"/api/sales/{sale_id}", headers=H).json()
        ret = self.c.post(f"/api/sales/{sale_id}/return",
                          json={"lines": {sale["lines"][0]["id"]: 1}, "refund_method": "cash", "reason": "test"},
                          headers=H)
        self.assertEqual(ret.status_code, 200, ret.text[:300])
        r = self.c.get(f"/return-receipt/{ret.json()['return_id']}?w=64", headers=H)
        self.assertEqual(r.status_code, 200, r.text[:300])
        arabic = re.findall(r"[\u0600-\u06FF]+", r.text.split("<body", 1)[1])
        self.assertEqual(arabic, [], f"Arabic left on the English return slip: {arabic}")

    def test_a_footer_the_owner_typed_prints_as_typed_in_english_too(self):
        """His own line is his own words: an Arabic footer he wrote stays Arabic on an English receipt, and it stays
        his even if he later types it back to the shipped default character for character."""
        self.c.put("/api/settings/receipt", json={"footer": "مع تحيات صيدلية عبد القوي"}, headers=H)
        self.c.put("/api/settings/receipt", json={"receipt_lang": "en"}, headers=H)
        page = self.page(self.completed_sale())
        self.assertIn("مع تحيات صيدلية عبد القوي", page)
        self.assertNotIn("Thank you for your visit", page)
        # typed back to the shipped sentence: still his, still printed
        self.c.put("/api/settings/receipt", json={"footer": "شكرًا لزيارتكم — ألف سلامة"}, headers=H)
        page = self.page(self.completed_sale())
        self.assertIn("شكرًا لزيارتكم — ألف سلامة", page)
        self.assertNotIn("Thank you for your visit", page)

    def test_saving_the_screen_without_touching_the_footer_keeps_it_following_the_language(self):
        """The printing screen sends the footer with every save; a save that leaves it alone must not claim it."""
        self.c.put("/api/settings/receipt", json={"receipt_lang": "en", "paper": 80}, headers=H)
        self.assertEqual(self.c.get("/api/settings/receipt", headers=H).json()["footer_own"], False)
        self.assertIn("Thank you for your visit", self.page(self.completed_sale()))

    def test_the_setting_is_on_the_printing_screen_beside_the_title(self):
        from pathlib import Path
        js = Path(__file__).resolve().parent.parent.joinpath("app/web/app.js").read_text()
        self.assertIn('name="receipt_lang"', js)
        # the screen sends it with the rest of the appearance fields, or the choice never reaches the server
        self.assertIn('"receipt_lang"', js.split("const appearanceFields")[1].split(";")[0])
