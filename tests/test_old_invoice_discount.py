"""A discount on the whole of an old E-Stock invoice, when a part of it comes back (invented data).

E-Stock writes such a discount in the invoice's head and leaves the lines as they were before it. A box of 100.00 on an invoice
with 10% off was given back for 100.00, ten more than was paid; and both boxes together were refused."""
import random
from decimal import Decimal

from app.core.errors import Conflict
from app.sales import estock_returns as er
from app.sales.cash import CashDrawer
from tests.test_estock_db_import import Base, product
from tests.test_estock_sold_unit import BOX, archive, back, sale


class TestAnInvoicesOwnDiscount(Base):
    def move(self, *invoices, docs=()):
        """An invoice: (its head's figures, the prices of its boxes)."""
        t = archive()
        for n in range(6):
            t["Products"].append(product(30 + n, str(400 + n), f"Zanitem {n} Cream", sell_price="100.0000", buy_price="70.0000"))
        for sid, (head, prices) in enumerate(invoices, 1):
            for n, price in enumerate(prices):
                sale(t, sid, 30 + n, 1, BOX, price, cost="7.0000", small=1, details_id=str(n + 1))
                if n:
                    t["Sales_header"].pop()
            total = sum(Decimal(p) for p in prices)
            t["Sales_header"][-1].update({"total_bill": f"{total}", "total_disc_per": "0.0000", "total_disc_money": "0.0000",
                                          "total_after_disc": f"{total}", "total_bill_net": f"{total}", "bill_cash": f"{total}", **head})
        for doc in docs:
            back(t, *doc)
        self.assertTrue(self.run_import(tables=t)["ok"])
        CashDrawer(self.db).open(self.ctx, 10_000_000)

    def take(self, sid, *lines):
        return er.return_items(self.db, self.ctx, str(sid), {str(n): 1 for n in lines}, reason="رجع من العميل", key=f"{sid}-{lines}")["refund"]

    def off(self, per, paid, **more):
        return {"total_disc_per": per, "total_after_disc": paid, "total_bill_net": paid, "bill_cash": paid, **more}

    def test_one_box_goes_back_for_what_was_paid_for_it_and_both_for_all_of_it(self):
        self.move((self.off("10.0000", "180.0000"), ("100.0000", "100.0000")), (self.off("10.0000", "180.0000"), ("100.0000", "100.0000")))
        self.assertEqual([l["net"] for l in er.invoice_lines(self.db, self.ctx, "1")], [9000, 9000])
        self.assertEqual(self.take(1, 1), 9000)
        self.assertEqual(self.take(1, 2), 9000)
        self.assertEqual(self.take(2, 1, 2), 18000)

    def test_a_delivery_charge_is_not_the_goods(self):
        self.move((self.off("10.0000", "90.0000", total_bill_net="105.0000", bill_cash="105.0000", bill_other_expenses="15.0000"), ("100.0000",)))
        self.assertEqual(self.take(1, 1), 9000)

    def test_a_discount_written_in_money(self):
        self.move((self.off("0.0000", "185.0000", total_disc_money="15.0000"), ("120.0000", "80.0000")))
        self.assertEqual((self.take(1, 1), self.take(1, 2)), (11100, 7400))

    def test_lines_that_carry_it_already_and_an_invoice_without_one_are_as_before(self):
        self.move((self.off("10.0000", "180.0000", total_bill="200.0000"), ("90.0000", "90.0000")), ({}, ("100.0000", "33.3300")),
                  ({"total_after_disc": "60.0000"}, ("100.0000",)))           # a head that differs and names no discount
        self.assertEqual([[l["net"] for l in er.invoice_lines(self.db, self.ctx, str(n))] for n in (1, 2, 3)], [[9000, 9000], [10000, 3333], [10000]])

    def test_a_head_whose_total_after_the_discount_was_never_filled(self):
        self.move((self.off("10.0000", "180.0000", total_after_disc="200.0000"), ("100.0000", "100.0000")),
                  (self.off("10.0000", "180.0000", total_after_disc="0.0000"), ("100.0000", "100.0000")))
        self.assertEqual([[l["net"] for l in er.invoice_lines(self.db, self.ctx, n)] for n in ("1", "2")], [[9000, 9000]] * 2)

    def test_which_of_the_two_it_is_whatever_the_head_left_empty(self):
        """200.00 less 10%. The lines before it (100.00 each) or after it (90.00 each), and each total of the head filled or not."""
        heads = [{"total_after_disc": after, "total_bill_net": net, "bill_other_expenses": other} for after, net, other in (
            ("180.0000", "180.0000", ""), ("0.0000", "180.0000", "0.0000"), ("", "180.0000", ""), ("180.0000", "195.0000", ""), ("0.0000", "195.0000", "15.0000"))]
        self.move(*[({"total_bill": "200.0000", "total_disc_per": "10.0000", **h}, (price, price)) for price in ("100.0000", "90.0000") for h in heads])
        self.assertEqual([[l["net"] for l in er.invoice_lines(self.db, self.ctx, str(n))] for n in range(1, 11)], [[9000, 9000]] * 10)

    def test_a_total_that_fits_neither_is_never_passed(self):
        self.move(({"total_disc_per": "10.0000", "total_after_disc": "0.0000", "total_bill_net": "150.0000", "bill_cash": "150.0000"}, ("100.0000", "100.0000")))
        self.assertEqual((self.take(1, 1), self.take(1, 2)), (7500, 7500))

    def test_what_e_stock_gave_back_itself_was_with_the_discount(self):
        self.move((self.off("10.0000", "180.0000"), ("100.0000", "100.0000")), docs=((1, 30, 1, "90.0000"),))
        self.assertEqual([(l["returned_units"], l["net"]) for l in er.invoice_lines(self.db, self.ctx, "1")], [(1, 9000), (0, 9000)])
        self.assertEqual(self.take(1, 2), 9000)

    def test_a_piaster_of_rounding_refuses_nobody(self):
        """Two boxes at 10.005 were paid 20.01; each alone rounds to 10.01. A refund of a pound too much is still refused."""
        self.move(({"total_after_disc": "20.0100", "total_bill_net": "20.0100", "bill_cash": "20.0100"}, ("10.0050", "10.0050")),
                  ({"total_after_disc": "19.0000", "total_bill_net": "19.0000", "bill_cash": "19.0000"}, ("10.0000", "10.0000")))
        self.assertEqual((self.take(1, 1), self.take(1, 2)), (1001, 1000))
        with self.assertRaises(Conflict) as e:
            self.take(2, 1, 2)
        self.assertEqual(e.exception.code, "refund_exceeds_received")

    def test_random_invoices_come_back_to_the_piaster(self):
        """Returned line by line in any order, the refunds add up to what was paid for the goods, and never pass it on the way."""
        rnd, invoices = random.Random(22), []
        for _ in range(60):
            prices = [f"{rnd.randint(100, 90000) / 100:.4f}" for _ in range(rnd.randint(1, 6))]
            per = rnd.choice((0, 1, 5, 7.5, 10, 12.5, 30))
            paid = (sum(map(Decimal, prices)) * (100 - Decimal(per)) / 100).quantize(Decimal("0.0001"))
            invoices.append((self.off(f"{per:.4f}", f"{paid}"), prices))
        self.move(*invoices)
        for sid, (head, prices) in enumerate(invoices, 1):
            order, got, paid = rnd.sample(range(1, len(prices) + 1), len(prices)), 0, er._piasters(Decimal(head["total_after_disc"]))
            for n in order:
                got += self.take(sid, n)
                self.assertLessEqual(got, paid)
            self.assertEqual(got, paid, (head, prices))
