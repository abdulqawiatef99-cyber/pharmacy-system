"""A zero public price on a purchase line stays refused (owner 15:39). Only the wording changed: it now talks about
the public price and the item card, not about the line cost."""
from datetime import date, timedelta
from pathlib import Path

from app.catalog import service as cat
from app.core.errors import Conflict, ValidationFailed
from app.purchasing import validation
from app.purchasing.service import Purchasing
from tests.test_api import APICase

EXPIRY = (date.today() + timedelta(days=700)).isoformat()
I18N = (Path(__file__).resolve().parents[1] / "app" / "web" / "i18n-en.js").read_text(encoding="utf-8")


class TestZeroPublicPriceWording(APICase):
    def setUp(self):
        super().setUp()
        self.http_login()
        self.purch = Purchasing(self.db, self.s)
        company = cat.create_supplier(self.db, self.ctx, name="Synthetic Company", supplier_type="company")
        self.inv = self.purch.create_manual(self.ctx, supplier_id=company)
        self.purch.add_line(self.ctx, self.inv, {"item_id": self.pan, "qty": 2, "public_price": 4000,
                                                 "discount_bp": 2500, "expiry_date": EXPIRY}, None)

    def approve(self):
        return self.purch.approve(self.ctx, self.inv, self.purch.get(self.ctx, self.inv)["invoice"]["version"])

    def test_a_zero_public_price_is_still_refused_and_says_why(self):
        with self.db.transaction():
            self.db.execute("UPDATE purchase_invoice_lines SET public_price=0 WHERE invoice_id=?", (self.inv,))
        before = cat.get_item(self.db, self.ctx, self.pan)["public_price"]
        with self.assertRaises(Conflict) as e:
            self.approve()
        self.assertEqual(e.exception.code, "has_blocking_issues")
        message = str(e.exception)
        self.assertEqual(message, validation.MESSAGES["zero_public_price"])
        self.assertIn("سعر الجمهور", message)
        self.assertIn("كارت الصنف", message)
        self.assertNotIn("كاش", message)
        self.assertNotIn("تكلفة", message)
        self.assertEqual(cat.get_item(self.db, self.ctx, self.pan)["public_price"], before)
        codes = [i.code for i in validation.blocking(self.purch.issues(
            self.ctx, self.purch.get(self.ctx, self.inv)["invoice"], self.purch.get(self.ctx, self.inv)["lines"]))]
        self.assertIn("zero_public_price", codes)

    def test_a_zero_cost_line_keeps_its_cost_wording(self):
        with self.db.transaction():
            self.db.execute("UPDATE purchase_invoice_lines SET unit_net_price=0, line_total=0 WHERE invoice_id=?",
                            (self.inv,))
        with self.assertRaises(Conflict) as e:
            self.approve()
        self.assertEqual(str(e.exception), validation.MESSAGES["positive_cost"])

    def test_the_english_translation_is_next_to_the_arabic(self):
        self.assertIn('"' + validation.MESSAGES["zero_public_price"] + '":', I18N)
        self.assertIn('"' + validation.MESSAGES["positive_cost"] + '":', I18N)

    def test_typing_zero_in_the_line_price_gives_the_same_sentence(self):
        line = self.purch.get(self.ctx, self.inv)["lines"][0]["id"]
        for typed in (0, "0", 0.0):
            with self.assertRaises(ValidationFailed) as e:
                self.purch.update_line(self.ctx, self.inv, line, {"public_price": typed}, None)
            self.assertEqual(str(e.exception), validation.MESSAGES["zero_public_price"], typed)
            self.assertEqual(e.exception.code, "zero_public_price")
        with self.assertRaises(ValidationFailed) as e:      # a new line typed at 0 too
            self.purch.add_line(self.ctx, self.inv, {"item_id": self.pan, "qty": 1, "public_price": 0,
                                                     "discount_bp": 2500, "expiry_date": EXPIRY}, None)
        self.assertEqual(str(e.exception), validation.MESSAGES["zero_public_price"])
        self.assertEqual(len(self.purch.get(self.ctx, self.inv)["lines"]), 1)
        self.assertEqual(self.purch.get(self.ctx, self.inv)["lines"][0]["public_price"], 4000)

    def test_every_other_bad_value_keeps_the_range_wording(self):
        line = self.purch.get(self.ctx, self.inv)["lines"][0]["id"]
        for bad in ("abc", 10 ** 19, 12.5):
            with self.assertRaises(ValidationFailed) as e:
                self.purch.update_line(self.ctx, self.inv, line, {"public_price": bad}, None)
            self.assertEqual(str(e.exception), validation.numeric_message("public_price"), bad)
        with self.assertRaises(ValidationFailed) as e:      # a negative has its own sentence, never the zero one nor the range one
            self.purch.update_line(self.ctx, self.inv, line, {"public_price": -5}, None)
        self.assertEqual(str(e.exception), cat.NEGATIVE_PRICE_REFUSED)
        # other numeric fields are not widened: a zero quantity keeps its own range message
        with self.assertRaises(ValidationFailed) as e:
            self.purch.update_line(self.ctx, self.inv, line, {"qty": 0}, None)
        self.assertEqual(str(e.exception), validation.numeric_message("qty"))
        with self.assertRaises(ValidationFailed) as e:
            self.purch.update_line(self.ctx, self.inv, line, {"unit_net_price": 0}, None)
        self.assertEqual(str(e.exception), validation.numeric_message("unit_net_price"))
