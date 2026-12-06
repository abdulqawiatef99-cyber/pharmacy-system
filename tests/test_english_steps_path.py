"""The English screen must not carry the Arabic screen path.

«سجّل تسليم مبلغ التوصيل الأول من: شاشة البيع ← التوصيلات المفتوحة ← وصل المبلغ إلى الخزينة» is right
in Arabic and wrong the moment the cashier reads English: the sentence was translated and the path
inside {steps} was not, so an English refusal told the cashier to look on a screen whose name he
cannot read. The path is a catalog entry of its own now, and translate() translates the values it
puts into a sentence, so both halves read in one language.
"""
import unittest

from app.core.messages import MESSAGES, msg, msg_en, translate
from app.sales.refunds import DELIVERY_CASH_STEPS

PATH = MESSAGES["path.delivery_cash_steps"]


class TestThePathIsItsOwnEntry(unittest.TestCase):
    def test_the_path_lives_once_and_refunds_reads_it_from_the_catalog(self):
        self.assertEqual(DELIVERY_CASH_STEPS, PATH["ar"])

    def test_the_path_has_english(self):
        self.assertNotEqual(PATH["ar"], PATH["en"])


class TestTheEnglishSentencesCarryTheEnglishPath(unittest.TestCase):
    def test_the_refusal(self):
        en = translate(msg("sale.delivery_not_settled").format(steps=DELIVERY_CASH_STEPS))
        self.assertEqual(en, msg_en("sale.delivery_not_settled").format(steps=PATH["en"]))
        self.assertNotIn("شاشة البيع", en)

    def test_the_return_screen_note(self):
        en = translate(msg("sale.delivery_not_settled_note").format(steps=DELIVERY_CASH_STEPS))
        self.assertEqual(en, msg_en("sale.delivery_not_settled_note").format(steps=PATH["en"]))
        self.assertNotIn("شاشة البيع", en)

    def test_the_arabic_sentence_is_untouched(self):
        said = msg("sale.delivery_not_settled").format(steps=DELIVERY_CASH_STEPS)
        self.assertIn("من: " + DELIVERY_CASH_STEPS + "، ثم أجرِ المرتجع", said)


class TestOnlyTheModulesOwnTextsAreTranslated(unittest.TestCase):
    def test_a_value_that_is_not_one_of_the_modules_texts_is_left_alone(self):
        en = translate(msg("sale.delivery_not_settled").format(steps="شارع الجيش"))
        self.assertIn("شارع الجيش", en)

    def test_a_sentence_the_module_did_not_produce_is_still_not_translated(self):
        self.assertIsNone(translate("كلام الكاشير في الملاحظات"))
