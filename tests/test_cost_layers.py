"""The cost of the box that left (ADR-032): layers for each lot, switched off as they ship.

Off: no layer is written, and every row and figure is the moving average's. On: what leaves a lot takes from the lot's
layers, the first that arrived first; a line that ate two layers is two rows of `sale_allocations`; what comes back goes to
the layers it had left. Invented items and prices only.
"""
from __future__ import annotations

import json
import re
import unittest
from dataclasses import replace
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
        for x in self.p.get(self.ctx, i)["issues"]:                    # a price or a quantity that asks for a written reason
            if x["level"] == "error":
                self.p.acknowledge(self.ctx, i, x["code"], "سعر تجربة", x["line_id"], v())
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


class TestTheSwitch(Case):
    def day(self, y, m, d):
        return patch("app.core.clock.local_today", return_value=date(y, m, d))

    def test_from_the_first_of_a_month(self):
        x = self.item()
        self.buy(x, 1, 8000)
        self.buy(x, 1, 9000)
        with self.day(2031, 1, 15):
            self.assertEqual(layers.status(self.db, self.ctx.org_id)["state"], "off")
            self.assertIsNone(layers.first_day(self.db, self.ctx.org_id))
            self.assertEqual(layers.choose(self.db, self.ctx, True), {"state": "kept", "from": "2031-02-01", "until": None})
            self.assertEqual(self.left(x), [(1, "80.000000"), (1, "90.000000")])       # filled from the ledger that day
            sale = self.sell(x, 1)                                                     # kept from here on, and not read yet
            self.assertEqual(self.costs(sale), [(1, "85.000000")])
            self.assertEqual(self.left(x), [(1, "90.000000")])
            self.assertEqual(self.shelf_cost(x), "85.000000")
            self.sound()
        with self.day(2031, 1, 31):
            self.assertFalse(layers.on(self.db, self.ctx.org_id))
        with self.day(2031, 2, 1):
            self.assertTrue(layers.on(self.db, self.ctx.org_id))
            sale = self.sell(x, 1)
            self.assertEqual(self.costs(sale), [(1, "90.000000")])
            begun = json.loads(self.db.one("SELECT after_json FROM audit_log WHERE action='settings.cost_per_lot_begun'")["after_json"])
            self.assertEqual((D(begun["average"]), D(begun["layers"])), (85, 90))         # the shelf's step that day, told apart
            self.assertEqual(layers.first_day(self.db, self.ctx.org_id), {"day": "2031-02-01", "step": 5, "back": 0})
            self.assertEqual(layers.choose(self.db, self.ctx, False), {"state": "on", "from": "2031-02-01", "until": "2031-03-01"})
            self.assertTrue(layers.on(self.db, self.ctx.org_id))                         # one month is never costed two ways
        with self.day(2031, 3, 1):
            self.assertEqual(layers.status(self.db, self.ctx.org_id)["state"], "off")
            self.buy(x, 1, 6000)
            n = self.db.one("SELECT count(*) n FROM cost_layers")["n"]
            self.assertEqual(n, 2)                                                      # off again: nothing is written
            self.assertEqual(layers.choose(self.db, self.ctx, True)["from"], "2031-04-01")
            self.assertEqual(self.left(x), [(1, "60.000000")])                         # and made again from the ledger
            self.sound()

    def test_dropped_before_it_begins(self):
        with self.day(2031, 1, 15):
            layers.choose(self.db, self.ctx, True)
            self.assertEqual(layers.choose(self.db, self.ctx, False)["state"], "off")
        with self.day(2031, 2, 2):
            x = self.item()
            self.buy(x, 1, 8000)
            self.assertEqual(self.db.one("SELECT count(*) n FROM cost_layers")["n"], 0)

    def test_closing_can_be_taken_back(self):
        with self.day(2031, 1, 15):
            layers.choose(self.db, self.ctx, True)
        with self.day(2031, 2, 10):
            self.assertEqual(layers.choose(self.db, self.ctx, False)["until"], "2031-03-01")
            self.assertIsNone(layers.choose(self.db, self.ctx, True)["until"])
        with self.day(2031, 3, 5):
            self.assertTrue(layers.on(self.db, self.ctx.org_id))

    def test_a_december_choice_begins_in_january(self):
        with self.day(2026, 12, 23):
            self.assertEqual(layers.choose(self.db, self.ctx, True)["from"], "2027-01-01")

    def test_who_is_not_the_owner_is_refused(self):
        from app.core import people
        people.add_user(self.db, self.ctx, username="boss", full_name="مدير", password="Boss-Pass-2026", role_code="manager")
        boss = self.login("boss", "Boss-Pass-2026")
        for his in (boss, replace(boss, permissions=boss.permissions | {"settings.manage"})):      # given the settings too
            with self.assertRaises(DomainError) as no:
                layers.choose(self.db, his, True)
        self.assertEqual(no.exception.code, "owner_only")
        self.assertEqual(layers.status(self.db, self.ctx.org_id)["state"], "off")

    def test_a_sale_of_before_comes_back_at_what_it_was_charged(self):
        """The profit gives back the 85.00 it was charged; the box goes back to its own layer of 80.00."""
        x = self.item()
        self.buy(x, 1, 8000)
        self.buy(x, 1, 9000)
        sale = self.sell(x, 1)
        self.assertEqual(self.costs(sale), [(1, "85.000000")])
        self.open_now()
        self.assertEqual(self.left(x), [(1, "90.000000")])
        self.s.return_items(self.ctx, sale["id"], {sale["lines"][0]["id"]: 1}, refund_method="cash", reason="رجع علبة")
        self.assertEqual(self.left(x), [(1, "80.000000"), (1, "90.000000")])
        self.assertEqual((self.profit()["cost"], self.profit()["gross_profit"]), (0, 0))
        change = layers.first_day(self.db, self.ctx.org_id)                 # 5.00 up that day, 5.00 down when the box came back
        self.assertEqual((change["step"], change["back"]), (5, -5))
        self.sound()

    def test_another_pharmacy_keeps_its_own_way(self):
        self.open_now()
        _, other = self.second_tenant()
        self.assertFalse(layers.on(self.db, other.org_id))
        y = cat.create_item(self.db, other, {"name_en": "Otherin", "pack_size": 1, "public_price": 5000})
        with self.db.transaction():
            inv.post_movement(self.db, other, item_id=y, qty_delta=3, movement_type="opening", unit_cost=D("10"))
        self.assertEqual(self.db.one("SELECT count(*) n FROM cost_layers WHERE org_id=?", (other.org_id,))["n"], 0)


