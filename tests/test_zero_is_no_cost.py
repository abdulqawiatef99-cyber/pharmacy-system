"""A cost of 0.00 is no cost, wherever a screen counts what has none.

The move from the old program writes 0.00 for the stock it accepted without a cost. The stock's value, the distribution, the expiry, the
clearance and the claim said «بدون تكلفة» of it; the profit, the day's summary, the invoices, the sales by kind, the losses, the dead stock,
the unsold, the count and the write-offs took it as goods that cost nothing, and no warning said that the profit may be lower than it reads.
Now they count it too. No sum moves: what each screen adds up is asked for here, to the piaster, as it was.

Three items each time: one with an empty cost, one at 0.00, one bought at 30.00; each sells at 50.00. Invented names and prices.
"""
from __future__ import annotations

import json
import unittest
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch

from app.catalog import service as cat
from app.core import audit
from app.finance import expenses
from app.inventory import adjust, expired_bulk, layers, service as inv
from app.inventory.counting import Counting
from app.reports import deadstock_program, first_screen, invoices, owner, sales_split
from app.reports.service import stock_report
from app.sales import estock_returns
from app.sales.cash import CashDrawer
from app.sales.service import Sales, local_today
from tests.helpers import DBTestCase

COSTS = (("Noned 5 mg", None), ("Zeroed 9 ml", Decimal(0)), ("Paided 3 gm", Decimal(30)))


class ThreeItems(DBTestCase):
    def setUp(self):
        super().setUp()
        CashDrawer(self.db).open(self.ctx, 500_000)
        self.s, self.day = Sales(self.db), local_today().isoformat()

    def shelf(self, tag, units=2, expiry=None):
        """The three items, `units` boxes of each on a lot of its own: [(item, lot)] in the order of COSTS."""
        out = []
        for name, cost in COSTS:
            i = cat.create_item(self.db, self.ctx, {"name_en": f"{name} {tag}", "pack_size": 1, "public_price": 5000}, force=True)
            with self.db.transaction():
                lot = inv.get_or_create_batch(self.db, self.ctx, i, "L", (expiry or local_today() + timedelta(days=300)).isoformat())
                inv.post_movement(self.db, self.ctx, item_id=i, qty_delta=units, batch_id=lot, movement_type="opening", unit_cost=cost)
            out.append((i, lot))
        return out

    def sell(self, item, boxes):
        sid = self.s.create(self.ctx)
        self.s.add_line(self.ctx, sid, item, packs=boxes)
        f = self.s.safety_check(self.ctx, sid)
        return self.s.complete(self.ctx, sid, payments=[{"method": "cash", "amount": 5000 * boxes}], safety_decisions={k: "ok" for k in range(len(f))})

    def notices(self):
        return [r["title"] for r in self.db.all("SELECT title FROM notifications WHERE kind IN ('stock_loss','stock_surplus') ORDER BY rowid")]


