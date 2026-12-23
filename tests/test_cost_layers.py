"""The cost of the box that left (ADR-032): layers for each lot, switched off as they ship.

Off: no layer is written, and every row and figure is the moving average's. On: what leaves a lot takes from the lot's
layers, the first that arrived first; a line that ate two layers is two rows of `sale_allocations`; what comes back goes to
the layers it had left. Invented items and prices only.
"""
from __future__ import annotations

import json
import re
import unittest
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from app.catalog import repack, service as cat
from app.core.errors import DomainError
from app.finance import expenses
from app.inventory import adjust, expired_bulk, layers, service as inv
from app.inventory.counting import Counting
from app.procurement import returns
from app.purchasing.service import Purchasing
from app.reports import expiry as expiry_report, service as reports
from app.sales.cash import CashDrawer
from app.sales.service import Sales
from tests.helpers import DBTestCase, today

ROOT = Path(__file__).resolve().parent.parent
FAR = date.today() + timedelta(days=900)
D = Decimal


def month_year(day: date) -> str:
    return day.strftime("%m/%Y")


class Case(DBTestCase):
    def setUp(self):
        super().setUp()
        self.s, self.p = Sales(self.db), Purchasing(self.db)
        CashDrawer(self.db).open(self.ctx, 5_000_000)
        self.sup = cat.create_supplier(self.db, self.ctx, name="مورد تجربة أ")
        self.sup2 = cat.create_supplier(self.db, self.ctx, name="مورد تجربة ب")
        self.no = 0

    def open_now(self):
        """The switch pressed, and its first day already here."""
        self.assertEqual(layers.choose(self.db, self.ctx, True)["state"], "kept")
        with self.db.transaction():
            self.db.execute("UPDATE org_settings SET value=? WHERE org_id=? AND key=?",
                            (json.dumps({"from": date.today().replace(day=1).isoformat()}), self.ctx.org_id, layers.KEY))
        self.assertTrue(layers.on(self.db, self.ctx.org_id))

    def item(self, name="Layerin Tab", price=10000, pack=1):
        return cat.create_item(self.db, self.ctx, {"name_en": name, "pack_size": pack, "public_price": price})

    def buy(self, item, boxes, net, *, lot="L1", expiry=FAR, price=10000, bonus=0, supplier=None):
        """An approved purchase invoice of one line: `net` piasters a box."""
        self.no += 1
        i = self.p.create_manual(self.ctx, supplier_id=supplier or self.sup)
        v = lambda: self.p.get(self.ctx, i)["invoice"]["version"]     # noqa: E731
        self.p.update_header(self.ctx, i, {"invoice_no": f"T{self.no}", "invoice_date": date.today().isoformat()}, v())
        self.p.add_line(self.ctx, i, {"item_id": item, "qty": boxes, "bonus_qty": bonus, "public_price": price,
                                      "discount_bp": (price - net) * 10000 // price, "unit_net_price": net, "line_total": boxes * net, "batch_no": lot,
                                      "expiry_date": month_year(expiry)}, v())
        self.p.approve(self.ctx, i, v())
        return i

    def sell(self, item, units, **line):
        sid = self.s.create(self.ctx)
        d = self.s.add_line(self.ctx, sid, item, units=units, **line)
        return self.finish(sid, d["total"])

    def finish(self, sid, total):
        f = self.s.safety_check(self.ctx, sid)
        return self.s.complete(self.ctx, sid, payments=[{"method": "cash", "amount": total}],
                               safety_decisions={i: "ok" for i in range(len(f))})

    def costs(self, sale):
        """What the sale's lines were written at: [(units, cost)]."""
        return [(r["qty_base"], r["unit_cost"]) for r in self.db.all(
            "SELECT a.qty_base, a.unit_cost FROM sale_allocations a JOIN sale_lines l ON l.id=a.sale_line_id WHERE l.sale_id=?"
            " ORDER BY l.line_no, a.rowid", (sale["id"],))]

    def left(self, item):
        """The item's open layers: [(units left, cost)] in the order they would go, lot by lot."""
        return [(r["qty_left"], r["unit_cost"]) for r in self.db.all(
            "SELECT l.qty_left, l.unit_cost FROM cost_layers l LEFT JOIN batches b ON b.id=nullif(l.batch_key,'')"
            " WHERE l.item_id=? AND l.qty_left>0 ORDER BY b.expiry_date IS NULL, b.expiry_date, l.id", (item,))]

    def shelf_cost(self, item):
        r = self.db.one("SELECT avg_cost FROM item_costs WHERE item_id=?", (item,))
        return r["avg_cost"] if r else None

    def lot(self, item, no="L1"):
        return self.db.one("SELECT id FROM batches WHERE item_id=? AND batch_no=?", (item, no))["id"]

    def profit(self):
        return expenses.profit(self.db, self.ctx, today(), today())

    def sound(self):
        """The layers say what the ledger says, and the ledger alone gives the same rows."""
        self.assertEqual(layers.problems(self.db, self.ctx.org_id), [])
        self.assertEqual(inv.verify_balances(self.db, self.ctx.org_id), [])
        kept = self.rows()
        with self.db.transaction():
            layers.fill(self.db, self.ctx.org_id)
        self.assertEqual(self.rows(), kept)

    def rows(self):
        """Both tables, lot by lot, with no number that says only when a row was written."""
        out = {}
        at = {}
        for l in self.db.all("SELECT * FROM cost_layers WHERE org_id=? ORDER BY id", (self.ctx.org_id,)):
            lot = out.setdefault((l["branch_id"], l["item_id"], l["batch_key"]), {"layers": [], "takes": []})
            at[l["id"]] = (lot, len(lot["layers"]))
            lot["layers"].append((l["movement_id"], l["qty"], l["unit_cost"], l["basis"], l["qty_left"]))
        for t in self.db.all("SELECT * FROM cost_takes WHERE org_id=? ORDER BY id", (self.ctx.org_id,)):
            lot, n = at[t["layer_id"]]
            lot["takes"].append((t["movement_id"], n, t["qty"], t["unit_cost"], t["estimated"]))
        return out


