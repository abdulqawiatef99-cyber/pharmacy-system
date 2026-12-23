"""A random month of 2,000 movements for the cost layers (ADR-032), against a count of its own.

The model below knows nothing of layers.py: it keeps every single unit with the invoice it came on, takes the first that
came in off its lot, and puts the very units back that a return brings back. The month runs through the real services and
passes the three states of the switch: closed, chosen and waiting, open. While it is open each line of each sale must be
written at the cost of the units the model handed out; at every checkpoint the lots must hold the same units at the same
costs; at the end the ledger alone must give the same rows, and the shelf's worth is one figure to the piaster.

PHARM_COST_MONTH=<movements> and PHARM_COST_SEED=<n> run a longer or another month. Invented data only.
"""
from __future__ import annotations

import json
import os
import random
import unittest
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from itertools import groupby

from app.core.errors import DomainError
from app.finance import expenses
from app.inventory import adjust, layers, service as inv
from app.inventory.counting import Counting
from app.procurement import returns
from app.reports import service as reports
from tests.test_cost_layers import Case, month_year

MOVES = int(os.environ.get("PHARM_COST_MONTH", "2000"))
SEED = int(os.environ.get("PHARM_COST_SEED", "2312"))


class Shelf:
    """One lot: its units in the order they came in. A unit is (arrival, number, cost)."""

    def __init__(self):
        self.units, self.arrivals, self.last = [], 0, None

    def arrive(self, n, cost):
        self.arrivals += 1
        self.last = cost
        self.units += [(self.arrivals, k, cost) for k in range(n)]
        return self.arrivals

    def leave(self, n, arrival=None):
        """The first n units; of one arrival first, when it is named."""
        chosen = ([u for u in self.units if u[0] == arrival] + [u for u in self.units if u[0] != arrival])[:n]
        self.units = [u for u in self.units if u not in set(chosen)]
        return chosen

    def back(self, units):
        self.units = sorted(self.units + units)

    def by_arrival(self):
        return [(len(list(g)), str(k[1])) for k, g in groupby(self.units, key=lambda u: (u[0], u[2]))]


