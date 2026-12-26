"""An invoice-level discount larger than the lines must never be approved: it gave a negative invoice
total, a negative supplier balance and a negative average cost (R4 review). Nor one that is equal to them: ten paid
boxes entered stock at 0.000000 and pulled the average cost of the shelf from 50.00 to 25.00, with nothing asked when the
item had never been bought through the program (review of 26/12/2026). Synthetic data only."""
from decimal import Decimal
from pathlib import Path
from unittest import mock

from app.catalog import service as cat
from app.core.errors import Conflict, ValidationFailed
from app.inventory import adjust, service as inv
from app.procurement import suppliers as sup
from app.purchasing import validation
from app.purchasing.service import Purchasing
from app.sales.service import local_today
from tests.helpers import DBTestCase

WEB = Path(__file__).resolve().parents[1] / "app" / "web"


class _Draft(DBTestCase):
    """An invoice of one line, 160.00, waiting for its discount."""

    def setUp(self):
        super().setUp()
        self.p = Purchasing(self.db)
        self.item = cat.create_item(self.db, self.ctx, {"name_en": "Panadol 500mg 24 tab", "pack_size": 2,
                                                        "public_price": 4000})
        self.sup = cat.create_supplier(self.db, self.ctx, name="مورد")
        self.inv = self.p.create_manual(self.ctx, supplier_id=self.sup)
        v = self.p.get(self.ctx, self.inv)["invoice"]["version"]
        d = self.p.add_line(self.ctx, self.inv, {"item_id": self.item, "qty": 5, "public_price": 4000,
                                                 "discount_bp": 2000, "batch_no": "X1",
                                                 "expiry_date": "12/2029"}, v)      # 5 x 32.00 = 160.00
        self.version = d["invoice"]["version"]

    def header(self, **changes):
        d = self.p.update_header(self.ctx, self.inv, {"invoice_no": "77", "invoice_date": local_today().isoformat(),
                                                      **changes}, self.version)
        self.version = d["invoice"]["version"]
        return d


class TestExtraDiscountAboveLines(_Draft):
    def assert_nothing_posted(self):
        self.assertEqual(self.p.get(self.ctx, self.inv)["invoice"]["status"], "draft")
        self.assertEqual(sup.balance(self.db, self.ctx.org_id, self.sup), 0)
        self.assertEqual(inv.stock_for_item(self.db, self.ctx, self.item)["total_qty"], 0)

    def test_discount_above_the_lines_blocks_approval(self):
        d = self.header(extra_discount=5000000)
        errors = [i for i in d["issues"] if i["level"] == "error"]
        self.assertEqual([i["code"] for i in errors], ["extra_discount_too_large"])
        self.assertFalse(d["can_approve"])
        with self.assertRaises(Conflict) as e:
            self.p.approve(self.ctx, self.inv, self.version)
        self.assertEqual(e.exception.code, "has_blocking_issues")
        self.assert_nothing_posted()

    def test_it_cannot_be_acknowledged_away(self):
        self.assertNotIn("extra_discount_too_large", validation.ACKNOWLEDGEABLE)
        self.assertNotIn("negative_total", validation.ACKNOWLEDGEABLE)

    def test_approve_itself_refuses_a_negative_total(self):
        """Second line of defence: even if validation let it through."""
        self.header(extra_discount=5000000)
        with mock.patch("app.purchasing.service.validation.blocking", return_value=[]):
            with self.assertRaises(Conflict) as e:
                self.p.approve(self.ctx, self.inv, self.version)
        self.assertEqual(e.exception.code, "negative_total")
        self.assert_nothing_posted()

    def test_discount_below_the_lines_is_still_fine(self):
        d = self.header(extra_discount=6000)
        self.assertEqual([i for i in d["issues"] if i["level"] == "error"], [])
        d = self.p.approve(self.ctx, self.inv, self.version)
        self.assertEqual(d["invoice"]["computed_total"], 10000)
        self.assertEqual(sup.balance(self.db, self.ctx.org_id, self.sup), 10000)
        self.assertEqual(Decimal(inv.stock_for_item(self.db, self.ctx, self.item)["avg_cost"]), Decimal("10"))