class TestThreeEqualBoxes(Case):
    """Bought at 20%, 10% and 30% off 100.00: 80.00, 90.00 and 70.00."""

    def setUp(self):
        super().setUp()
        self.x = self.item()

    def buy_three(self, lots=("L1", "L1", "L1"), days=(900, 900, 900)):
        for net, lot, d in zip((8000, 9000, 7000), lots, days):
            self.buy(self.x, 1, net, lot=lot, expiry=date.today() + timedelta(days=d))

    def test_today_all_three_cost_the_average(self):
        self.buy_three()
        sale = self.sell(self.x, 2)
        self.assertEqual(self.costs(sale), [(2, "80.000000")])
        self.assertEqual(self.db.one("SELECT count(*) n FROM cost_layers")["n"], 0)
        self.assertEqual(self.db.one("SELECT count(*) n FROM cost_takes")["n"], 0)

    def test_two_sold_one_back_one_broken(self):
        self.open_now()
        self.buy_three()
        self.assertEqual(self.left(self.x), [(1, "80.000000"), (1, "90.000000"), (1, "70.000000")])
        self.assertEqual(self.shelf_cost(self.x), "80.000000")

        sale = self.sell(self.x, 2)
        self.assertEqual(self.costs(sale), [(1, "80.000000"), (1, "90.000000")])       # a row for each layer, never one figure
        self.assertEqual(self.left(self.x), [(1, "70.000000")])
        self.assertEqual((self.profit()["cost"], self.profit()["gross_profit"]), (17000, 3000))

        self.s.return_items(self.ctx, sale["id"], {sale["lines"][0]["id"]: 1}, refund_method="cash", reason="رجع علبة")
        self.assertEqual(self.left(self.x), [(1, "90.000000"), (1, "70.000000")])       # the last one taken, to its own layer
        self.assertEqual((self.profit()["cost"], self.profit()["gross_profit"]), (8000, 2000))

        broken = adjust.adjust(self.db, self.ctx, self.x, qty_delta=-1, batch_id=self.lot(self.x), reason="damaged")
        self.assertEqual(broken["value"], -9000)
        self.assertEqual(self.left(self.x), [(1, "70.000000")])
        self.assertEqual(self.shelf_cost(self.x), "70.000000")
        report = adjust.loss_report(self.db, self.ctx, today(), today())
        self.assertEqual(report["total"], -9000)
        self.assertEqual(reports.stock_report(self.db, self.ctx)["value_cost"], 7000)
        # 80 + 90 + 70 were paid: 80 sold, 90 broken, 70 on the shelf
        self.assertEqual(self.profit()["cost"] - report["total"] + 7000, 24000)
        self.sound()

    def test_each_expiry_is_its_own_lot(self):
        self.open_now()
        self.buy_three(lots=("A", "B", "C"), days=(900, 500, 700))     # 90.00 expires first, then 70.00, then 80.00
        sale = self.sell(self.x, 2)
        self.assertEqual(self.costs(sale), [(1, "90.000000"), (1, "70.000000")])
        self.assertEqual(self.left(self.x), [(1, "80.000000")])
        self.sound()

    def test_the_whole_invoice_cancelled_goes_back_where_it_was(self):
        self.open_now()
        self.buy_three()
        before = self.left(self.x)
        sale = self.sell(self.x, 3)
        self.assertEqual(self.left(self.x), [])
        self.s.void(self.ctx, sale["id"], "اتعملت بالغلط")
        self.assertEqual(self.left(self.x), before)
        self.assertEqual(self.profit()["cost"], 0)
        self.sound()

    def test_boxes_bought_at_one_cost_stay_one_row(self):
        self.open_now()
        for _ in range(3):
            self.buy(self.x, 2, 8000)
        sale = self.sell(self.x, 5)
        self.assertEqual(self.costs(sale), [(5, "80.000000")])
        self.assertEqual(self.left(self.x), [(1, "80.000000")])
        self.s.return_items(self.ctx, sale["id"], {sale["lines"][0]["id"]: 2}, refund_method="cash", reason="رجع علبتين")
        self.assertEqual(self.left(self.x), [(1, "80.000000"), (2, "80.000000")])       # the layers they left, not the first
        self.sound()

    def test_free_boxes_share_what_was_paid(self):
        self.open_now()
        self.buy(self.x, 4, 9000, bonus=2)                                             # 360.00 for six boxes
        self.buy(self.x, 1, 7000)
        sale = self.sell(self.x, 7)
        self.assertEqual(self.costs(sale), [(6, "60.000000"), (1, "70.000000")])
        self.assertEqual(self.profit()["cost"], 43000)
        self.sound()


if __name__ == "__main__":
    unittest.main()
