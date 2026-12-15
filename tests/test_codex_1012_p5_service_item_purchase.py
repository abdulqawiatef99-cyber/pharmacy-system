"""Codex audit 10/12/2026, P5 (P1): purchase approval stocks a service item.

A service item («خدمة») has no stock: the sale screen sells it without moving any quantity. A purchase invoice
line carrying one was approved like any other line, so the approval posted a purchase movement and gave the
service a shelf balance and an average cost — stock that can never be sold and never runs out.

Synthetic data only."""
from dataclasses import replace
from datetime import date, timedelta

from app import config
from app.catalog import service as cat
from app.core.errors import DomainError
from app.purchasing.service import Purchasing
from app.core.clock import local_today
from tests.helpers import DBTestCase

FUT = (date.today() + timedelta(days=400)).isoformat()


class ServiceLineCase(DBTestCase):
    def setUp(self):
        super().setUp()
        self.p = Purchasing(self.db, replace(config.load(), upload_dir=self.tmp / "u"))
        self.sup = cat.create_supplier(self.db, self.ctx, name="مورد")
        self.service = cat.create_item(self.db, self.ctx, {"name_en": "قياس ضغط", "is_service": 1,
                                                          "public_price": 5000})

    def invoice(self, item_id, qty=3):
        inv = self.p.create_manual(self.ctx, supplier_id=self.sup)
        v = self.p.get(self.ctx, inv)["invoice"]["version"]
        self.p.update_header(self.ctx, inv, {"invoice_no": "F-S1", "invoice_date": local_today().isoformat()}, v)
        v = self.p.get(self.ctx, inv)["invoice"]["version"]
        self.p.add_line(self.ctx, inv, {"item_id": item_id, "qty": qty, "bonus_qty": 0, "unit_net_price": 1000,
                                        "line_total": 1000 * qty, "public_price": 5000}, v)
        return inv

    def stock(self, item_id):
        return self.db.one("SELECT coalesce(sum(qty),0) q FROM stock_balances WHERE item_id=?", (item_id,))["q"]


class TestServiceItemIsNeverStocked(ServiceLineCase):
    def test_approval_refuses_to_stock_a_service_item(self):
        inv = self.invoice(self.service)
        d = self.p.get(self.ctx, inv)
        with self.assertRaises(DomainError) as refused:
            self.p.approve(self.ctx, inv, d["invoice"]["version"])
        # the approval's own refusal carries the blocking line: the service-item issue is the one that stops it
        self.assertEqual(refused.exception.code, "has_blocking_issues")
        self.assertEqual([i["code"] for i in refused.exception.details["issues"]], ["service_item"])
        self.assertEqual(self.stock(self.service), 0)
        self.assertFalse(self.db.one("SELECT 1 FROM stock_movements WHERE ref_id=? AND movement_type='purchase'",
                                     (inv,)))
        self.assertIsNone(self.db.one("SELECT 1 FROM item_costs WHERE item_id=?", (self.service,)))

    def test_an_ordinary_item_on_the_same_kind_of_invoice_still_approves(self):
        """The refusal is about the service line only: a normal item is untouched by it."""
        pan = cat.create_item(self.db, self.ctx, {"name_en": "Panadol", "pack_size": 1, "public_price": 5000})
        inv = self.invoice(pan)
        d = self.p.get(self.ctx, inv)
        self.p.approve(self.ctx, inv, d["invoice"]["version"])
        self.assertEqual(self.stock(pan), 3)
