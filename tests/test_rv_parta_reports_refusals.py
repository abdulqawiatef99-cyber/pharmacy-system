"""The «فواتير البيع» refusals: keys, an English half, and a number in the sentence that matches the code.

The screen raised four Arabic sentences inline, so an English screen got Arabic, and the period sentence claimed
«سنة على الأكثر» while the code refuses only past 400 days (app/reports/invoices.py:104). These tests hold the
sentence to the code: if someone changes the comparison, the sentence fails here before a cashier reads a limit that
is not the one being applied.
"""
import importlib.util
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INVOICES = (ROOT / "app" / "reports" / "invoices.py").read_text(encoding="utf-8")
API = (ROOT / "app" / "api" / "app.py").read_text(encoding="utf-8")

KEYS = ["reports.datetime_invalid", "reports.page_invalid", "reports.end_before_start", "reports.period_too_long"]


def _gate():
    """The gate's own counter, so this test and the gate cannot disagree about what an inline refusal is."""
    spec = importlib.util.spec_from_file_location("gate", ROOT / "tests" / "test_rejection_messages.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestThePeriodSentenceFollowsTheCode(unittest.TestCase):
    def test_the_sentence_states_the_number_the_code_refuses_at(self):
        limit = re.search(r"\.days\s*>\s*(\d+)", INVOICES)
        self.assertIsNotNone(limit, "the period comparison moved: this test must follow it")
        from app.core.messages import MESSAGES
        entry = MESSAGES["reports.period_too_long"]
        self.assertIn(limit.group(1), entry["ar"],
                      f"the code refuses past {limit.group(1)} days and the Arabic says: {entry['ar']}")
        self.assertIn(limit.group(1), entry["en"],
                      f"the code refuses past {limit.group(1)} days and the English says: {entry['en']}")

    def test_no_year_is_claimed_anywhere_in_the_sentence(self):
        from app.core.messages import MESSAGES
        entry = MESSAGES["reports.period_too_long"]
        self.assertNotIn("سنة على الأكثر", entry["ar"])
        self.assertNotIn("one year", entry["en"].lower())


class TestTheRefusalsHaveAKeyAndAnEnglishHalf(unittest.TestCase):
    def test_every_key_exists_in_both_languages(self):
        from app.core.messages import MESSAGES
        for key in KEYS:
            self.assertIn(key, MESSAGES, f"{key} is missing from the dictionary")
            ar, en = MESSAGES[key]["ar"], MESSAGES[key]["en"]
            self.assertTrue(ar.strip() and en.strip(), key)
            self.assertNotEqual(ar, en, key)
            self.assertFalse(re.search(r"[\u0600-\u06FF]", en), f"{key}: Arabic letters in the English text")

    def test_the_api_serves_the_english_text_for_them(self):
        from app.core.messages import MESSAGES, translate
        for key in KEYS:
            self.assertEqual(translate(MESSAGES[key]["ar"]), MESSAGES[key]["en"], key)

    def test_the_report_and_its_route_use_the_keys(self):
        for key in ("reports.datetime_invalid", "reports.page_invalid", "reports.end_before_start",
                    "reports.period_too_long"):
            self.assertIn(f'msg("{key}")', INVOICES, f"{key} is not used in app/reports/invoices.py")
        # the route that calls the report refuses the same bad page number, with the same key
        self.assertIn('msg("reports.page_invalid")', API)

    def test_no_inline_arabic_refusal_is_left_in_the_report(self):
        left = _gate()._arabic_literals_in_raises(ROOT / "app" / "reports" / "invoices.py")
        self.assertEqual(left, [], f"inline Arabic refusals still in app/reports/invoices.py: {left}")
