"""The reviewer's three findings on slice two, each as a test that is red on the tree before the fix.

1. The drawer's «other» branch refused the note but sent the person to «السبب», which is a dropdown.
2. The items sentence said "no item is chosen" while the person had chosen items and all were skipped.
3. The checkout's device sentence existed in English and reached the till in Arabic, because it rides a
   200 body and the refusal hook only translates refusals.
"""
import unittest
from decimal import Decimal
from unittest import mock

from app.catalog import service as cat
from app.core.errors import ValidationFailed
from app.core.messages import MESSAGES
from app.inventory import service as inv
from app.printing import labels as lb
from app.printing import service as printing
from app.printing import settings as print_settings
from app.core import accounts
from app.sales.cash import CashDrawer
from tests.helpers import DBTestCase
from tests.test_api import APICase, H


class DrawerFields(DBTestCase):
    """In the F8 dialog «السبب» is a dropdown (فكة / مراجعة النقدية / أخرى) and the letters go in «التوضيح»."""

    def setUp(self):
        super().setUp()
        print_settings.save(self.db, self.ctx, {"label_lang": "tspl", "label_target": "win:FAKE-80"})
        CashDrawer(self.db).open(self.ctx, 0)

    def said(self, **kw):
        with self.assertRaises(ValidationFailed) as e:
            printing.open_drawer(self.db, self.ctx, **kw)
        return str(e.exception)

    def test_the_other_branch_names_the_field_the_letters_go_in(self):
        said = self.said(reason="other", note="ab")
        self.assertIn("التوضيح", said)                       # the field the letters go in
        self.assertNotEqual(said, MESSAGES["print.drawer_reason_required"]["ar"])
        self.assertEqual(said, MESSAGES["print.drawer_note_required"]["ar"])

    def test_the_free_text_branch_still_names_the_reason_field(self):
        said = self.said(reason="ab")
        self.assertEqual(said, MESSAGES["print.drawer_reason_required"]["ar"])
        self.assertIn("السبب", said)

    def test_a_note_that_is_long_enough_is_accepted(self):
        with mock.patch.object(printing.escpos, "send"):
            out = printing.open_drawer(self.db, self.ctx, "other", note="تسليم", target="win:FAKE-80")
        self.assertEqual(out, {"ok": True, "sent": True})
        row = self.db.one("SELECT after_json FROM audit_log WHERE action='cash.drawer_open' "
                          "ORDER BY id DESC LIMIT 1")
        self.assertIn("تسليم", row["after_json"])

    def test_both_sentences_exist_in_english(self):
        for key in ("print.drawer_note_required", "print.drawer_reason_required"):
            self.assertTrue(MESSAGES[key]["en"].strip(), key)


class ItemsSentence(DBTestCase):
    """An empty list never reaches this sentence; a chosen list that ends up empty always does."""

    def setUp(self):
        super().setUp()
        self.item = cat.create_item(self.db, self.ctx, {"name_en": "Panadol 500mg 24 tab", "public_price": 4000})
        print_settings.save(self.db, self.ctx, {"label_lang": "tspl", "label_target": "win:FAKE-80"})

    def test_an_empty_list_is_refused_before_this_one(self):
        with self.assertRaises(ValidationFailed) as e:
            printing.print_labels(self.db, self.ctx, [], target="win:FAKE-80")
        said = str(e.exception)
        self.assertNotIn("العدد", said)                      # no count field on that screen
        self.assertEqual(said, MESSAGES["print.labels_no_items"]["ar"])

    def test_a_chosen_item_that_is_skipped_says_it_cannot_be_printed(self):
        # A hidden item is skipped for the cashier at the till (the owner may still print it), so this is
        # the real reachable case: the list is not empty, and every item in it was dropped.
        accounts.add_user(self.db, self.ctx, username="cash1", full_name="c",
                          password="Cashier-Pass-2026", role_code="assistant")
        cctx = self.login("cash1", "Cashier-Pass-2026")
        with self.db.transaction():
            self.db.execute("UPDATE items SET hidden=1 WHERE id=?", (self.item,))
        with self.assertRaises(ValidationFailed) as e:
            printing.print_labels(self.db, cctx, [(self.item, 1)], target="win:FAKE-80")
        said = str(e.exception)
        self.assertIn("اخترتها", said)                      # the person did choose
        self.assertNotIn("لم تختر", said)                   # and is not told they chose nothing
        self.assertEqual(said, MESSAGES["print.items_required"]["ar"])
        self.assertIn("cannot", MESSAGES["print.items_required"]["en"])