class TestTheReports(ThreeItems):
    def test_two_of_three_have_no_cost_on_every_screen(self):
        for i, _ in self.shelf("sold"):
            self.sell(i, 2)
        self.shelf("kept")
        shelf, pr = stock_report(self.db, self.ctx), expenses.profit(self.db, self.ctx, self.day, self.day)
        bills = invoices.report(self.db, self.ctx, date_from=self.day, date_to=self.day)
        split = sales_split.report(self.db, self.ctx, self.day, self.day)["total"]
        dead = deadstock_program.report(self.db, self.ctx, days=30)
        unsold = owner.unsold_items(self.db, self.ctx, self.day, self.day)
        summary, first = self.s.day_summary(self.ctx), first_screen._day(self.db, self.ctx, local_today())
        self.assertEqual({"the stock's value": shelf["value_no_cost_items"], "profit": pr["unknown_cost_lines"], "the day": summary["unknown_cost_lines"],
                          "the first screen": first["no_cost"], "invoices": bills["totals"]["unknown_cost_n"], "by kind": split["unknown_cost_lines"],
                          "dead stock": dead["unknown_cost"], "unsold": unsold["totals"]["unknown_cost"]},
                         dict.fromkeys(("the stock's value", "profit", "the day", "the first screen", "invoices", "by kind", "dead stock", "unsold"), 2))
        # the sums are what they were: three invoices of 100.00, of which one cost 60.00
        self.assertEqual((pr["cost"], pr["gross_profit"], summary["cost_egp"], summary["gross_profit_egp"], first["profit"]), (6000, 24000, "60.00", "240.00", 24000))
        self.assertEqual((bills["totals"]["profit"], sorted(r["profit"] for r in bills["rows"])), (24000, [4000, 10000, 10000]))
        self.assertEqual(split["gross_profit"], 14000)           # a line with an empty cost is out of this one, a line at 0.00 is in it
        self.assertEqual((dead["value_cost"], unsold["totals"]["cost_value"]), (6000, 6000))
        self.assertEqual([r["value_cost"] for r in dead["rows"]], [None, None, 6000])        # by what each is worth on the shelf, 100.00
        self.assertEqual(sorted(r["cost_value"] or 0 for r in unsold["rows"]), [0, 0, 6000])
        self.assertEqual(sum(r["cost_value"] is None for r in unsold["rows"]), 2)

    def test_what_came_back_on_a_later_day(self):
        sales = [self.sell(i, 2) for i, _ in self.shelf("sold")]
        with self.db.transaction():
            self.db.execute("UPDATE sales SET completed_at=? WHERE org_id=?",
                            ((local_today() - timedelta(days=1)).isoformat() + "T10:00:00.000000Z", self.ctx.org_id))
        for sale in sales:
            self.s.return_items(self.ctx, sale["id"], {sale["lines"][0]["id"]: 1}, refund_method="cash", reason="رجع علبة")
        pr = expenses.profit(self.db, self.ctx, self.day, self.day)
        self.assertEqual((pr["unknown_cost_lines"], pr["cost"], pr["gross_profit"]), (2, -3000, -12000))

    def test_an_old_programs_invoice_given_back(self):
        goods = [{"unit_cost": c, "qty_delta": 1, "branch_id": self.ctx.branch_id} for c in (None, "0.000000", "30.000000")]
        with self.db.transaction():
            audit.record(self.db, self.ctx, estock_returns.ACTION, "estock_sale", "S1", after={
                "return_id": "R1", "refund": 15000, "parts": {"cash": 15000}, "lines": {}, "branch_id": self.ctx.branch_id})
        with patch.object(estock_returns, "_goods_of", return_value=goods):
            rows = estock_returns.day_returns(self.db, self.ctx.org_id, self.ctx.branch_id, "2000", "3000")
        self.assertEqual([(r["unknown"], r["cost"]) for r in rows], [(2, Decimal(30))])

    def test_losses(self):
        for i, lot in self.shelf("lost"):
            adjust.adjust(self.db, self.ctx, i, qty_delta=-1, batch_id=lot, reason="damaged")
        r = adjust.loss_report(self.db, self.ctx, self.day, self.day)
        self.assertEqual((r["groups"][0]["unknown_cost"], r["groups"][0]["qty_out"], r["groups"][0]["value"], r["total"]), (2, 3, -3000, -3000))
        self.assertEqual([x["value"] for x in r["rows"]], [None, None, -3000])


    def test_orders_cancelled_on_the_next_day(self):
        """Yesterday stays as it was read when its orders come back today, its warning with it: two of three lines have no cost."""
        said = lambda: (expenses.profit(self.db, self.ctx, was, was)["unknown_cost_lines"], self.s.day_summary(self.ctx, was)["unknown_cost_lines"])   # noqa: E731
        was, orders = (local_today() - timedelta(days=1)).isoformat(), []
        for item, _ in self.shelf("order"):
            sid = self.s.create(self.ctx)
            self.s.add_line(self.ctx, sid, item, packs=1)
            self.s.set_details(self.ctx, sid, {"kind": "delivery", "delivery": {"address": "شارع تجربة", "phone": "0100", "fee": 0}})
            f = self.s.safety_check(self.ctx, sid)
            self.s.complete(self.ctx, sid, payments=[{"method": "cash", "amount": 5000}], safety_decisions={k: "ok" for k in range(len(f))})
            orders.append(sid)
        with self.db.transaction():
            self.db.execute(f"UPDATE sales SET completed_at=? WHERE id IN ({','.join('?' * 3)})", (was + "T12:00:00.000000Z", *orders))
        self.assertEqual(said(), (2, 2))
        for sid in orders:
            self.s.void(self.ctx, sid, "العميل لغى الأوردر")
        self.assertEqual(said(), (2, 2))


