"""The five treasury refusals that became keys: each one translates, and the Arabic is the sentence it replaced.

The defect this pins (part A, 22/12/2026): five refusals in `app/sales/` were written inline in Arabic, so
`translate()` returned None for them and a cashier on an English screen read Arabic in the middle of a
translated refusal. Moving them to `msg()` keys fixes it only while three things stay true, and each is checked
here per key:

- the key exists and `msg()` still answers with its Arabic (a dropped key makes `msg()` return the key itself);
- `translate()` of that Arabic returns the key's English (an Arabic edited in place stops matching, so the
  English screen goes back to Arabic with no other test noticing — `tests/test_rejection_messages.py` checks the
  banned words and that the keys exist, not that anything translates);
- the English is the sentence the screen is meant to show, so a wording change is a decision here rather than a
  silent edit.

The English of `shift.float_total_too_large` reads "float", matching the four فكة keys already in the module;
the cut this file ships with says "change" and this one line is red until it is re-cut.
"""
import unittest

from app.core.messages import MESSAGES, msg, msg_en, translate

CONVERTED = {
    "cash.movement_reason_required": "Enter the reason for the movement",
    "cash.difference_note_required": "There is a difference in the drawer: enter its reason before closing",
    "register.owner_only": "Only an owner or manager can link devices and edit drawers",
    "register.name_required": "Enter the drawer name",
    "shift.float_total_too_large": "The float is more than 10,000 EGP: check the numbers",
}


class TestTheFiveConvertedRefusalsTranslate(unittest.TestCase):
    def test_every_converted_key_still_exists(self):
        for key in CONVERTED:
            self.assertIn(key, MESSAGES, f"{key} is gone: the refusal fell back to an inline string")

    def test_every_converted_key_translates_to_its_english(self):
        for key, english in CONVERTED.items():
            arabic = msg(key)
            self.assertNotEqual(arabic, key, f"{key} answered with its own name: the key is not in the dictionary")
            self.assertEqual(translate(arabic), english,
                             f"{key}: the English screen would read {arabic!r} (translate() said None)")

    def test_the_english_and_the_arabic_are_the_two_halves_of_one_entry(self):
        for key, english in CONVERTED.items():
            self.assertEqual(msg_en(key), english, f"{key}: the English half changed")
            self.assertEqual(translate(msg(key)), msg_en(key), f"{key}: translate() and msg_en() disagree")

    def test_an_edited_arabic_stops_translating(self):
        """The mechanism behind the assertions above, so a future edit is caught rather than trusted: translate()
        matches the module's own Arabic exactly, so one changed character means no English."""
        arabic = msg("cash.movement_reason_required")
        self.assertIsNotNone(translate(arabic))
        self.assertIsNone(translate(arabic + " "), "a sentence that is no longer the module's own must not translate")
        self.assertIsNone(translate("نص من بره القاموس"), "text this module did not produce must not translate")
