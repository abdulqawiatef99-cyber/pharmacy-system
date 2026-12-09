"""The shift screen says how much cash is with the courier, and opens the same open-deliveries screen (owner 10/12/2026).

The owner could not find the courier's invoices: they were only reachable from the sales screen's «التوصيلات المفتوحة»
link, one press away from a screen he does not open. The shift summary now carries the number of invoices that carry
cash (the rows the deliveries screen shows), and the shift screen shows it as a link to that same screen - one
renderer, two ways in, never a copy. Synthetic data only."""
import io
import os
import unittest
from dataclasses import replace

from app.sales.cash import redact_summary
from tests.test_cashier_v2 import V2

APP_JS = os.path.join(os.path.dirname(__file__), "..", "app", "web", "app.js")


class TestTheShiftKnowsTheCourierCash(V2):
    def delivery(self, payments):
        d = self.draft()                                    # 2 units = 40.00
        d = self.s.set_details(self.ctx, d["id"], {"kind": "delivery",
                                                   "delivery": {"address": "شارع تجربة", "phone": "0100", "fee": 1000}})
        return self.done(d, payments)

    def test_only_the_invoices_that_carry_cash_are_counted(self):
        # 2 units (40.00) + the 10.00 delivery fee = 50.00 on every invoice
        self.delivery([{"method": "cash", "amount": 5000}])                                  # 50.00 with the courier
        self.delivery([{"method": "card", "amount": 2000, "channel_id": self.visa},             # 30.00 with the courier
                       {"method": "cash", "amount": 3000}])
        self.delivery([{"method": "card", "amount": 5000, "channel_id": self.visa}])          # nothing with him
        sm = self.cd.summary(self.ctx)
        self.assertEqual((sm["with_courier_count"], sm["with_courier"]), (2, 8000))
        # the number is the rows the deliveries screen draws, not a second count of its own
        self.assertEqual(len([d for d in self.s.open_deliveries(self.ctx) if d["cash_due"] > 0]), 2)

    def test_no_courier_cash_is_zero(self):
        self.assertEqual(self.cd.summary(self.ctx)["with_courier_count"], 0)

    def test_handing_the_money_in_lowers_the_count(self):
        d = self.delivery([{"method": "cash", "amount": 5000}])
        self.assertEqual(self.cd.summary(self.ctx)["with_courier_count"], 1)
        self.s.delivery_status(self.ctx, d["id"], "settled")
        self.assertEqual(self.cd.summary(self.ctx)["with_courier_count"], 0)

    def test_a_blind_shift_still_knows_how_many_invoices(self):
        self.delivery([{"method": "cash", "amount": 5000}])
        blind = redact_summary(replace(self.ctx, permissions=frozenset()), self.cd.summary(self.ctx))
        self.assertEqual(blind["with_courier_count"], 1)          # a count is not the drawer's money
        self.assertNotIn("expected_cash", blind)
        self.assertNotIn("with_courier", blind)                   # the amount is drawer money (review P1, 10/12)


class TestOneScreenNotTwo(unittest.TestCase):
    """The shift's link and the sales screen's link both call the one renderer, so the screen is the same screen."""

    def setUp(self):
        self.src = io.open(APP_JS, encoding="utf-8").read()

    def test_both_ways_in_call_the_one_renderer(self):
        self.assertEqual(self.src.count("async function openDeliveries(host)"), 1)
        self.assertIn('await openDeliveries("#posSum")', self.src)          # the sales screen's link
        self.assertIn('await openDeliveries("#shDelivBox")', self.src)      # the shift screen's line

    def test_the_deliveries_table_is_drawn_in_one_place(self):
        self.assertEqual(self.src.count("التوصيلات المفتوحة: فلوس مع المندوب"), 1)

    def test_a_blind_shift_never_renders_the_amount(self):
        at = self.src.index("const courierMoney =")
        line = self.src[at:self.src.index("\n", at)]
        self.assertIn("!sh.blind", line)
        self.assertIn("sh.with_courier", line)

    def test_the_words_have_their_own_span_for_english(self):
        self.assertIn("<span>كاش مع المندوب لكل الأدراج</span>", self.src)
        en = io.open(os.path.join(os.path.dirname(APP_JS), "i18n-en.js"), encoding="utf-8").read()
        self.assertIn('"كاش مع المندوب لكل الأدراج":', en)
        self.assertNotIn("كاش مع المندوب — 0 0", en)              # the extractor's artifact key is gone

    def test_the_shift_line_is_a_link_only_when_there_is_cash(self):
        self.assertIn('id="shDeliv"', self.src)
        self.assertIn("مفيش كاش مع المندوب", self.src)
        start = self.src.index("const courierLine =")
        head = self.src[start:start + 500]
        self.assertIn("nCourier", head)
        self.assertIn("<a href=\"#\" id=\"shDeliv\">", head)