class TestADiscountThatLeavesNothing(_Draft):
    """The whole of the lines taken by the invoice's own discount: what was paid for would stand at no cost."""

    def setUp(self):
        super().setUp()
        with self.db.transaction():                       # on the shelf since the old program, never bought through this one
            lot = inv.get_or_create_batch(self.db, self.ctx, self.item, "OLD", "2029-06-30")
            inv.post_movement(self.db, self.ctx, item_id=self.item, qty_delta=10, batch_id=lot, movement_type="opening", unit_cost=Decimal("18"))

    def shelf(self):
        s = inv.stock_for_item(self.db, self.ctx, self.item)
        return s["total_qty"], Decimal(s["avg_cost"])

    def assert_nothing_posted(self):
        self.assertEqual(self.p.get(self.ctx, self.inv)["invoice"]["status"], "draft")
        self.assertEqual((self.shelf(), sup.balance(self.db, self.ctx.org_id, self.sup)), ((10, Decimal("18")), 0))
        self.assertEqual(self.db.all("SELECT 1 FROM supplier_ledger"), [])

    def test_it_is_said_on_the_invoice_and_refused(self):
        d = self.header(extra_discount=16000)
        self.assertEqual([(i["code"], i["field"]) for i in d["issues"] if i["level"] == "error"], [("discount_takes_all", "extra_discount")])
        self.assertFalse(d["can_approve"])
        with self.assertRaises(Conflict) as e:
            self.p.approve(self.ctx, self.inv, self.version)
        self.assertEqual((e.exception.code, e.exception.message), ("has_blocking_issues", validation.MESSAGES["discount_takes_all"]))
        self.assert_nothing_posted()
        self.assertIn('"' + validation.MESSAGES["discount_takes_all"] + '":', (WEB / "i18n-en.js").read_text(encoding="utf-8"))
        with self.assertRaises(ValidationFailed):         # no reason lets it through, as no reason lets a line at no price through
            self.p.acknowledge(self.ctx, self.inv, "discount_takes_all", "بضاعة مجانية", None, self.version)

    def test_the_approval_refuses_it_by_itself(self):
        self.header(extra_discount=16000)
        with mock.patch("app.purchasing.service.validation.blocking", return_value=[]), self.assertRaises(Conflict) as e:
            self.p.approve(self.ctx, self.inv, self.version)
        self.assertEqual(e.exception.code, "discount_takes_all")
        self.assert_nothing_posted()

    def test_a_piaster_shared_by_so_many_units_that_each_costs_nothing(self):
        """0.01 over 25,000 units is 0.0000004 a unit: written as 0.000000, which is no cost too."""
        many = cat.create_item(self.db, self.ctx, {"name_en": "Synthetic sachets 2500", "pack_size": 2500, "public_price": 9000})
        i = self.p.create_manual(self.ctx, supplier_id=self.sup)
        v = self.p.add_line(self.ctx, i, {"item_id": many, "qty": 10, "public_price": 9000, "unit_net_price": 8000, "batch_no": "M1",
                                          "expiry_date": "12/2029"}, None)["invoice"]["version"]
        v = self.p.update_header(self.ctx, i, {"invoice_no": "78", "extra_discount": 79999}, v)["invoice"]["version"]
        with self.assertRaises(Conflict) as e:
            self.p.approve(self.ctx, i, v)
        self.assertEqual(e.exception.code, "discount_takes_all")
        self.assertEqual(self.p.get(self.ctx, i)["invoice"]["status"], "draft")
        self.assertEqual(inv.stock_for_item(self.db, self.ctx, many)["total_qty"], 0)

    def test_goods_at_no_price_that_pay_their_tax_cost_their_tax(self):
        """As before: 160.00 of boxes, all of it discounted, and a tax of 22.40 on the invoice: ten units at 2.24."""
        d = self.header(extra_discount=16000, extra_tax=2240)
        self.assertEqual([i["code"] for i in d["issues"] if i["level"] == "error"], [])
        self.p.approve(self.ctx, self.inv, self.version)
        self.assertEqual(self.shelf(), (20, Decimal("10.12")))                      # (10 x 18.00 + 10 x 2.24) / 20
        self.assertEqual(sup.balance(self.db, self.ctx.org_id, self.sup), 2240)

    def test_what_is_really_free_has_its_two_ways(self):
        """The two that the words name: the bonus beside the paid boxes of the same item, and the correction of the stock."""
        line = self.p.get(self.ctx, self.inv)["lines"][0]
        self.version = self.p.update_line(self.ctx, self.inv, line["id"], {"bonus_qty": 5}, self.version)["invoice"]["version"]
        d = self.header(extra_discount=0)
        self.assertEqual([i["code"] for i in d["issues"] if i["level"] == "error"], [])
        self.p.approve(self.ctx, self.inv, self.version)
        self.assertEqual(self.shelf(), (30, Decimal("11.333333")))                  # (10 x 18.00 + 160.00) / 30: ten paid and ten free units
        adjust.adjust(self.db, self.ctx, self.item, qty_delta=2, reason="found", note="هدية من المورد", new_batch={"batch_no": "GIFT", "expiry": "12/2029"})
        self.assertEqual(self.shelf(), (32, Decimal("11.333333")))
        self.assertEqual(sup.balance(self.db, self.ctx.org_id, self.sup), 16000)

    def test_an_invoice_approved_so_by_an_older_version_is_a_record(self):
        """Nothing is asked of it any more: it is shown as it was approved, with no fault that nobody can correct."""
        self.header(extra_discount=16000)
        with mock.patch.object(validation, "nothing_left", return_value=False):
            self.p.approve(self.ctx, self.inv, self.version)
        d = self.p.get(self.ctx, self.inv)
        self.assertEqual((d["invoice"]["status"], d["invoice"]["computed_total"]), ("approved", 0))
        self.assertNotIn("discount_takes_all", [i["code"] for i in d["issues"]])
