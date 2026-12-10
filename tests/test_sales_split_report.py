"""Sales split through the owner report endpoint and real sale/return services."""
from datetime import timedelta

from app.core import people
from app.sales.service import local_day_bounds, local_today
from tests.test_api import APICase, H
from tests.test_cashier_acceptance import Base
from tests.test_money_wiring import WiringCase

PATH = "/api/reports/owner/sales-split"


class TestSalesSplitReport(Base):
    def test_delivery_store_partial_return_void_and_unknown_cost(self):
        from app.reports.sales_split import report

        self.cd.open(self.ctx, 10000)
        delivery = self.sell(units=2)
        # Classification depends on the delivery row, even if the legacy kind disagrees.
        store = self.sell(units=2)
        with self.db.transaction():
            self.db.execute("INSERT INTO sale_deliveries(sale_id, org_id) VALUES (?,?)",
                            (delivery["id"], self.ctx.org_id))
        self.s.return_items(self.ctx, store["id"], {store["lines"][0]["id"]: 1},
                            refund_method="cash", reason="Partial return")
        voided = self.sell()
        self.s.void(self.ctx, voided["id"], "Cancelled invoice")
        unknown = self.sell(units=1)
        with self.db.transaction():
            self.db.execute("UPDATE sales SET kind='delivery' WHERE id=?", (store["id"],))
            self.db.execute("UPDATE sale_allocations SET unit_cost=NULL WHERE sale_line_id=?",
                            (unknown["lines"][0]["id"],))

        today = local_today().isoformat()
        result = report(self.db, self.ctx, today, today)
        self.assertEqual(result["delivery"], {
            "invoices": 1, "net_sales": 4000, "average_invoice": 4000, "cash": 4000,
            "card": 0, "transfer": 0, "credit": 0, "gross_profit": 1000, "unknown_cost_lines": 0,
        })
        self.assertEqual(result["in_pharmacy"], {
            "invoices": 2, "net_sales": 4000, "average_invoice": 2000, "cash": 4000,
            "card": 0, "transfer": 0, "credit": 0, "gross_profit": 500, "unknown_cost_lines": 1,
        })
        self.assertEqual(result["total"], {
            "invoices": 3, "net_sales": 8000, "average_invoice": 2667, "cash": 8000,
            "card": 0, "transfer": 0, "credit": 0, "gross_profit": 1500, "unknown_cost_lines": 1,
        })

    def test_partial_return_of_a_line_sold_from_two_lots(self):
        # Codex P1 on #765: a line allocated across two lots and partly returned, read with costs.read. The report
        # read the allocation rows as sqlite rows and the return valuation needs dicts: it raised before the fix.
        from decimal import Decimal
        from app.inventory import service as inv
        from app.reports.sales_split import report

        with self.db.transaction():
            expiry = (local_today() + timedelta(days=800)).isoformat()
            b2 = inv.get_or_create_batch(self.db, self.ctx, self.pan, "B2", expiry)
            inv.post_movement(self.db, self.ctx, item_id=self.pan, qty_delta=10, batch_id=b2,
                              movement_type="purchase", unit_cost=Decimal("16"))
        self.cd.open(self.ctx, 0)
        self.sell(units=19)                                           # B1 (cost 15) left with one unit
        two = self.sell(units=2)                                      # one unit from B1, one from B2 (cost 16)
        lots = self.db.all("SELECT count(*) n FROM sale_allocations WHERE sale_line_id=?", (two["lines"][0]["id"],))
        self.assertEqual(lots[0]["n"], 2)
        self.s.return_items(self.ctx, two["id"], {two["lines"][0]["id"]: 1}, refund_method="cash",
                            reason="Partial return")
        cost = sum(Decimal(str(a["unit_cost"])) * (a["qty_base"] - a["returned_qty"]) for a in self.db.all(
            "SELECT unit_cost, qty_base, returned_qty FROM sale_allocations"))   # EGP per unit, both sales
        today = local_today().isoformat()
        row = report(self.db, self.ctx, today, today)["in_pharmacy"]
        self.assertEqual((row["invoices"], row["net_sales"]), (2, 19 * 2000 + 2000))
        self.assertEqual(row["gross_profit"], 40000 - int((cost * 100).quantize(Decimal(1), "ROUND_HALF_UP")))
        self.assertEqual(row["unknown_cost_lines"], 0)

    def test_local_day_bounds(self):
        from app.reports.sales_split import report

        self.cd.open(self.ctx, 0)
        first, next_day = self.sell(), self.sell()
        today = local_today()
        with self.db.transaction():
            for sale, stamp in zip((first, next_day), local_day_bounds(today)):
                self.db.execute("UPDATE sales SET completed_at=? WHERE id=?", (stamp, sale["id"]))
        result = report(self.db, self.ctx, today.isoformat(), today.isoformat())
        self.assertEqual(result["total"]["invoices"], 1)


class TestSalesSplitAPI(APICase):
    def test_period_defaults_and_limit(self):
        self.http_login()
        today = local_today()
        response = self.c.get(PATH, headers=H)
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual((result["from"], result["to"]),
                         (today.replace(day=1).isoformat(), today.isoformat()))
        self.assertEqual(result["total"]["invoices"], 0)
        for offset, status in ((91, 200), (92, 422)):
            response = self.c.get(PATH, params={"from": today - timedelta(days=offset), "to": today}, headers=H)
            self.assertEqual(response.status_code, status, response.text)
        response = self.c.get(PATH, params={"from": today.strftime("%Y%m%d"), "to": today}, headers=H)
        self.assertEqual(response.status_code, 422)

    def test_requires_sales_totals(self):
        password = "Staff-Pass-2026"
        people.add_user(self.db, self.ctx, username="asst1", full_name="Assistant",
                        password=password, role_code="assistant")
        self.http_login("asst1", password)
        self.assertEqual(self.c.get(PATH, headers=H).status_code, 403)

    def test_profit_requires_costs_permission(self):
        from dataclasses import replace
        from app.reports.sales_split import report

        ctx = replace(self.ctx, permissions=frozenset({"sales.totals"}))
        result = report(self.db, ctx)
        self.assertNotIn("gross_profit", result["total"])
        self.assertNotIn("unknown_cost_lines", result["total"])


class TestSalesSplitTenders(WiringCase):
    def test_net_tenders_after_split_refund(self):
        customer = self.call("POST", "/api/customers", 201,
                             json={"name": "Synthetic customer", "credit_limit": 10000})["id"]
        sale = self.sell(self.pan, units=2, customer=customer, payments=[
            {"method": "cash", "amount": 500},
            {"method": "card", "amount": 1500, "channel_id": self.card_ch},
            {"method": "transfer", "amount": 1000, "channel_id": self.tr_ch},
            {"method": "credit", "amount": 1000},
        ])
        sale = sale.get("sale", sale)
        self.call("POST", f"/api/sales/{sale['id']}/return", json={
            "lines": {sale["lines"][0]["id"]: 1}, "refund_method": "original", "reason": "Partial return",
        })
        row = self.call("GET", PATH)["in_pharmacy"]
        self.assertEqual(row["invoices"], 1)
        self.assertEqual(row["net_sales"], 2000)
        self.assertEqual({method: row[method] for method in ("cash", "card", "transfer", "credit")},
                         {"cash": 0, "card": 0, "transfer": 1000, "credit": 1000})