class TestWhatLeavesAndComesBack(Case):
    def setUp(self):
        super().setUp()
        self.open_now()
        self.x = self.item()

    def test_a_cancelled_purchase_takes_its_own_boxes(self):
        first = self.buy(self.x, 3, 8000)
        second = self.buy(self.x, 3, 9000)
        self.sell(self.x, 2)                                         # two of the first
        with self.assertRaises(DomainError):                         # partly sold: refused, as today, and nothing moved
            self.p.cancel(self.ctx, first, "الفاتورة غلط", None)
        self.assertEqual(self.left(self.x), [(1, "80.000000"), (3, "90.000000")])
        self.p.cancel(self.ctx, second, "الفاتورة غلط", None)
        self.assertEqual(self.left(self.x), [(1, "80.000000")])
        self.assertEqual(self.shelf_cost(self.x), "80.000000")       # and not a figure no purchase ever had
        self.sound()

    def test_a_cancel_never_leaves_a_cost_nobody_paid(self):
        """Ten at 30.00, ten at 10.00, nine sold, the second invoice cancelled: the arithmetic of the average said 120.00."""
        self.buy(self.x, 10, 3000)
        second = self.buy(self.x, 10, 1000, lot="L2")
        self.sell(self.x, 9)
        self.p.cancel(self.ctx, second, "الفاتورة غلط", None)
        self.assertEqual((self.left(self.x), self.shelf_cost(self.x)), ([(1, "30.000000")], "30.000000"))
        self.assertEqual(self.profit()["cost"], 27000)
        self.sound()

    def test_a_supplier_takes_back_the_box_he_sold(self):
        self.buy(self.x, 2, 8000)
        self.buy(self.x, 2, 9000, supplier=self.sup2)
        returns.create(self.db, self.ctx, self.sup2, [{"item_id": self.x, "batch_id": self.lot(self.x), "qty_base": 1,
                                                      "reason": "damaged"}])
        self.assertEqual(self.left(self.x), [(2, "80.000000"), (1, "90.000000")])
        out = self.db.one("SELECT unit_cost FROM stock_movements WHERE movement_type='supplier_return'")
        self.assertEqual(out["unit_cost"], "90.000000")
        self.assertEqual(adjust.loss_report(self.db, self.ctx, today(), today())["returned_to_suppliers"], -9000)
        self.sound()

    def test_less_on_the_shelf_and_more(self):
        self.buy(self.x, 1, 8000)
        self.buy(self.x, 2, 9000)
        b = self.lot(self.x)
        self.assertEqual(adjust.adjust(self.db, self.ctx, self.x, qty_delta=-2, batch_id=b, reason="lost")["value"], -17000)
        # one removal from two layers is told as their sum, not as twice a rounded mean
        self.assertEqual(adjust.loss_report(self.db, self.ctx, today(), today())["total"], -17000)
        self.assertEqual(adjust.adjust(self.db, self.ctx, self.x, qty_delta=1, batch_id=b, reason="found")["value"], 9000)
        self.assertEqual(self.left(self.x), [(1, "90.000000"), (1, "90.000000")])
        self.assertEqual(self.db.one("SELECT basis FROM cost_layers ORDER BY id DESC LIMIT 1")["basis"], "estimate")
        self.sound()

    def test_a_half_piaster_is_rounded_once(self):
        """Three units worth 2.5 piasters from two layers: 3 in the audit and 3 in the report. Three times the mean the ledger
        can hold (six decimals) is 2.4999, and said 2."""
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, self.x, "L1", FAR.isoformat())
            for q, c in ((1, "0.005"), (2, "0.01")):
                inv.post_movement(self.db, self.ctx, item_id=self.x, qty_delta=q, batch_id=b, movement_type="purchase", unit_cost=D(c))
        self.assertEqual(adjust.adjust(self.db, self.ctx, self.x, qty_delta=-3, batch_id=b, reason="damaged")["value"], -3)
        self.assertEqual(adjust.loss_report(self.db, self.ctx, today(), today())["total"], -3)
        self.sound()

    def test_a_count_with_less(self):
        self.buy(self.x, 1, 8000)
        self.buy(self.x, 2, 9000)
        c = Counting(self.db)
        sid = c.create(self.ctx, title="جرد تجربة", scope="items", item_ids=[self.x])
        c.record(self.ctx, sid, item_id=self.x, qty=1, batch_id=self.lot(self.x))
        c.approve(self.ctx, sid, shortage_reason="lost")
        self.assertEqual(self.left(self.x), [(1, "90.000000")])
        self.assertEqual(adjust.loss_report(self.db, self.ctx, today(), today())["total"], -17000)
        self.assertIn("170.00", self.db.one("SELECT title FROM notifications WHERE kind='stock_loss' ORDER BY rowid DESC")["title"])
        self.sound()

    def test_the_counts_list_says_what_its_approval_writes(self):
        """Before the one press that writes stock off, each line is worth the very boxes that would go, not the mean of the shelf:
        on a lot, over the lots of an item counted without one, and for a box more than the books hold."""
        for lot, days, nets in (("L1", 300, (8000, 9500)), ("L2", 600, (7000, 6000))):
            for net in nets:
                self.buy(self.x, 1, net, lot=lot, expiry=date.today() + timedelta(days=days))
        self.assertEqual(self.shelf_cost(self.x), "76.250000")

        def said(qty, **lot):
            c = Counting(self.db)
            sid = c.create(self.ctx, title="جرد تجربة", scope="items", item_ids=[self.x])
            c.record(self.ctx, sid, item_id=self.x, qty=qty, **lot)
            v = c.variances(self.ctx, sid)
            before = adjust.loss_report(self.db, self.ctx, today(), today())["total"]
            c.approve(self.ctx, sid, shortage_reason="lost")
            written = adjust.loss_report(self.db, self.ctx, today(), today())["total"] - before
            self.assertEqual((v["lines"][0]["value_piasters"], v["summary"]["adjustment_value_piasters"]), (written, written))
            return written, v["lines"][0]["value"]
        self.assertEqual(said(1, batch_id=self.lot(self.x, "L1")), (-8000, "-80.00"))         # the first of its lot
        self.assertEqual(said(3, batch_id=self.lot(self.x, "L2")), (6000, "60.00"))           # found: the newest cost of the lot
        self.assertEqual(said(2), (-16500, "-165.00"))                                        # 95.00 of L1, then 70.00 of L2
        self.assertEqual(self.left(self.x), [(1, "60.000000"), (1, "60.000000")])
        self.sound()

    def test_stock_with_no_cost_leaves_at_the_average_and_is_marked(self):
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, self.x, "N1", (date.today() + timedelta(days=100)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=self.x, qty_delta=2, batch_id=b, movement_type="opening")
        lone = self.sell(self.x, 1)
        self.assertEqual(self.costs(lone), [(1, None)])              # no average yet: not known, as today
        self.buy(self.x, 1, 8000)
        self.buy(self.x, 1, 9000)
        sale = self.sell(self.x, 1)                                  # the lot with no cost expires first
        self.assertEqual(self.costs(sale), [(1, "85.000000")])
        t = self.db.one("SELECT t.estimated, l.unit_cost FROM cost_takes t JOIN cost_layers l ON l.id=t.layer_id ORDER BY t.id DESC")
        self.assertEqual((t["estimated"], t["unit_cost"]), (1, None))
        self.sound()

    def test_a_line_of_two_costs_is_read_again_unit_by_unit(self):
        """Codex on 972: a unit with no cost of its own and one of 90 on one line. Made again from the ledger, the first was given the
        last one's cost when the two came back."""
        y = self.item("Twocosts Tab")
        self.buy(y, 1, 8000, lot="N1")
        self.sell(y, 1)
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=y, qty_delta=1, batch_id=self.lot(y, "N1"), movement_type="opening")
        self.buy(y, 1, 9000, lot="N1")
        self.buy(y, 1, 8000, lot="N2", expiry=FAR + timedelta(days=400))
        sale = self.sell(y, 2)
        self.assertEqual(self.costs(sale), [(1, "85.000000"), (1, "90.000000")])
        self.sound()
        self.s.return_items(self.ctx, sale["id"], {sale["lines"][0]["id"]: 2}, refund_method="cash", reason="رجع علبتين")
        self.sound()

    def test_the_hospitals_goods_stay_out(self):
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, self.x, "HK-1", FAR.isoformat(), owner="hospital")
            inv.post_movement(self.db, self.ctx, item_id=self.x, qty_delta=4, batch_id=b, movement_type="opening", unit_cost=D("5"))
        self.buy(self.x, 1, 8000)
        self.assertEqual((self.left(self.x), self.shelf_cost(self.x)), ([(1, "80.000000")], "80.000000"))
        self.sound()

    def test_a_corrected_pack_keeps_what_the_boxes_cost(self):
        y = self.item("Packin", pack=6)
        self.buy(y, 1, 6000)                                         # 10.00 a unit
        self.buy(y, 1, 7200)                                         # 12.00
        self.sell(y, 1)                                              # five and six are left
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=y, qty_delta=1, batch_id=self.lot(y), movement_type="adjustment",
                              unit_cost=D("11"), ref_type="manual_adjust", reason="found")
        worth = lambda: sum(q * D(c) for q, c in self.left(y))       # noqa: E731
        self.assertEqual((self.left(y), worth()), ([(5, "10.000000"), (6, "12.000000"), (1, "12.000000")], D(134)))
        repack.correct_pack(self.db, self.ctx, y, 3, "العلبة 3 شرايط")
        # 12 old units are 6 new ones: two whole of the first layer, one made of the ends of two, then the rest
        self.assertEqual(self.left(y), [(2, "20.000000"), (1, "22.000000"), (2, "24.000000"), (1, "24.000000")])
        self.assertEqual(worth(), D(134))
        self.assertEqual(self.shelf_cost(y), "22.333333")
        self.sound()
        repack.correct_pack(self.db, self.ctx, y, 6, "رجعت 6")
        self.assertEqual(worth(), D(134))
        self.assertEqual(sum(q for q, _ in self.left(y)), 12)
        self.sound()