class TestTheShelfByHand(ThreeItems):
    def test_a_hand_adjustment_tells_the_owner(self):
        """A box found on an item with no cost adds stock worth nothing, and the owner is told; of one at 0.00 it was silent."""
        for i, lot in self.shelf("hand"):
            adjust.adjust(self.db, self.ctx, i, qty_delta=1, batch_id=lot, reason="found")
        self.assertEqual([t.endswith("(بدون تكلفة مسجلة)") for t in self.notices()], [True, True])
        for i, lot in self.shelf("gone"):
            adjust.adjust(self.db, self.ctx, i, qty_delta=-1, batch_id=lot, reason="lost")
        self.assertEqual(["بدون تكلفة مسجلة" in t for t in self.notices()[2:]], [True, True, False])
        self.assertIn("30.00 ج بالتكلفة", self.notices()[-1])

    def test_the_count_says_what_its_money_leaves_out(self):
        c, items = Counting(self.db), self.shelf("counted")
        sid = c.create(self.ctx, title="جرد تجربة", scope="items", item_ids=[i for i, _ in items])
        for i, lot in items:
            c.record(self.ctx, sid, item_id=i, qty=1, batch_id=lot)
        v = c.variances(self.ctx, sid)
        self.assertEqual((v["summary"]["uncosted_lines"], v["summary"]["shortage_value_piasters"]), (2, 3000))
        self.assertEqual(sorted((r["value"] or "") for r in v["lines"]), ["", "", "-30.00"])
        self.assertEqual(v["lines"][0]["value"], "-30.00")                                   # what has a cost stands first
        self.assertEqual(sum(w["code"] == "uncosted_line" for w in c.precheck(self.ctx, sid)["warnings"]), 2)
        c.approve(self.ctx, sid, shortage_reason="lost")
        self.assertIn("ومش شامل 2 بدون تكلفة مسجلة", self.notices()[-1])

    def test_the_count_writes_off_what_nobody_counted(self):
        c, items = Counting(self.db), self.shelf("missed")
        sid = c.create(self.ctx, title="جرد تجربة", scope="items", item_ids=[i for i, _ in items])
        v = c.variances(self.ctx, sid)
        c.approve(self.ctx, sid, zero_uncounted=True, zero_reason="lost", reason="مش على الرف خالص", uncounted_item_ids=[i for i, _ in items],
                  uncounted_confirmation=v["uncounted_confirmation"])
        self.assertIn("60.00 ج بالتكلفة للسطور اللي ليها تكلفة، ومش شامل 2 بدون تكلفة مسجلة", self.notices()[-1])

    def test_a_lot_at_nothing_beside_a_dear_one_with_the_cost_of_each_box_open(self):
        """The item has a mean and these boxes have none: the count's list says what its approval writes, and a loss by hand is not silent."""
        self.assertEqual(layers.choose(self.db, self.ctx, True)["state"], "kept")
        with self.db.transaction():
            self.db.execute("UPDATE org_settings SET value=? WHERE org_id=? AND key=?",
                            (json.dumps({"from": local_today().replace(day=1).isoformat()}), self.ctx.org_id, layers.KEY))
        i, lot = self.shelf("beside")[1]
        with self.db.transaction():
            dear = inv.get_or_create_batch(self.db, self.ctx, i, "DEAR", (local_today() + timedelta(days=600)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=i, qty_delta=2, batch_id=dear, movement_type="purchase", unit_cost=Decimal(40))
        self.assertEqual(adjust.avg_cost(self.db, self.ctx.org_id, self.ctx.branch_id, i), Decimal(20))
        c = Counting(self.db)
        sid = c.create(self.ctx, title="جرد تجربة", scope="items", item_ids=[i])
        c.record(self.ctx, sid, item_id=i, qty=1, batch_id=lot)
        c.record(self.ctx, sid, item_id=i, qty=1, batch_id=dear)
        v = c.variances(self.ctx, sid)
        self.assertEqual(([r["value"] for r in v["lines"]], v["summary"]["uncosted_lines"]), (["-40.00", None], 1))
        c.approve(self.ctx, sid, shortage_reason="lost")
        r = adjust.loss_report(self.db, self.ctx, self.day, self.day)
        self.assertEqual((r["total"], r["groups"][0]["unknown_cost"]), (-4000, 1))
        self.assertIn("40.00 ج بالتكلفة للسطور اللي ليها تكلفة، ومش شامل 1 بدون تكلفة مسجلة", self.notices()[-1])
        adjust.adjust(self.db, self.ctx, i, qty_delta=-1, batch_id=lot, reason="damaged")
        self.assertIn("(بدون تكلفة مسجلة)", self.notices()[-1])

    def test_the_expired_written_off_together(self):
        lots = [lot for _, lot in self.shelf("expired", expiry=local_today() - timedelta(days=40))]
        expired_bulk.set_enabled(self.db, self.ctx, True)
        lines = [{"batch_id": b, "qty": 2} for b in lots]
        said = expired_bulk.preview(self.db, self.ctx, lines, "انتهت صلاحيتها")
        self.assertEqual((said["value_cost"], said["no_cost_lots"]), (6000, 2))
        self.assertEqual([x["value_cost"] for x in expired_bulk.candidates(self.db, self.ctx)["lots"]].count(None), 2)
        done = expired_bulk.execute(self.db, self.ctx, lines, "انتهت صلاحيتها", said["value_cost"])
        self.assertEqual((done["value_cost"], done["no_cost_lots"]), (6000, 2))
        self.assertIn("و2 تشغيلة بدون تكلفة مسجلة", self.notices()[-1])


class TestTheQuestion(unittest.TestCase):
    def test_what_is_no_cost(self):
        self.assertEqual([inv.no_cost(x) for x in (None, "0.000000", "0", Decimal(0), "0.000001", "30.000000", Decimal("0.5"))],
                         [True, True, True, True, False, False, False])


if __name__ == "__main__":
    unittest.main()
