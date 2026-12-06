"""#665: the delivery refusal grew by one in the ratchet without anyone writing a new refusal.

#662 split its single literal in two when it added the steps, so the number the ratchet was set to (27)
was one behind the tree it was measured on. The sentence lives in the catalog now, next to the return
screen's note for the same condition, and the ratchet reads 26 - the number that is actually left.
"""
from pathlib import Path

from app.core.errors import Conflict
from app.core.messages import MESSAGES, msg
from app.sales.refunds import DELIVERY_CASH_STEPS
from tests.test_cashier_v2 import V2
from tests.test_rejection_messages import _arabic_literals_in_raises

ROOT = Path(__file__).resolve().parent.parent


class TestDeliveryRefusalWords(V2):
    def delivery(self, payments):
        sid = self.s.create(self.ctx)
        self.s.add_line(self.ctx, sid, self.pan, units=2)
        d = self.s.set_details(self.ctx, sid, {"kind": "delivery",
                                               "delivery": {"address": "شارع تجربة", "phone": "0100", "fee": 1000}})
        return self.done(d, payments)

    def test_the_refusal_is_the_catalog_sentence(self):
        r = self.delivery([{"method": "cash", "amount": 5000}])
        sid, line = r["id"], r["lines"][0]["id"]
        with self.assertRaises(Conflict) as e:
            self.s.return_items(self.ctx, sid, {line: 1}, refund_method="cash", reason="مرتجع تجربة")
        self.assertEqual(str(e.exception), msg("sale.delivery_not_settled").format(steps=DELIVERY_CASH_STEPS))
        self.assertEqual(e.exception.code, "delivery_not_settled")

    def test_the_return_screen_note_is_the_catalog_note(self):
        r = self.delivery([{"method": "cash", "amount": 5000}])
        plan = self.s.get(self.ctx, r["id"])["refund_plan"]
        self.assertEqual(plan["note"], msg("sale.delivery_not_settled_note").format(steps=DELIVERY_CASH_STEPS))

    def test_both_sentences_have_english_and_the_refusal_names_the_steps(self):
        for key in ("sale.delivery_not_settled", "sale.delivery_not_settled_note"):
            self.assertNotEqual(MESSAGES[key]["ar"], MESSAGES[key]["en"])
            self.assertIn("وصل المبلغ إلى الخزينة", MESSAGES[key]["ar"].format(steps=DELIVERY_CASH_STEPS))

    def test_the_note_is_egyptian_without_a_fusha_connector(self):
        note = MESSAGES["sale.delivery_not_settled_note"]["ar"]
        self.assertIn("مااتقفلتش", note)
        for fusha in ("بعد ", "ثم ", "لم ", "أولًا"):
            self.assertNotIn(fusha, note)

    def test_the_refusal_site_holds_no_arabic_literal(self):
        src = (ROOT / "app" / "sales" / "service.py").read_text(encoding="utf-8")
        at = src.index('code="delivery_not_settled"')
        site = src[max(0, at - 300):at]
        self.assertIn('msg("sale.delivery_not_settled"', site)
        self.assertNotIn("لم تُسوَّ", site)

    def test_the_ratchet_reads_the_measured_number(self):
        self.assertEqual(len(_arabic_literals_in_raises(ROOT / "app" / "sales" / "service.py")), 26)
