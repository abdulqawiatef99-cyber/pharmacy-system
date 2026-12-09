"""«إلغاء الميعاد» said nothing to the owner: the button cancels the update that is waiting for the first quiet
minute, so it now says «ماتحدّثش دلوقتي» with one line under it saying what it does and that updating stays possible
(owner 10/12/2026). Words only: the same button posts the same cancel action."""
import io
import os
import unittest

APP_JS = os.path.join(os.path.dirname(__file__), "..", "app", "web", "app.js")
I18N = os.path.join(os.path.dirname(__file__), "..", "app", "web", "i18n-en.js")
GLOSSARY = os.path.join(os.path.dirname(__file__), "..", "docs", "GLOSSARY.md")

OLD = "إلغاء الميعاد"
NEW = "ماتحدّثش دلوقتي"
EXPLAIN = "هنلغي التحديث اللي مستني. تقدر تحدّث في أي وقت من نفس الزرار."


class TestTheCancelUpdateButtonSaysWhatItDoes(unittest.TestCase):
    def setUp(self):
        self.js = io.open(APP_JS, encoding="utf-8").read()
        self.en = io.open(I18N, encoding="utf-8").read()

    def test_the_button_says_what_it_does(self):
        self.assertIn(f'id="updCancel">{NEW}</button>', self.js)
        self.assertNotIn(OLD, self.js)

    def test_the_line_under_it_explains_and_says_updating_stays_possible(self):
        at = self.js.index('id="updCancel"')
        after = self.js[at:at + 400]
        self.assertIn(EXPLAIN, after)
        self.assertIn('class="small muted"', after)

    def test_both_texts_have_english(self):
        self.assertIn(f'"{NEW}": "Don\'t update now",', self.en)
        self.assertIn(f'"{EXPLAIN}": "This cancels the update that is waiting.', self.en)

    def test_the_old_key_is_gone_and_the_glossary_never_named_it(self):
        self.assertNotIn(f'"{OLD}":', self.en)
        self.assertNotIn(OLD, io.open(GLOSSARY, encoding="utf-8").read())

    def test_nothing_but_the_words_changed(self):
        at = self.js.index('$("#updCancel")?.addEventListener')
        handler = self.js[at:at + 400]
        self.assertIn('api("/api/system/update", { method: "POST", body: { action: "cancel" } })', handler)
        self.assertIn("viewSystem()", handler)
