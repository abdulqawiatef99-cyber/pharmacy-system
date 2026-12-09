"""Request 741: one WhatsApp QR and a written Facebook / InstaPay line. Pure functions, no database."""
import unittest

from app.printing import escpos, qrlinks

FULL = {"qr_whatsapp": "01012345678", "qr_facebook": "صيدلية المثال", "qr_instapay": "example@instapay", "paper": 80}


class SocialLineTests(unittest.TestCase):
    def test_qr_is_the_normalized_whatsapp_link(self):
        self.assertEqual(qrlinks.social_qr(FULL), ("https://wa.me/201012345678", "اطلب على واتساب"))

    def test_qr_off_when_whatsapp_empty(self):
        self.assertIsNone(qrlinks.social_qr({**FULL, "qr_whatsapp": ""}))
        self.assertNotIn("<figure", qrlinks.social_html({**FULL, "qr_whatsapp": ""}))

    def test_note_has_both_parts_as_typed_one_per_line(self):
        self.assertEqual(qrlinks.social_note(FULL), "فيسبوك: صيدلية المثال\nإنستاباي: example@instapay")

    def test_empty_setting_leaves_no_label(self):
        for empty in ("", "  ", None):
            with self.subTest(empty=empty):
                note = qrlinks.social_note({**FULL, "qr_instapay": empty})
                self.assertEqual(note, "فيسبوك: صيدلية المثال")
                self.assertNotIn("إنستاباي", note)
                note = qrlinks.social_note({**FULL, "qr_facebook": empty})
                self.assertEqual(note, "إنستاباي: example@instapay")
                self.assertNotIn("فيسبوك", note)

    def test_http_prefix_dropped_only_at_start(self):
        for typed, printed in (
                ("https://facebook.com/x", "facebook.com/x"), ("http://facebook.com/x", "facebook.com/x"),
                ("HTTPS://facebook.com/x", "facebook.com/x"), ("facebook.com/https://x", "facebook.com/https://x"),
                ("  https://x.com/a/  ", "x.com/a")):
            with self.subTest(typed=typed):
                self.assertEqual(qrlinks.social_note({"qr_facebook": typed}), "فيسبوك: " + printed)

    def test_closing_slash_is_not_printed(self):
        # On an Arabic line a closing "/" is drawn at the start: «/facebook.com/abdulqawi» (Codex P2 on #753).
        for typed in ("facebook.com/abdulqawi/", "https://facebook.com/abdulqawi//", "facebook.com/abdulqawi/ "):
            with self.subTest(typed=typed):
                self.assertEqual(qrlinks.social_note({"qr_facebook": typed}), "فيسبوك: facebook.com/abdulqawi")
        self.assertEqual(qrlinks.social_note({"qr_facebook": "/", "qr_instapay": "a"}), "إنستاباي: a")

    def test_prefix_only_value_is_empty(self):
        self.assertEqual(qrlinks.social_note({"qr_facebook": "https://", "qr_instapay": "a"}), "إنستاباي: a")

    def test_nothing_set_gives_nothing(self):
        cfg = {"qr_whatsapp": "", "qr_facebook": "", "qr_instapay": "", "paper": 80}
        self.assertEqual(qrlinks.social_note(cfg), "")
        self.assertEqual(qrlinks.social_html(cfg), "")

    def test_html_uses_only_existing_classes_and_escapes(self):
        html = qrlinks.social_html({**FULL, "qr_facebook": "<b>x</b>"})
        self.assertEqual(html.count("<figure class='qr'>"), 1)
        self.assertIn("<p class='s'>", html)
        self.assertNotIn("<b>x</b>", html)
        self.assertIn("&lt;b&gt;", html)

    def test_whatsapp_only_has_code_and_no_line(self):
        html = qrlinks.social_html({**FULL, "qr_facebook": "", "qr_instapay": ""})
        self.assertIn("<figure", html)
        self.assertNotIn("<p class='s'>", html)


class SocialLineImageTests(unittest.TestCase):
    def setUp(self):
        try:
            escpos.find_font()
        except escpos.PrinterError:
            self.skipTest("no receipt font")

    def test_note_image_fits_paper(self):
        for width in (escpos.DOTS_80MM, escpos.DOTS_58MM):
            with self.subTest(width=width):
                img = escpos.receipt_footer_note(width, qrlinks.social_note(FULL))
                self.assertEqual(img.width, width)
                self.assertGreater(img.height, 0)
                self.assertEqual(min(img.getdata()), 0)            # something was drawn
                self.assertIsNone(escpos.receipt_footer_note(width, ""))

    def test_the_two_parts_are_two_lines(self):
        for width in (escpos.DOTS_80MM, escpos.DOTS_58MM):
            with self.subTest(width=width):
                one = escpos.receipt_footer_note(width, qrlinks.social_note({"qr_facebook": "fb.com/x"}))
                two = escpos.receipt_footer_note(
                    width, qrlinks.social_note({"qr_facebook": "fb.com/x", "qr_instapay": "ipn.eg/y"}))
                self.assertEqual(two.height, 2 * (one.height - 12) + 12)   # one drawn line per part, same height


if __name__ == "__main__":
    unittest.main()