class TestTheGuardAndTheOwnersLine(Case):
    def setUp(self):
        super().setUp()
        self.open_now()
        self.x = self.item()

    def test_a_discount_is_held_to_the_box_that_leaves(self):
        """80.00 leaves first: 15% off is fine. The 95.00 box behind it is not sold at 85.00, whatever the average says."""
        self.buy(self.x, 1, 8000)
        self.buy(self.x, 1, 9500)
        self.sell(self.x, 1, discount_bp=1500)
        sid = self.s.create(self.ctx)
        with self.assertRaises(DomainError) as e:
            self.s.add_line(self.ctx, sid, self.x, units=1, discount_bp=1500)
        self.assertEqual(e.exception.code, "below_cost")
        self.s.add_line(self.ctx, sid, self.x, units=1, discount_bp=400)
        self.sound()

    def test_the_cheap_box_goes_at_the_other_counter(self):
        """15% off was fine while the 80.00 box stood first. It is sold elsewhere before this invoice is paid, and the box that
        would leave now cost 95.00: refused at the payment, and nothing is written."""
        self.buy(self.x, 1, 8000)
        self.buy(self.x, 1, 9500)
        sid = self.s.create(self.ctx)
        total = self.s.add_line(self.ctx, sid, self.x, units=1, discount_bp=1500)["total"]
        self.sell(self.x, 1)
        with self.assertRaises(DomainError) as e:
            self.finish(sid, total)
        self.assertEqual(e.exception.code, "below_cost_refused")
        self.assertEqual(self.left(self.x), [(1, "95.000000")])
        self.sound()

    def test_the_owner_sees_what_the_line_will_be_written_at(self):
        self.buy(self.x, 2, 8000)
        self.buy(self.x, 2, 9000)
        sid = self.s.create(self.ctx)
        self.s.add_line(self.ctx, sid, self.x, units=1)
        d = self.s.add_line(self.ctx, sid, self.x, units=2, discount_bp=100)     # a second line takes what the first leaves
        self.assertEqual([(l["cost"], l["cost_unit"]) for l in sorted(d["lines"], key=lambda l: l["line_no"])],
                         [(8000, 8000), (17000, None)])
        sale = self.finish(sid, d["total"])
        self.assertEqual(self.costs(sale), [(1, "80.000000"), (1, "80.000000"), (1, "90.000000")])
        self.sound()

    def test_a_box_sold_in_strips(self):
        y = self.item("Stripin", price=9000, pack=3)
        self.buy(y, 1, 6000, price=9000)
        self.buy(y, 1, 7000, price=9000)
        sale = self.sell(y, 4)
        self.assertEqual(self.costs(sale), [(3, "20.000000"), (1, "23.333333")])
        self.assertEqual(sale["total"], 9000 + 3000)                              # the price never follows the layers
        self.s.return_items(self.ctx, sale["id"], {sale["lines"][0]["id"]: 2}, refund_method="cash", reason="رجع شريطين")
        self.assertEqual(self.left(y), [(1, "20.000000"), (3, "23.333333")])
        self.sound()


