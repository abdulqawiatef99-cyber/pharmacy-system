"""Item 15 (full review 15/12/2026, UI P1-4): «الرواكد» from the program's own sales.

An item with stock that has not sold for N days is listed; one sold yesterday is not; the cost column exists
only for a person with costs.read; a hospital-owned lot is never the pharmacy's dead stock."""
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from app.catalog import service as cat
from app.core import people
from app.core.errors import ValidationFailed
from app.inventory import service as inv
from app.reports import deadstock_program as dsp
from tests.test_cashier_acceptance import Base, T

PW = "Staff-Pass-2026"


class DeadStock(Base):
    def setUp(self):
        super().setUp()
        self.cd.open(self.ctx, 0)
        self.slow = cat.create_item(self.db, self.ctx, {"name_en": "Slow Cream 50g", "pack_size": 1, "public_price": 9000})
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, self.slow, "S1", (T + timedelta(days=400)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=self.slow, qty_delta=3, batch_id=b,
                              movement_type="purchase", unit_cost=Decimal("60"))

    def ids(self, rep):
        return [r["item_id"] for r in rep["rows"]]


class TestDeadStockFromProgram(DeadStock):
    def test_an_item_not_sold_shows_and_one_sold_today_does_not(self):
        self.sell()                                              # Panadol sells today
        rep = dsp.report(self.db, self.ctx, days=90)
        self.assertIn(self.slow, self.ids(rep))
        self.assertNotIn(self.pan, self.ids(rep))
        row = next(r for r in rep["rows"] if r["item_id"] == self.slow)
        self.assertEqual(row["qty"], 3)
        self.assertEqual(row["value_price"], 27000)              # 3 × 90.00, whole piasters
        self.assertEqual(row["value_cost"], 18000)               # 3 × 60.00 at cost, owner only
        self.assertIsNone(row["last_sale"])
        self.assertTrue(row["last_purchase"])

    def test_no_cost_without_costs_read(self):
        people.add_user(self.db, self.ctx, username="pharma1", full_name="Ph", password=PW, role_code="pharmacist")
        ph = self.login("pharma1", PW)
        self.assertFalse(ph.can("costs.read"))
        rep = dsp.report(self.db, ph, days=90)
        self.assertFalse(rep["show_cost"])
        self.assertNotIn("value_cost", rep)
        for r in rep["rows"]:
            self.assertNotIn("value_cost", r)

    def test_most_valuable_first(self):
        rep = dsp.report(self.db, self.ctx, days=30)
        values = [r["value_cost"] or 0 for r in rep["rows"]]
        self.assertEqual(values, sorted(values, reverse=True))

    def test_a_hospital_owned_lot_is_not_the_pharmacys_dead_stock(self):
        hosp = cat.create_item(self.db, self.ctx, {"name_en": "Hospital Only 10 amp", "pack_size": 1, "public_price": 5000})
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, hosp, "H1", (T + timedelta(days=400)).isoformat())
            self.db.execute("UPDATE batches SET owner='hospital' WHERE id=?", (b,))
            inv.post_movement(self.db, self.ctx, item_id=hosp, qty_delta=5, batch_id=b,
                              movement_type="purchase", unit_cost=Decimal("30"))
        self.assertNotIn(hosp, self.ids(dsp.report(self.db, self.ctx, days=90)))

    def test_a_voided_sale_is_not_a_sale(self):
        sale = self.sell()
        self.s.void(self.ctx, sale["id"], reason="صنف غلط اتضرب")
        self.assertIn(self.pan, self.ids(dsp.report(self.db, self.ctx, days=30)))

    def test_a_sale_on_the_old_program_inside_the_period_is_not_dead(self):
        month = T.strftime("%Y-%m")
        with mock.patch.object(dsp, "_archive_last_month", return_value=({self.slow: month}, False)):
            self.assertNotIn(self.slow, self.ids(dsp.report(self.db, self.ctx, days=30)))
        old = (T - timedelta(days=400)).strftime("%Y-%m")
        with mock.patch.object(dsp, "_archive_last_month", return_value=({self.slow: old}, False)):
            rep = dsp.report(self.db, self.ctx, days=90)
        row = next(r for r in rep["rows"] if r["item_id"] == self.slow)
        self.assertEqual(row["last_sale_old_month"], old)

    def test_an_item_with_no_cost_sorts_by_its_shelf_value(self):
        rich = cat.create_item(self.db, self.ctx, {"name_en": "Costless Big 1 vial", "pack_size": 1, "public_price": 500000})
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, rich, "C1", (T + timedelta(days=400)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=rich, qty_delta=1, batch_id=b, movement_type="opening")
        with self.db.transaction():
            self.db.execute("DELETE FROM item_costs WHERE item_id=?", (rich,))
        rep = dsp.report(self.db, self.ctx, days=90)
        self.assertEqual(self.ids(rep)[0], rich)

    def test_a_bad_period_is_refused(self):
        for bad in (0, 7, 91, True):
            with self.assertRaises(ValidationFailed):
                dsp.report(self.db, self.ctx, days=bad)


class TestDeadStockAPI(DeadStock):
    def test_the_route(self):
        from dataclasses import replace
        from starlette.testclient import TestClient
        from app import config
        from app.api.app import create_app
        from tests.helpers import OWNER_PW
        from tests.test_api import H
        app = create_app(self.db, replace(config.load(), upload_dir=self.tmp / "up", data_dir=self.tmp,
                                          backup_dir=self.tmp / "b"))
        c = TestClient(app)
        c.post("/api/auth/login", json={"username": "owner", "password": OWNER_PW}, headers=H)
        r = c.get("/api/reports/deadstock?days=90", headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn(self.slow, [x["item_id"] for x in r.json()["rows"]])
        self.assertEqual(c.get("/api/reports/deadstock?days=abc", headers=H).status_code, 422)
        self.assertEqual(c.get("/api/reports/deadstock?days=45", headers=H).status_code, 422)