class Month(Case):
    """What happens in a pharmacy, at random, on the program and on the model alike."""
    seed = SEED

    def setUp(self):
        super().setUp()
        self.rng = random.Random(self.seed)
        self.items, self.shelf, self.sold, self.bought, self.done = [], {}, [], [], {}
        for n, pack in enumerate((1, 1, 2, 3, 3, 10)):
            price = 6000 + 1200 * n
            self.items.append((self.item(f"Monthin {n} Tab", price=price, pack=pack), pack, price))
        self.lots = [(f"M{k}", date.today() + timedelta(days=200 + 150 * k)) for k in range(3)]       # by expiry: M0, M1, M2

    def count(self, name):
        self.done[name] = self.done.get(name, 0) + 1

    def movements(self):
        return self.db.one("SELECT count(*) n FROM stock_movements")["n"]

    def on_shelf(self, item, lot=None):
        return sum(len(s.units) for (i, k), s in self.shelf.items() if i == item and lot in (None, k))

    # ---------------------------------------------------------------- what happens in a pharmacy
    def op_buy(self):
        item, pack, price = self.rng.choice(self.items)
        lot, expiry = self.rng.choice(self.lots)
        boxes, bonus = self.rng.randint(1, 6), self.rng.choice((0, 0, 0, 1))
        net = price * self.rng.randint(62, 91) // 100
        supplier = self.rng.choice((self.sup, self.sup2))
        i = self.buy(item, boxes, net, lot=lot, expiry=expiry, price=price, bonus=bonus, supplier=supplier)
        units = (boxes + bonus) * pack
        cost = (Decimal(net * boxes) / 100 / units).quantize(Decimal("0.000001"), ROUND_HALF_UP)
        arrival = self.shelf.setdefault((item, lot), Shelf()).arrive(units, cost)
        line = self.db.one("SELECT id FROM purchase_invoice_lines WHERE invoice_id=?", (i,))["id"]
        self.bought.append({"id": i, "line": line, "key": (item, lot), "arrival": arrival, "supplier": supplier})
        self.count("buy")

    def op_sell(self):
        sid, wanted, total = self.s.create(self.ctx), [], 0
        for item, pack, _ in self.rng.sample(self.items, self.rng.randint(1, 3)):
            n = min(self.on_shelf(item), self.rng.randint(1, 2 * pack))
            if n:
                total = self.s.add_line(self.ctx, sid, item, units=n)["total"]
                wanted.append((item, n))
        if not wanted:
            return self.s.discard(self.ctx, sid)
        sale = self.finish(sid, total)
        for line in sale["lines"]:
            item, n = next(w for w in wanted if w[0] == line["item_id"])
            took = []                                                       # [(lot, unit)] in the order they left
            for lot, _ in self.lots:
                if (item, lot) in self.shelf:
                    took += [(lot, u) for u in self.shelf[item, lot].leave(n - len(took))]
            if layers.on(self.db, self.ctx.org_id):
                want = [(len(list(g)), str(k[1])) for k, g in groupby(took, key=lambda t: (t[0], t[1][2]))]
                got = [(r["qty_base"], r["unit_cost"]) for r in self.db.all(
                    "SELECT qty_base, unit_cost FROM sale_allocations WHERE sale_line_id=? ORDER BY rowid", (line["id"],))]
                self.assertEqual(got, want)
                self.count("line at its own cost")
            self.sold.append({"sale": sale["id"], "line": line["id"], "item": item, "out": took, "touched": False})
        self.count("sell")

    def bring_back(self, x, n):
        for lot, u in x["out"][len(x["out"]) - n:]:
            self.shelf[x["item"], lot].back([u])
        x["out"] = x["out"][:len(x["out"]) - n]

    def op_return(self):
        open_ = [x for x in self.sold[-120:] if x["out"]]
        if not open_:
            return
        x = self.rng.choice(open_)
        n = self.rng.randint(1, len(x["out"]))
        self.s.return_items(self.ctx, x["sale"], {x["line"]: n}, refund_method="cash", reason="مرتجع تجربة")
        self.bring_back(x, n)
        for y in self.sold:
            y["touched"] = y["touched"] or y["sale"] == x["sale"]
        self.count("return")

    def op_void(self):
        open_ = [x for x in self.sold[-40:] if x["out"] and not x["touched"]]
        if not open_:
            return
        sale = self.rng.choice(open_)["sale"]
        self.s.void(self.ctx, sale, "إلغاء تجربة")
        for x in self.sold:
            if x["sale"] == sale:
                self.bring_back(x, len(x["out"]))
        self.count("void")

    def pick(self):
        full = [(i, lot) for i, _, _ in self.items for lot, _ in self.lots if self.shelf.get((i, lot), Shelf()).units]
        return self.rng.choice(full) if full else None

    def op_gone(self):
        key = self.pick()
        if key:
            n = self.rng.randint(1, min(4, len(self.shelf[key].units)))
            adjust.adjust(self.db, self.ctx, key[0], qty_delta=-n, batch_id=self.lot(*key), reason=self.rng.choice(("damaged", "lost")))
            self.shelf[key].leave(n)
            self.count("gone")

    def op_found(self):
        key = self.pick()
        if key:
            n = self.rng.randint(1, 2)
            adjust.adjust(self.db, self.ctx, key[0], qty_delta=n, batch_id=self.lot(*key), reason="found")
            self.shelf[key].arrive(n, self.shelf[key].last)
            self.count("found")

    def op_count(self):
        key = self.pick()
        if key:
            have, c = len(self.shelf[key].units), Counting(self.db)
            counted = max(0, have + self.rng.randint(-2, 2))
            sid = c.create(self.ctx, title="جرد تجربة", scope="items", item_ids=[key[0]])
            c.record(self.ctx, sid, item_id=key[0], qty=counted, batch_id=self.lot(*key))
            c.approve(self.ctx, sid, shortage_reason="lost")
            if counted < have:
                self.shelf[key].leave(have - counted)
            elif counted > have:
                self.shelf[key].arrive(counted - have, self.shelf[key].last)
            self.count("count")

    def op_cancel(self):
        if not self.bought:
            return
        b = self.rng.choice(self.bought[-15:])
        before = self.movements()
        try:
            self.p.cancel(self.ctx, b["id"], "فاتورة غلط", None)
        except DomainError:                                                  # its boxes were partly sold: refused
            self.assertEqual(self.movements(), before)
            return self.count("cancel refused")
        self.bought.remove(b)
        gone = -(self.db.one("SELECT sum(qty_delta) q FROM stock_movements WHERE ref_id=? AND movement_type='purchase_reversal'",
                             (b["id"],))["q"] or 0)
        self.shelf[b["key"]].leave(gone, b["arrival"])
        self.count("cancel")

    def op_to_supplier(self):
        key = self.pick()
        if not key:
            return
        pack = next(p for i, p, _ in self.items if i == key[0])
        supplier = self.rng.choice((self.sup, self.sup2))
        rid = None
        try:
            rid = returns.create(self.db, self.ctx, supplier, [{"item_id": key[0], "batch_id": self.lot(*key), "qty_base": pack,
                                                               "reason": "overstock"}])["id"]
        except DomainError:
            return self.count("supplier refused")
        for r in self.db.all("SELECT qty_base, purchase_line_id FROM supplier_return_lines WHERE return_id=? ORDER BY rowid", (rid,)):
            named = next((b["arrival"] for b in self.bought if b["line"] == r["purchase_line_id"]), None)
            self.shelf[key].leave(r["qty_base"], named)
        self.count("to supplier")

    # ---------------------------------------------------------------- the proof
    def same_shelf(self):
        for (item, lot), s in self.shelf.items():
            got = [(r["qty_left"], r["unit_cost"]) for r in self.db.all(
                "SELECT l.qty_left, l.unit_cost FROM cost_layers l JOIN batches b ON b.id=l.batch_key WHERE l.item_id=? AND"
                " b.batch_no=? AND l.qty_left>0 ORDER BY l.id", (item, lot))]
            self.assertEqual(got, s.by_arrival(), (item, lot, self.done))
        self.assertEqual(layers.problems(self.db, self.ctx.org_id), [])

    def one(self):
        ops = [(self.op_sell, 46), (self.op_buy, 20), (self.op_return, 11), (self.op_void, 3), (self.op_gone, 5),
               (self.op_found, 3), (self.op_count, 4), (self.op_cancel, 4), (self.op_to_supplier, 5)]
        fns, weights = zip(*ops)
        self.rng.choices(fns, weights)[0]()


