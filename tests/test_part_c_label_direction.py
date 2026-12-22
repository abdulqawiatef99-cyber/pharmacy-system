"""A label's name runs the way its own words run (daily review 21/12, part C).

The name line on a barcode label was forced `direction: ltr`. On a 38 × 25 mm label an Arabic name is longer than
the paper, so the browser ellipsised it — and on a line declared left-to-right it dropped the beginning, not the
end. The label printed «٢٠ قرص فوار سريع الذوبان» with the drug name and strength gone: the pharmacist reads the
box and has to guess which one it is.

The line now carries the direction of its own text, so the ellipsis falls at the end and the beginning — the name —
survives. Measured in Chrome at the real 38 × 25 mm size before and after.
"""
import secrets
from dataclasses import replace

from starlette.testclient import TestClient

from app import config
from app.api.app import create_app
from app.catalog import service as cat
from app.core import security
from app.purchasing.service import Purchasing
from tests.helpers import DBTestCase

H = {"X-Requested-With": "pharm"}


class TestLabelNameDirection(DBTestCase):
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

    def item(self, name_ar, name_en, code):
        return cat.create_item(self.db, self.ctx, {"name_ar": name_ar, "name_en": name_en, "code": code,
                                                   "pack_size": 2, "public_price": 9500})

    def label_page(self, item_id, lang="ar"):
        self.c.put("/api/settings/receipt", json={"label_text_lang": lang}, headers=H)
        r = self.c.get(f"/labels?items={item_id}:1", headers=H)
        self.assertEqual(r.status_code, 200, r.text[:300])
        return r.text

    def test_an_arabic_name_asks_for_a_right_to_left_line(self):
        i = self.item("كتافلام ٥٠ مجم ٢٠ قرص فوار", "Cataflam 50mg 20 tab", "CATA1")
        page = self.label_page(i)
        self.assertIn('class="n" dir="rtl"', page)
        self.assertIn("كتافلام", page)

    def test_an_english_name_stays_left_to_right(self):
        i = self.item("", "Cataflam 50mg 20 tab", "CATA2")
        page = self.label_page(i, lang="en")
        self.assertIn('class="n" dir="ltr"', page)

    def test_the_style_sheet_lets_the_line_follow_its_direction(self):
        from pathlib import Path
        css = (Path(__file__).resolve().parent.parent / "app" / "web" / "labels.css").read_text(encoding="utf-8")
        self.assertIn('.lb .n[dir="rtl"] { direction: rtl; }', css)
