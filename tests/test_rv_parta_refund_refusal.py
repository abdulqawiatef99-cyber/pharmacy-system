"""The refund-limit refusal: one sentence, five labelled amounts, both languages.

When a refund asks for more than the original payment methods still hold, refunds.py used to build the sentence
inline, with four bare numbers in a row and no words saying which number was which. It is a key now, and each
amount is labelled with the method it belongs to, so an English cashier can read it.
"""
import re

from app.core.messages import MESSAGES, msg
from tests.test_money_wiring import WiringCase


class TestTheRefundLimitIsKeyed(WiringCase):
    def _refusal(self, lang=None):
        """A 20.00 sale paid cash 5.00 + card 5.00 + wallet 10.00, the wallet not yet verified: 10.00 of capacity,
        so returning the whole line (20.00) is refused."""
        sid = self.draft()
        self.line(sid, self.pan, units=1)
        sale = self.complete(sid, [{"method": "cash", "amount": 500},
                                   {"method": "card", "amount": 500, "channel_id": self.card_ch},
                                   {"method": "transfer", "amount": 1000, "channel_id": self.tr_ch}])
        return self.call("POST", f"/api/sales/{sale['id']}/return", 409,
                         headers={"X-UI-Lang": "en"} if lang == "en" else {},
                         json={"lines": {sale["lines"][0]["id"]: 1}, "refund_method": "original",
                               "reason": "مرتجع تجربة"})["error"]

    def test_every_amount_is_labelled_in_the_arabic_sentence(self):
        message = self._refusal()["message"]
        self.assertIn("المبلغ المتاح على وسائل الدفع الأصلية 10.00 ج", message, message)
        for label, amount in (("بطاقة", "5.00"), ("نقدي", "5.00"), ("حساب العميل", "0.00")):
            self.assertIn(f"{label} {amount}", message, message)
        # the wallet did take 10.00: a zero alone would read as "the wallet took nothing"
        self.assertIn("محفظة 0.00 (غير متاح الآن)", message, message)

    def test_an_english_screen_gets_english_labels(self):
        message = self._refusal("en")["message"]
        self.assertNotRegex(message, r"[\u0600-\u06FF]", message)
        self.assertIn("10.00 EGP", message, message)
        for label in ("card 5.00", "cash 5.00", "customer account 0.00"):
            self.assertIn(label, message, message)
        self.assertIn("wallet 0.00 (not available now)", message, message)

    def test_the_key_carries_the_same_placeholders_in_both_languages(self):
        key = MESSAGES["sale.refund_original_limit"]
        order = ["total", "methods"]
        self.assertEqual(re.findall(r"\{(\w+)\}", key["ar"]), order)
        self.assertEqual(re.findall(r"\{(\w+)\}", key["en"]), order)
        self.assertTrue(msg("sale.refund_original_limit", total="1", methods="x")
                        .startswith("المبلغ المتاح على وسائل الدفع الأصلية"))

    def test_the_list_follows_the_pharmacys_own_order(self):
        """The sentence lists the methods in refund_order, the same order the screen uses, so a pharmacy that
        changes the setting does not read one order on screen and another in the refusal."""
        self.call("PUT", "/api/settings/sales",
                  json={"refund_order": ["credit", "cash", "transfer", "card"]})
        message = self._refusal()["message"]
        places = [message.index(label) for label in ("حساب العميل", "نقدي", "محفظة", "بطاقة")]
        self.assertEqual(places, sorted(places), message)
