"""One test per path fixed in slice one: five printing paths that showed a raw exception and six
refusals that named the fault without the next step.

Each test pins the sentence the cashier now reads and the way the code asks for it (msg("key")), so
it fails on the tree before the fix - where the text was inline, or str(e), or missing - and passes
after. The sentences are written out here on purpose: a test that only asked the dictionary what it
says would pass on a dictionary that says nothing useful.
"""
from pathlib import Path
import re
import unittest

from app.core.messages import MESSAGES

ROOT = Path(__file__).resolve().parent.parent


def source(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


class TestPrintingPathsShowASentence(unittest.TestCase):
    """The five paths that used to hand the cashier str(e). The reason still reaches the log."""

    def test_printer_test_says_printing_failed_and_logs_the_reason(self):
        text = source("app/printing/service.py")
        self.assertIn('log.warning("printer test failed: %s", e)', text)
        self.assertIn('raise PrintFailed(msg("print.failed"))', text)
        self.assertNotIn("raise PrintFailed(str(e))", text)
        self.assertEqual(MESSAGES["print.failed"]["ar"],
                         "تعذرت الطباعة: راجع الطابعة (التشغيل، الورق، الاتصال) ثم أعد المحاولة")

    def test_label_test_says_printing_failed_and_logs_the_reason(self):
        text = source("app/printing/service.py")
        self.assertIn('log.warning("label test failed: %s", e)', text)
        self.assertEqual(text.count('raise PrintFailed(msg("print.failed"))'), 3)

    def test_calibration_says_printing_failed_and_logs_the_reason(self):
        text = source("app/printing/service.py")
        self.assertIn('log.warning("label calibration failed: %s", e)', text)
        self.assertNotIn("raise PrintFailed(str(e))", text)

    def test_label_size_names_the_allowed_size(self):
        text = source("app/printing/settings.py")
        self.assertIn('raise ValidationFailed(msg("print.label_size_invalid"))', text)
        self.assertNotIn("raise ValidationFailed(str(e))", text)
        self.assertIn("20 و110", MESSAGES["print.label_size_invalid"]["ar"])

    def test_qr_text_says_the_real_limit_and_what_to_cut(self):
        text = source("app/printing/settings.py")
        self.assertIn('msg("print.qr_too_long").format(', text)
        self.assertIn("limit=qr.capacity(qr.MAX_VERSION)", text)
        self.assertIn("half=qr.capacity(qr.MAX_VERSION) // 2", text)
        self.assertNotIn("raise ValidationFailed(str(e))", text)
        from app.printing import qr
        from app.core.messages import msg
        said = msg("print.qr_too_long").format(limit=qr.capacity(qr.MAX_VERSION),
                                               half=qr.capacity(qr.MAX_VERSION) // 2)
        self.assertIn("بايت", said)                                # bytes, not characters
        self.assertIn(str(qr.capacity(qr.MAX_VERSION)), said)     # the real limit, not a guess
        self.assertIn("اختصر", said)


class TestRefusalsNameTheNextStep(unittest.TestCase):
    """Six refusals that said what went wrong and stopped there."""

    CASES = [
        ("app/sales/service.py", "sale.refund_method_invalid", "طريقة الاسترداد غير صحيحة",
         "مرتجع واستبدال", "raise ValidationFailed(\"طريقة الاسترداد غير صحيحة\")"),
        ("app/sales/service.py", "sale.period_required", "اختر الفترة",
         "تاريخ البداية", "raise ValidationFailed(\"اختر الفترة\")"),
        ("app/sales/service.py", "customer.name_required", "اسم العميل مطلوب",
         "العملاء والآجل", "raise ValidationFailed(\"اسم العميل مطلوب\")"),
        ("app/sales/service.py", "sale.exchange_reason_required", "اكتب سبب الاستبدال",
         "خانة السبب", "raise ValidationFailed(\"اكتب سبب الاستبدال\")"),
        ("app/sales/service.py", "sale.return_not_found", "المرتجع غير موجود",
         "مرتجع واستبدال", "raise NotFound(\"المرتجع غير موجود\")"),
        ("app/sales/service.py", "sale.void_reason_required", "اكتب سبب الإلغاء",
         "خانة السبب", "raise ValidationFailed(\"اكتب سبب الإلغاء\")"),
    ]

    def test_each_refusal_is_asked_for_by_key_and_names_the_next_step(self):
        text = source("app/sales/service.py")
        for rel, key, head, where, old in self.CASES:
            with self.subTest(key=key):
                said = MESSAGES[key]["ar"]
                self.assertIn(head, said)
                self.assertIn(where, said, f"{key} does not say where: {said}")
                self.assertIn(":", said, f"{key} does not separate the step: {said}")
                self.assertIn(f'msg("{key}")', text, f"{key} is not asked for by key")
                self.assertNotIn(old, text, f"{key} is still typed inline")

    def test_no_refusal_in_this_slice_is_a_bare_sentence(self):
        for _rel, key, *_ in self.CASES:
            self.assertGreater(len(MESSAGES[key]["ar"]), 30, key)


class TestEnglishKeysAreUnique(unittest.TestCase):
    """app/web/i18n-en.js keeps the LAST value when a key repeats, so a repeat is a second answer that
    wins without anyone deciding it. Seven repeats predate this patch; they are listed here and the list
    may only shrink. The three that disagree with themselves are named in the file's own header."""

    # batch 3 (#666) added "✓ أُرسل الإيصال للطابعة" a second time with the same English value; it is a
    # base repeat, not this patch's, so it is listed here and test_the_known_list_has_not_gone_stale keeps it honest.
    KNOWN = {"بيتحمل…", "تشغيلة", "طريقة الدفع", "غيّر كلمة المرور",
             "في العلبة", "قفل الشيفت", "نقدي من الدرج", "✓ أُرسل الإيصال للطابعة"}

    def _duplicates(self):
        import collections
        text = source("app/web/i18n-en.js")
        keys = re.findall(r'^"((?:[^"\\]|\\.)*)":', text, re.M)
        return {k for k, n in collections.Counter(keys).items() if n > 1}

    def test_no_new_repeated_key(self):
        new = self._duplicates() - self.KNOWN
        self.assertEqual(new, set(), f"a key repeated in i18n-en.js, later value wins: {sorted(new)}")

    def test_the_known_list_has_not_gone_stale(self):
        self.assertTrue(self.KNOWN <= self._duplicates(),
                        "a listed repeat was fixed: drop it from KNOWN so the list keeps meaning something")


class TestTheScreenAndTheDictionarySayTheSameThing(unittest.TestCase):
    """The registers screen prints the unbound sentence itself (app.js cannot call msg), and it used to be a
    second, colloquial copy. It is the same sentence now, and this keeps it that way."""

    def test_the_unbound_sentence_matches(self):
        # the screen asks the server for the sentence now (cfg.unbound, from this same key), so the words
        # live in one place and the screen holds no copy of them
        js = source("app/web/app.js")
        self.assertIn("cfg.unbound", js)
        self.assertNotIn(MESSAGES["register.device_unbound"]["ar"], js)

    def test_the_unbound_english_key_matches(self):
        said = MESSAGES["register.device_unbound"]["ar"]
        self.assertIn('"' + said + '"', source("app/web/i18n-en.js"))


if __name__ == "__main__":
    unittest.main()
