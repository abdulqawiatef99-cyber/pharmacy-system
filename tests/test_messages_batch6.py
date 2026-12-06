"""Batch six, first half: the accounts, the opening balance and the count.

Every one of these is read on «الشيفت والخزينة ← الخزينة الرئيسية والحسابات», so each names the field
or the screen it is about.
"""
import unittest

from app.core import accounts
from app.core.errors import Conflict, Forbidden, ValidationFailed
from app.core.messages import MESSAGES, msg, translate
from app.finance import money
from tests.helpers import DBTestCase


class Messages(DBTestCase):
    def said(self, exc, fn, *a, **kw):
        with self.assertRaises(exc) as e:
            fn(*a, **kw)
        return str(e.exception)

    def test_the_account_name_is_required(self):
        self.assertEqual(self.said(ValidationFailed, money.create_account, self.db, self.ctx, " ", "bank"),
                         MESSAGES["money.account_name_required"]["ar"])

    def test_the_account_kind_says_the_list(self):
        self.assertEqual(self.said(ValidationFailed, money.create_account, self.db, self.ctx, "بنك مصر", "weird"),
                         MESSAGES["money.account_kind_invalid"]["ar"])

    def test_a_repeated_account_name_points_at_the_existing_one(self):
        money.create_account(self.db, self.ctx, "بنك مصر", "bank")
        self.assertEqual(self.said(Conflict, money.create_account, self.db, self.ctx, "بنك مصر", "bank"),
                         MESSAGES["money.account_exists"]["ar"])

    def test_ensure_account_refuses_a_bad_kind(self):
        self.assertEqual(self.said(ValidationFailed, money.ensure_account, self.db, self.ctx,
                                   kind="weird", name="بنك مصر"),
                         MESSAGES["money.account_kind_invalid"]["ar"])

    def test_ensure_account_asks_for_a_name(self):
        self.assertEqual(self.said(ValidationFailed, money.ensure_account, self.db, self.ctx,
                                   kind="bank", name="x"),
                         MESSAGES["money.account_name_required"]["ar"])

    def test_an_unknown_standard_account_is_refused_in_words(self):
        self.assertEqual(self.said(ValidationFailed, money.account_for, self.db, self.ctx, "no-such-key"),
                         MESSAGES["money.account_unknown"]["ar"])

    def test_the_opening_balance_is_the_owners(self):
        accounts.add_user(self.db, self.ctx, username="mgr2", full_name="m",
                          password="Manager-Pass-2026", role_code="manager")
        mctx = self.login("mgr2", "Manager-Pass-2026")
        self.assertEqual(self.said(Forbidden, money.post_opening, self.db, mctx, "treasury", 1000),
                         MESSAGES["money.opening_owner_only"]["ar"])

    def test_the_opening_source_says_to_pick_one(self):
        self.assertEqual(self.said(ValidationFailed, money.post_opening, self.db, self.ctx, "treasury", 1000,
                                   source="weird"),
                         MESSAGES["money.opening_source_invalid"]["ar"])

    def test_an_account_with_movements_cannot_take_an_opening(self):
        aid = money.create_account(self.db, self.ctx, "بنك مصر", "bank")["id"]
        with self.db.transaction():
            money._post(self.db, self.ctx, aid, 500, "owner_deposit", note="إيداع")
        said = self.said(Conflict, money.post_opening, self.db, self.ctx, aid, 1000, source="count")
        self.assertEqual(said, MESSAGES["money.account_has_movements"]["ar"].format(name="بنك مصر"))
        self.assertIn("بنك مصر", said)

    def test_a_negative_opening_on_an_account_that_forbids_it(self):
        aid = money.create_account(self.db, self.ctx, "بنك مصر", "bank")["id"]
        said = self.said(ValidationFailed, money.post_opening, self.db, self.ctx, aid, -500, source="count")
        self.assertEqual(said, MESSAGES["money.opening_negative"]["ar"].format(name="بنك مصر"))

    def test_adjusting_the_opening_is_the_owners(self):
        accounts.add_user(self.db, self.ctx, username="mgr3", full_name="m",
                          password="Manager-Pass-2026", role_code="manager")
        mctx = self.login("mgr3", "Manager-Pass-2026")
        self.assertEqual(self.said(Forbidden, money.adjust_opening, self.db, mctx, "treasury", 1000, "تصحيح"),
                         MESSAGES["money.opening_adjust_owner_only"]["ar"])

    def test_a_negative_count_is_refused_in_words(self):
        self.assertEqual(self.said(ValidationFailed, money.count, self.db, self.ctx, "treasury", -1),
                         MESSAGES["money.count_invalid"]["ar"])


class TheSourceItself(unittest.TestCase):
    def test_the_accounts_half_carries_no_inline_arabic_refusal(self):
        import inspect, re
        arabic_raise = re.compile(r'(ValidationFailed|Conflict|NotFound|Forbidden)\("\s*[^"\n]*[\u0600-\u06FF]')
        for fn in (money.create_account, money.ensure_account, money.account_for, money.post_opening,
                   money.adjust_opening, money.count):
            self.assertIsNone(arabic_raise.search(inspect.getsource(fn)), fn.__name__)

    def test_every_new_key_translates_to_english(self):
        for key in ("money.account_name_required", "money.account_kind_invalid", "money.account_exists",
                    "money.treasury_exists", "money.account_unknown", "money.opening_owner_only",
                    "money.opening_source_invalid", "money.opening_adjust_owner_only",
                    "money.account_has_movements", "money.opening_negative", "money.count_invalid"):
            english = translate(msg(key, name="X"))
            self.assertTrue(english, key)
            self.assertNotRegex(english, r"[\u0600-\u06FF]", key)


if __name__ == "__main__":
    unittest.main()