class LabelsKeepTheirOwnSentence(DBTestCase):
    """The label driver explains the size and the printer; a generic sentence cannot. Machine text is replaced."""

    def setUp(self):
        super().setUp()
        self.item = cat.create_item(self.db, self.ctx, {"name_en": "Panadol 500mg 24 tab", "public_price": 4000})
        print_settings.save(self.db, self.ctx, {"label_lang": "tspl", "label_target": "win:FAKE-80"})

    def said(self, text):
        from PIL import Image
        one = Image.new("1", (10, 10), 1)
        with mock.patch("app.printing.labels.render_label", return_value=(one, set())), \
                mock.patch.object(printing.escpos, "send", side_effect=printing.escpos.PrinterError(text)):
            with self.assertRaises(printing.PrintFailed) as e:
                printing.print_labels(self.db, self.ctx, [(self.item, 1)], target="win:FAKE-80")
        return str(e.exception)

    def test_a_driver_sentence_that_explains_the_problem_keeps_its_words(self):
        driver = ("مقاس الورق في تعريف الطابعة في ويندوز 210 × 297 مم، وهذا ليس مقاس ملصق. "
                  "اضبط مقاس الملصق من «تفضيلات الطباعة» للطابعة في ويندوز")
        self.assertEqual(self.said(driver), driver)

    def test_machine_text_never_reaches_the_screen(self):
        said = self.said("WINSPOOL 0x0000007B boom-2460")
        self.assertEqual(said, MESSAGES["print.labels_failed"]["ar"])
        self.assertNotIn("WINSPOOL", said)


class CheckoutWords(APICase):
    """The device feedback is a 200 body: it needs the same translation the refusals get."""

    def setUp(self):
        super().setUp()
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=self.pan, qty_delta=6, movement_type="opening",
                              unit_cost=Decimal("15"))
        self.http_login()
        self.assertEqual(self.c.post("/api/cash/open", headers=H, json={"opening_cash": 0}).status_code, 201)

    def sale(self):
        s = self.c.post("/api/sales", headers=H, json={}).json()
        return self.c.post(f"/api/sales/{s['id']}/lines", headers=H, json={"item_id": self.pan, "packs": 1}).json()

    def failure(self):
        return {"receipt": "failed", "drawer": "failed", "message": MESSAGES["print.receipt_failed"]["ar"]}

    def test_the_till_reads_english_on_an_english_screen(self):
        s = self.sale()
        with mock.patch("app.printing.service.checkout_devices", return_value=self.failure()):
            r = self.c.post(f"/api/sales/{s['id']}/complete", headers={**H, "X-UI-Lang": "en"},
                            json={"paid_cash": 4000, "version": s["version"]})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["devices"]["message"], MESSAGES["print.receipt_failed"]["en"])

    def test_the_arabic_screen_keeps_the_arabic_sentence(self):
        s = self.sale()
        with mock.patch("app.printing.service.checkout_devices", return_value=self.failure()):
            r = self.c.post(f"/api/sales/{s['id']}/complete", headers={**H, "X-UI-Lang": "ar"},
                            json={"paid_cash": 4000, "version": s["version"]})
        self.assertEqual(r.json()["devices"]["message"], MESSAGES["print.receipt_failed"]["ar"])

    def test_the_deferred_feedback_is_translated_too(self):
        s = self.sale()
        with mock.patch("app.printing.service.checkout_devices", return_value=self.failure()):
            r = self.c.post(f"/api/sales/{s['id']}/complete", headers={**H, "X-UI-Lang": "en"},
                            json={"paid_cash": 4000, "version": s["version"], "defer_devices": True})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertTrue(r.json().get("devices_pending"), r.text)
            d = self.c.get(f"/api/sales/{s['id']}/devices", headers={**H, "X-UI-Lang": "en"})
        self.assertEqual(d.status_code, 200, d.text)
        self.assertEqual(d.json()["devices"]["message"], MESSAGES["print.receipt_failed"]["en"])

    def test_a_message_the_dictionary_does_not_own_is_left_alone(self):
        s = self.sale()
        with mock.patch("app.printing.service.checkout_devices",
                        return_value={"receipt": "unknown", "drawer": "unknown", "message": None}):
            r = self.c.post(f"/api/sales/{s['id']}/complete", headers={**H, "X-UI-Lang": "en"},
                            json={"paid_cash": 4000, "version": s["version"]})
        self.assertIsNone(r.json()["devices"]["message"])


if __name__ == "__main__":
    unittest.main()
