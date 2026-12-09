"""741 / U4: the three social settings (Facebook, WhatsApp, InstaPay) come back with an older copy of the data.

The receipt restore (app/core/device_settings.py) copies the printing settings field by field through the same
checks the settings screen uses. Before 741 the three keys were not in that list, so a clean start dropped them
in silence. No database here: _clean_receipt is pure, and the DB path applies its result key by key.
"""
import json
import unittest

from app.core import device_settings as dvs

SOCIAL = {"qr_facebook": "https://www.facebook.com/example.pharmacy", "qr_whatsapp": "01000000000",
          "qr_instapay": "example@instapay"}


class SocialRestoreTests(unittest.TestCase):
    def test_the_three_social_settings_come_back_as_typed(self):
        out, dropped = dvs._clean_receipt(json.dumps(SOCIAL))
        self.assertEqual(dropped, [])
        self.assertEqual(json.loads(out), SOCIAL)

    def test_a_social_value_over_213_is_cut_like_qr_text(self):
        long = "x" * 300
        raw = json.dumps({"qr_text": long, "qr_facebook": long, "qr_whatsapp": long, "qr_instapay": long})
        out, dropped = dvs._clean_receipt(raw)
        v = json.loads(out)
        self.assertEqual(dropped, [])
        for k in ("qr_text", "qr_facebook", "qr_whatsapp", "qr_instapay"):
            self.assertEqual(len(v[k]), 213, k)


if __name__ == "__main__":
    unittest.main()
