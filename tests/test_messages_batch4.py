"""Batch four: stock movements, contracts, customers and transfer proofs.

Same rule as the earlier batches: the reason goes to the log or the details, the screen gets a sentence
that says what happened, what to do and where.
"""
import unittest
from decimal import Decimal

from app.catalog import service as cat
from app.core.errors import Conflict, NotFound, ValidationFailed
from app.core.messages import MESSAGES
from app.db import new_id
from app.inventory import service as inv
from app.sales import attachments, contracts, customers
from app.sales.cash import CashDrawer
from app.sales.service import Sales
from tests.test_attachments import PNG
from tests.helpers import DBTestCase


class Messages(DBTestCase):
    def setUp(self):
        super().setUp()
        self.item = cat.create_item(self.db, self.ctx, {"name_en": "Panadol 500mg 24 tab", "public_price": 4000})
        self.other = cat.create_item(self.db, self.ctx, {"name_en": "Panadol Extra 24 tab", "public_price": 4000})

    def said(self, exc, fn, *a, **kw):
        with self.assertRaises(exc) as e:
            fn(*a, **kw)
        return str(e.exception)

    # ---- stock movements
    def test_the_quantity_is_asked_for_in_words(self):
        self.assertEqual(self.said(ValidationFailed, inv.post_movement, self.db, self.ctx,
                                   item_id=self.item, qty_delta=0, movement_type="opening",
                                   unit_cost=Decimal("20")),
                         MESSAGES["inventory.qty_invalid"]["ar"])

    def test_a_missing_branch_says_what_to_do(self):
        self.assertEqual(self.said(NotFound, inv.post_movement, self.db, self.ctx,
                                   item_id=self.item, qty_delta=1, movement_type="opening",
                                   unit_cost=Decimal("20"), branch_id="no-such-branch"),
                         MESSAGES["inventory.branch_not_found"]["ar"])

    def test_a_batch_from_another_item_is_refused_in_words(self):
        with self.db.transaction():
            batch = inv.get_or_create_batch(self.db, self.ctx, self.item, "B-1", "2027-10-31")
        self.assertEqual(self.said(NotFound, inv.post_movement, self.db, self.ctx,
                                   item_id=self.other, qty_delta=1, movement_type="opening",
                                   unit_cost=Decimal("20"), batch_id=batch),
                         MESSAGES["inventory.batch_item_mismatch"]["ar"])

    def test_the_expiry_date_says_the_shape(self):
        self.assertEqual(self.said(ValidationFailed, inv.get_or_create_batch, self.db, self.ctx,
                                   self.item, "B-2", "31/10/2027"),
                         MESSAGES["inventory.expiry_date_invalid"]["ar"])

    # ---- contracts
    def test_the_contract_needs_a_name(self):
        self.assertEqual(self.said(ValidationFailed, contracts.save, self.db, self.ctx, {"name": ""}),
                         MESSAGES["contract.name_required"]["ar"])

    def test_the_contract_discount_says_the_range(self):
        self.assertEqual(self.said(ValidationFailed, contracts.save, self.db, self.ctx,
                                   {"name": "شركة النيل", "discount_local_bp": 6000}),
                         MESSAGES["contract.discount_range"]["ar"])

    def test_linking_asks_for_the_contract(self):
        cid = Sales(self.db).create_customer(self.ctx, name="أحمد")
        self.assertEqual(self.said(ValidationFailed, contracts.link_customer, self.db, self.ctx, cid, 123),
                         MESSAGES["contract.choose"]["ar"])

    def test_a_report_without_a_period_asks_for_one(self):
        cid = contracts.save(self.db, self.ctx, {"name": "شركة النيل"})[0]["id"]
        self.assertEqual(self.said(ValidationFailed, contracts.report, self.db, self.ctx, cid, "x", "y"),
                         MESSAGES["sale.period_required"]["ar"])

    # ---- customers
    def test_clearing_the_customer_name_is_refused_in_words(self):
        cid = Sales(self.db).create_customer(self.ctx, name="أحمد")
        self.assertEqual(self.said(ValidationFailed, customers.update, self.db, self.ctx, cid, {"name": ""}),
                         MESSAGES["customer.name_required"]["ar"])

    def test_a_phone_taken_by_another_customer_says_where_to_fix_it(self):
        Sales(self.db).create_customer(self.ctx, name="أحمد", phone="01000000001")
        self.assertEqual(self.said(Conflict, Sales(self.db).create_customer, self.ctx,
                                   name="محمود", phone="01000000001"),
                         MESSAGES["customer.phone_taken"]["ar"])

    def test_a_monthly_order_with_nothing_in_stock_says_where_to_look(self):
        cid = Sales(self.db).create_customer(self.ctx, name="أحمد")
        customers.save_refill(self.db, self.ctx, cid, self.item, 1, 30)
        self.assertEqual(self.said(Conflict, customers.prepare_refill, self.db, self.ctx, cid),
                         MESSAGES["customer.nothing_in_stock"]["ar"])

    # ---- transfer proofs
    def test_a_wrong_file_type_says_what_is_accepted(self):
        self.assertEqual(self.said(ValidationFailed, attachments._sniff, b"not-an-image"),
                         MESSAGES["attach.file_type"]["ar"])

    def _proof(self):
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=self.item, qty_delta=2, movement_type="opening",
                              unit_cost=Decimal("20"))
        CashDrawer(self.db).open(self.ctx, 0)
        sale = Sales(self.db)
        sid = sale.create(self.ctx)
        line = sale.add_line(self.ctx, sid, self.item, units=1)
        findings = sale.safety_check(self.ctx, sid)
        sale.complete(self.ctx, sid, paid_cash=line["total"],
                      safety_decisions={i: "x" for i in range(len(findings))})
        out = attachments.attach(self.db, self.tmp, self.ctx, sid, PNG, "p.png")
        return out["attachments"][-1]["id"]

    def test_a_problem_needs_a_note(self):
        att = self._proof()
        self.assertEqual(self.said(ValidationFailed, attachments.review, self.db, self.ctx, att, False, " "),
                         MESSAGES["attach.problem_required"]["ar"])

    def test_the_amount_received_says_its_bounds(self):
        att = self._proof()
        self.assertEqual(self.said(ValidationFailed, attachments.review, self.db, self.ctx, att, True, None, 0),
                         MESSAGES["attach.amount_invalid"]["ar"])


class TheSourceItself(unittest.TestCase):
    def test_these_four_modules_carry_no_inline_arabic_refusal(self):
        import inspect, re
        arabic_raise = re.compile(r'(ValidationFailed|Conflict|NotFound|Forbidden)\("\s*[^"\n]*[\u0600-\u06FF]')
        for fn in (inv.post_movement, inv.get_or_create_batch, contracts.save, contracts.link_customer,
                   contracts.report, contracts.claim, customers.update, customers.check_phones,
                   customers.prepare_refill, attachments._sniff, attachments.review, attachments.transfers):
            self.assertIsNone(arabic_raise.search(inspect.getsource(fn)), fn.__name__)


if __name__ == "__main__":
    unittest.main()
