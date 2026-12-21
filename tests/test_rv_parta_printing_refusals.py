"""The printer settings and logo refusals: keys, the screen named, English for an English screen.

Every refusal below is raised by app/printing/settings.py or app/printing/logo.py on the receipt settings
screen. They used to be Arabic typed into the raise, so an English screen got Arabic and nobody could tell
which field was wrong. Each one is a key now, naming the field and «شاشة إعدادات الطباعة».
"""
import base64
import io
import re

from PIL import Image

from tests.test_api import APICase, H

SCREEN = "شكل الإيصال"


def _png(size=(40, 20), colour=0):
    out = io.BytesIO()
    Image.new("L", size, colour).save(out, "PNG")
    return "data:image/png;base64," + base64.b64encode(out.getvalue()).decode()


# payload, the Arabic sentence's opening words, the English sentence's opening words
CASES = [
    ({"label_barcode_source": "bogus"}, "الباركود على الملصق غير معروف", "Barcode on the label is not known"),
    ({"label_shift": 99}, "تحريك الطباعة خارج المدى", "Move the print up/down is out of range"),
    ({"label_variant": "bogus"}, "طريقة إرسال الملصق غير معروفة", "Label send method is not known"),
    ({"label_a4": "99x99"}, "شبكة ورق A4 غير صحيحة", "A4 sheet grid is not valid"),
    ({"label_rows": 9}, "عدد الملصقات في صفحة ويندوز غير صحيح", "Labels per Windows page is not valid"),
    ({"label_flip": "yes"}, "«اقلب الملصق (إذا طُبع مقلوبًا)» غير محدد", "is not set: tick it"),
    ({"label_target": "/etc/passwd"}, "مكان الطابعة غير صحيح", "Printer location is not valid"),
    ({"label_lang": "driver", "label_target": "tcp:192.168.1.50:9100"},
     "عن طريق تعريف الطابعة في ويندوز يحتاج طابعة ويندوز", "needs a Windows printer"),
    ({"paper": 100}, "مقاس ورق الإيصال غير صحيح", "Receipt paper width is not valid"),
    ({"template": "bogus"}, "قالب الإيصال غير معروف", "Receipt template is not known"),
    ({"names": "bogus"}, "أسماء الأصناف غير صحيحة", "Item names is not valid"),
    ({"label_fields": {"bogus": True}}, "حقول الملصق غير صحيحة", "Label fields are not valid"),
    ({"label_text_lang": "fr"}, "لغة بيانات الملصق غير صحيحة", "Label text language is not valid"),
    ({"label_lang": "bogus"}, "نوع طابعة الملصقات غير معروف", "Label printer type is not known"),
    ({"label_dpi": 600}, "دقة الطابعة غير صحيحة", "Printer resolution is not valid"),
    ({"label_gap": 50}, "المسافة بين الملصقات غير صحيحة", "Gap between labels is not valid"),
    ({"auto_receipt_min": -1}, "«من مبلغ (ج)» غير صحيح", "«From amount (EGP)» is not valid"),
    ({"drawer_timing": "bogus"}, "توقيت فتح الدرج مع الإيصال غير صحيح", "When the drawer opens with the receipt is not valid"),
    ({"time_format": "13"}, "شكل الوقت غير صحيح", "Time format is not valid"),
    ({"copies": 9}, "عدد النسخ غير صحيح", "Copies is not valid"),
    ({"lines": "not a list"}, "سطور الإيصال غير صحيحة", "Receipt lines are not valid"),
    ({"logo": "data:image/png;base64,***"}, "صورة اللوجو غير صحيحة", "Logo picture is not valid"),
    ({"logo": "data:image/png;base64," + base64.b64encode(b"not an image" * 20).decode()},
     "تعذر قراءة صورة اللوجو", "Logo picture could not be read"),
    ({"logo": _png(colour=255)}, "صورة اللوجو فارغة", "Logo picture is blank"),
    ({"logo": _png(size=(5000, 5000))}, "أبعاد صورة اللوجو كبيرة جدًا", "Logo picture dimensions are too big"),
    ({"logo": "data:image/png;base64," + base64.b64encode(b"0" * 190_000).decode()},
     "صورة اللوجو كبيرة", "Logo picture is too large"),
]


class TestThePrinterSettingsRefusals(APICase):
    def setUp(self):
        super().setUp()
        self.http_login()

    def _refusal(self, payload, lang=None):
        headers = {**H, "X-UI-Lang": "en"} if lang == "en" else H
        r = self.c.put("/api/settings/receipt", json=payload, headers=headers)
        self.assertEqual(r.status_code, 422, r.text)
        return r.json()["error"]["message"]

    def test_each_one_is_arabic_and_names_the_settings_screen(self):
        for payload, arabic, _ in CASES:
            message = self._refusal(payload)
            self.assertIn(arabic, message, f"{payload}: {message}")
            self.assertIn(SCREEN, message, f"the screen is not named: {payload}: {message}")

    def test_an_english_screen_gets_english_for_every_one(self):
        for payload, _, english in CASES:
            message = self._refusal(payload, "en")
            self.assertNotRegex(message, r"[\u0600-\u06FF]", f"{payload}: {message}")
            self.assertIn(english, message, f"{payload}: {message}")

    def test_no_placeholder_reaches_the_screen(self):
        for payload, _, _ in CASES:
            for lang in (None, "en"):
                message = self._refusal(payload, lang)
                self.assertNotIn("{", message, f"an unfilled placeholder reached the screen: {payload}: {message}")

    def test_the_numbers_and_names_that_matter_are_filled(self):
        self.assertIn("10 مم", self._refusal({"label_shift": 99}))                 # labels.SHIFT_MM
        self.assertIn("win:POS-80C", self._refusal({"receipt_target": "/etc/passwd"}))
        self.assertIn("180 ك.ب", self._refusal({"logo": "data:image/png;base64," + base64.b64encode(b"0" * 190_000).decode()}))
        variant = self._refusal({"label_variant": "bogus"})
        self.assertIn("طريقة إرسال الملصق", variant, "the control's own name is missing")
        self.assertNotIn("current", variant, "internal identifiers are printed at the cashier")

    def test_nothing_is_left_inline_in_the_two_modules(self):
        from pathlib import Path

        from tests.test_rejection_messages import _arabic_literals_in_raises
        root = Path(__file__).resolve().parents[1]
        for module in ("app/printing/settings.py", "app/printing/logo.py"):
            left = _arabic_literals_in_raises(root / module)
            self.assertEqual(left, [], f"{module} still types a refusal inline: {left}")

    def test_the_three_bad_logo_inputs_are_one_sentence(self):
        """The format refusal is raised at three different inputs: no ;base64, undecodable base64, and a
        picture that is not one of the accepted formats. All three must stay the same key, so a later change
        to one of them cannot quietly become a different sentence."""
        tiff = io.BytesIO()
        Image.new("L", (40, 20), 0).save(tiff, "TIFF")
        inputs = ("data:image/png,notbase64",
                  "data:image/png;base64,***",
                  "data:image/tiff;base64," + base64.b64encode(tiff.getvalue()).decode())
        said = {self._refusal({"logo": value}) for value in inputs}
        self.assertEqual(len(said), 1, said)
        self.assertIn("صورة اللوجو غير صحيحة", said.pop())