class TestTheShelfSaysOneFigure(Case):
    def test_expired_lots_at_their_own_cost(self):
        self.open_now()
        x = self.item()
        gone = (date.today() - timedelta(days=40)).isoformat()
        with self.db.transaction():
            old = inv.get_or_create_batch(self.db, self.ctx, x, "OLD", gone)
            for q, c in ((2, "30"), (1, "45.5")):
                inv.post_movement(self.db, self.ctx, item_id=x, qty_delta=q, batch_id=old, movement_type="purchase", unit_cost=D(c))
        self.buy(x, 5, 8000)
        self.assertEqual(expiry_report.expiry_overview(self.db, self.ctx)["expired"]["value_cost"], 10550)
        self.assertEqual(expiry_report.expiry_list(self.db, self.ctx, "expired")["rows"][0]["value_cost"], 10550)
        self.assertEqual(reports.stock_report(self.db, self.ctx)["value_cost"], 10550 + 40000)
        expired_bulk.set_enabled(self.db, self.ctx, True)
        lines = [{"batch_id": old, "qty": 3}]
        seen = expired_bulk.preview(self.db, self.ctx, lines, "علب منتهية")
        self.assertEqual(seen["value_cost"], 10550)
        done = expired_bulk.execute(self.db, self.ctx, lines, "علب منتهية", value_cost=10550)
        self.assertEqual(done["value_cost"], 10550)
        self.assertEqual(self.left(x), [(5, "80.000000")])
        self.sound()


class TestOneWriter(unittest.TestCase):
    def test_only_the_layers_module_writes_the_two_tables(self):
        gap = r"""(?:\s|["'])+"""
        write = re.compile(rf"\b(?:INSERT{gap}INTO|UPDATE|DELETE{gap}FROM|REPLACE{gap}INTO){gap}(?:cost_layers|cost_takes)\b", re.I)
        found = [f.relative_to(ROOT).as_posix() for f in [*(ROOT / "app").rglob("*.py"), ROOT / "manage.py", ROOT / "launcher.py"]
                 if write.search(f.read_text(encoding="utf-8"))]
        self.assertEqual(found, ["app/inventory/layers.py"])


if __name__ == "__main__":
    unittest.main()
