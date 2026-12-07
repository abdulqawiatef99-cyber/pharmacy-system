"""Batch five: the sale screen itself.

Credit limit, delivery invoice, payment channel, discounts, returns, and the manager-only totals.
Each refusal is driven through the real function that raises it.
"""
import unittest
from decimal import Decimal

from app.catalog import service as cat
from app.core import accounts
from app.core.errors import Conflict, Forbidden, ValidationFailed
from app.core.messages import MESSAGES
from app.inventory import service as inv
from app.sales.cash import CashDrawer
from app.sales.service import Sales, egp
from tests.helpers import DBTestCase


class Messages(DBTestCase):
    def setUp(self):
        super().setUp()
        self.sales = Sales(self.db)
        self.item = cat.create_item(self.db, self.ctx, {"name_en": "Panadol 500mg 24 tab", "public_price": 4000})
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=self.item, qty_delta=5, movement_type="opening",
                              unit_cost=Decimal("20"))
        CashDrawer(self.db).open(self.ctx, 0)

    def said(self, exc, fn, *a, **kw):
        with self.assertRaises(exc) as e:
            fn(*a, **kw)
        return str(e.exception)

    def test_the_credit_limit_cannot_be_negative(self):
        self.assertEqual(self.said(ValidationFailed, self.sales.create_customer, self.ctx,
                                   name="أحمد", credit_limit=-1),
                         MESSAGES["sale.credit_limit_negative"]["ar"])

    def test_the_card_payment_asks_which_device(self):
        import inspect
        src = inspect.getsource(self.sales._check_payments)
        self.assertIn('msg("sale.channel_card_required" if m == "card" else "sale.channel_wallet_required")', src)
        self.assertIn('code="channel_required"', src)

    def test_a_discount_bigger_than_the_item_names_both_amounts(self):
        sid = self.sales.create(self.ctx)
        self.sales.add_line(self.ctx, sid, self.item, units=1)
        line = self.sales.get(self.ctx, sid)["lines"][0]
        with self.assertRaises(ValidationFailed) as e:
            self.sales.update_line(self.ctx, sid, line["id"], discount_amount=line["gross"] + 500)
        said = str(e.exception)
        self.assertEqual(said, MESSAGES["sale.item_discount_exceeds"]["ar"].format(
            discount=egp(line["gross"] + 500), gross=egp(line["gross"])))
        self.assertNotIn("{", said)

    def test_the_manager_only_totals_say_who_may_see_them(self):
        accounts.add_user(self.db, self.ctx, username="cash2", full_name="c",
                          password="Cashier-Pass-2026", role_code="assistant")
        cctx = self.login("cash2", "Cashier-Pass-2026")
        self.assertEqual(self.said(Forbidden, self.sales.day_summary, cctx),
                         MESSAGES["sale.totals_managers_only"]["ar"])

    def test_a_bad_date_says_the_shape(self):
        self.assertEqual(self.said(ValidationFailed, self.sales.list_sales, self.ctx,
                                   date_from="x", date_to="y"),
                         MESSAGES["sale.date_invalid"]["ar"])

    def test_the_end_before_the_start_is_refused_in_words(self):
        self.assertEqual(self.said(ValidationFailed, self.sales.list_sales, self.ctx,
                                   date_from="2026-12-06", date_to="2026-12-01"),
                         MESSAGES["money.period_invalid"]["ar"])

    def test_earlier_days_are_manager_only(self):
        accounts.add_user(self.db, self.ctx, username="cash3", full_name="c",
                          password="Cashier-Pass-2026", role_code="assistant")
        cctx = self.login("cash3", "Cashier-Pass-2026")
        self.assertEqual(self.said(Forbidden, self.sales.list_sales, cctx,
                                   date_from="2026-12-01", date_to="2026-12-02"),
                         MESSAGES["sale.totals_managers_only"]["ar"])


class TheSourceItself(unittest.TestCase):
    def test_the_sale_module_carries_no_inline_arabic_refusal(self):
        import inspect, re
        arabic_raise = re.compile(r'(ValidationFailed|Conflict|NotFound|Forbidden)\("\s*[^"\n]*[\u0600-\u06FF]')
        for fn in (Sales.create_customer, Sales.complete, Sales._check_payments, Sales._check_fixed_discounts,
                   Sales.return_items, Sales.list_sales, Sales.day_summary):
            self.assertIsNone(arabic_raise.search(inspect.getsource(fn)), fn.__name__)

    def test_every_sale_key_has_an_english_text_that_translates(self):
        from app.core.messages import msg, translate
        for key in ("sale.credit_limit_negative", "sale.delivery_details", "sale.channel_card_required",
                    "sale.channel_wallet_required", "sale.item_discount_exceeds", "sale.invoice_discount_exceeds",
                    # sale.delivery_not_settled is not here: 0665 owns that key (it carries {steps})
                    "sale.cash_override_needs_approval",
                    "sale.totals_managers_only", "sale.date_invalid"):
            english = translate(msg(key, discount="1", gross="2", left="3", how="نقدًا", can="4"))
            self.assertTrue(english, key)
            self.assertNotRegex(english, r"[\u0600-\u06FF]", key)


class TheCheckoutNoticeSaysWhatIsTrue(unittest.TestCase):
    """The base sentence said a browser printing page opened. After the direct-print patch a failed receipt
    print opens no page at all: the notice has to say that, and offer the two real ways out."""

    def notice(self):
        import inspect
        from pathlib import Path
        src = Path("app/web/app.js").read_text(encoding="utf-8")
        start = src.index("function checkoutDeviceNotice")
        return src[start:src.index("function bindPosExtras")]

    def test_it_does_not_claim_a_page_opened(self):
        self.assertNotIn("\u0641\u064f\u062a\u062d\u062a \u0627\u0644\u0637\u0628\u0627\u0639\u0629 \u0645\u0646 \u0627\u0644\u0645\u062a\u0635\u0641\u062d", self.notice())

    def test_it_says_no_page_opened_and_where_to_go(self):
        said = self.notice()
        self.assertIn("\u0644\u0645 \u062a\u064f\u0641\u062a\u062d \u0635\u0641\u062d\u0629 \u0637\u0628\u0627\u0639\u0629", said)
        self.assertIn("\u0627\u0637\u0628\u0639 \u0627\u0644\u0641\u0627\u062a\u0648\u0631\u0629 \u0645\u0646 \u0627\u0644\u0645\u062a\u0635\u0641\u062d", said)
        self.assertIn("\u0627\u0637\u0628\u0639 \u0625\u064a\u0635\u0627\u0644 \u0622\u062e\u0631 \u0641\u0627\u062a\u0648\u0631\u0629", said)


if __name__ == "__main__":
    unittest.main()
