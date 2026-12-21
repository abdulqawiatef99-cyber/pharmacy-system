"""The short-tender refusal: one sentence, the server's, in the cashier's language.

A typed amount below the cash part is refused by the server (code cash_given_short). The screen printed its own copy
of the same sentence before sending the request, so an English screen read Arabic, and the server's refusal — now a key
— never reached it. The screen's copy is gone; these tests hold the server's sentence in both languages and stop the
browser copy from coming back.
"""
import re
from pathlib import Path

from tests.test_owner_plan_priority_1_2 import PlanCase

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "app" / "web" / "app.js").read_text(encoding="utf-8")
EN = (ROOT / "app" / "web" / "i18n-en.js").read_text(encoding="utf-8")


class TestTheShortTenderIsTheServersSentence(PlanCase):
    def setUp(self):
        super().setUp()
        self.call("POST", "/api/cash/open", 201, json={"opening_cash": 10000})

    def _draft(self):
        sid = self.draft()
        d = self.line(sid, self.pan, packs=1)          # 20.00
        return sid, d

    def test_the_refusal_names_both_amounts(self):
        sid, d = self._draft()
        out = self.complete(sid, [{"method": "cash", "amount": d["total"]}], expected=422,
                            cash_given=d["total"] - 100)
        self.assertEqual(out["error"]["code"], "cash_given_short")
        message = out["error"]["message"]
        paid = f"{(d['total'] - 100) / 100:,.2f}"
        due = f"{d['total'] / 100:,.2f}"
        self.assertIn(paid, message, message)          # what he typed
        self.assertIn(due, message, message)           # what the cash part is
        self.assertIn("صحّح المبلغ أو قسّم الدفع", message)
        self.assertIn(f"{d['total'] / 100:,.2f}", message, "the invoice total is not named in the sentence")

    def test_a_split_payment_with_the_remainder_taken_completes(self):
        """The case the guard exists for: 20.00 already on the order as cash, the other 20.00 by card, and the
        customer hands over 25.00 in cash. The sale must complete, the drawer takes the 20.00 cash part, and the
        change is 5.00."""
        sid = self.draft()
        d = self.line(sid, self.pan, packs=1)                       # 40.00
        card = self.channel("card")
        payments = [{"method": "cash", "amount": 2000},
                    {"method": "card", "amount": 2000, "channel_id": card}]
        before = self.drawer()
        out = self.complete(sid, payments, cash_given=2500)
        self.assertEqual(out["id"], sid)
        self.assertEqual(self.call("GET", f"/api/sales/{sid}")["status"], "completed")
        self.assertEqual(self.drawer(), before + 2000, "the cash part did not reach the drawer")

    def test_an_english_screen_gets_english(self):
        sid, d = self._draft()
        body = self._body(sid, [{"method": "cash", "amount": d["total"]}], cash_given=d["total"] - 100)
        out = self.call("POST", f"/api/sales/{sid}/complete", 422, json=body, headers={"X-UI-Lang": "en"})
        message = out["error"]["message"]
        self.assertNotRegex(message, r"[\u0600-\u06FF]", message)
        self.assertIn(f"{(d['total'] - 100) / 100:,.2f}", message)
        self.assertIn("cash part still due", message.lower())

    def _body(self, sid, payments, **extra):
        d = self.call("GET", f"/api/sales/{sid}")
        findings = self.call("POST", f"/api/sales/{sid}/check", json={})["findings"]
        return {"payments": payments, "version": d["version"], "request_id": f"short-{sid}",
                "safety_decisions": {str(i): "تمت المراجعة" for i in range(len(findings))}, **extra}


class TestTheBrowserNoLongerPrintsItsOwnCopy(PlanCase):
    def test_the_sentence_is_not_in_the_screen_any_more(self):
        self.assertNotIn("المبلغ الذي دفعه العميل أقل من المطلوب نقدًا", JS,
                         "the screen prints the short-tender refusal itself again: one sentence, one place")

    def test_the_two_quantity_refusals_have_their_english(self):
        for text in ("الكمية غير صحيحة: اكتب عدد العلب وعدد الشرايط أرقام صحيحة",
                     "الكمية غير صحيحة: اكتب عدد صحيح"):
            self.assertIn(text, JS, f"the quantity refusal moved: {text}")
            self.assertIn(f'"{text}":', EN, f"no English for the quantity refusal: {text}")