class TestARandomMonth(Month):
    def test_the_month(self):
        self.op_buy()
        chosen = opened = checked = False
        while self.movements() < MOVES:
            self.one()
            n = self.movements()
            if not chosen and n > MOVES // 5:                                # closed until here: filled from what happened
                self.assertEqual(self.db.one("SELECT count(*) n FROM cost_layers")["n"], 0)
                layers.choose(self.db, self.ctx, True)
                chosen = True
                self.same_shelf()
            if chosen and not opened and n > 2 * MOVES // 5:                  # kept beside the average until here
                self.same_shelf()
                self.open_now_from_kept()
                opened = True
            if opened and not checked and n > 7 * MOVES // 10:
                self.same_shelf()
                checked = True
        self.same_shelf()
        self.assertEqual(inv.verify_balances(self.db, self.ctx.org_id), [])
        for name in ("line at its own cost", "return", "void", "gone", "found", "count", "cancel", "cancel refused", "to supplier"):
            self.assertGreater(self.done.get(name, 0), 0, (name, self.done))
        # one figure for the shelf: the units', the report's and the mean the item card reads
        worth = sum((u[2] for s in self.shelf.values() for u in s.units), Decimal(0))
        self.assertEqual(reports.stock_report(self.db, self.ctx)["value_cost"],
                         int((worth * 100).to_integral_value(ROUND_HALF_UP)))
        for item, _, _ in self.items:
            units = [u[2] for (i, _), s in self.shelf.items() if i == item for u in s.units]
            if units:
                self.assertEqual(self.shelf_cost(item), str((sum(units) / len(units)).quantize(Decimal("0.000001"), ROUND_HALF_UP)))
        self.sound()
        self.every_piaster_has_a_place()

    def every_piaster_has_a_place(self):
        """An auditor's question, asked of the program's own reports: what came in on invoices is what the cancelled ones took out,
        what was sold, what was lost or sent back and what is on the shelf; what the change of way moved is said by itself."""
        def worth(sql):
            return sum((Decimal(r["cost"]) * r["qty"] * 100 for r in self.db.all(sql, (self.opened_at,))), Decimal(0))
        day = date.today().isoformat()
        came = worth("SELECT unit_cost cost, qty_delta qty FROM stock_movements WHERE movement_type='purchase' AND ?>0")
        cancelled = (worth("SELECT unit_cost cost, -qty_delta qty FROM stock_movements WHERE movement_type='purchase_reversal' AND rowid<=?")
                     + worth("SELECT t.unit_cost cost, t.qty FROM cost_takes t JOIN stock_movements m ON m.id=t.movement_id"
                             " WHERE m.movement_type='purchase_reversal' AND m.rowid>?"))
        sold = expenses.profit(self.db, self.ctx, day, day)["cost"]
        loss = adjust.loss_report(self.db, self.ctx, day, day)
        shelf = reports.stock_report(self.db, self.ctx)["value_cost"]
        change = layers.first_day(self.db, self.ctx.org_id)
        self.assertTrue(change["step"] and change["back"])
        gap = came - cancelled - sold + loss["total"] + loss["returned_to_suppliers"] + (change["step"] + change["back"]) * 100 - shelf
        self.assertLessEqual(abs(gap), (len(loss["rows"]) + 5) / 2)                 # each figure is rounded once: half a piaster

    def open_now_from_kept(self):
        self.opened_at = self.db.one("SELECT max(rowid) n FROM stock_movements")["n"]
        with self.db.transaction():
            self.db.execute("UPDATE org_settings SET value=? WHERE org_id=? AND key=?",
                            (json.dumps({"from": date.today().replace(day=1).isoformat()}), self.ctx.org_id, layers.KEY))


if __name__ == "__main__":
    unittest.main()
