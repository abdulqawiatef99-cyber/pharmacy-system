"""Daily review, part أ (selling and the drawer), 21/12/2026.

Both findings are reported with the test that fails before the fix:

1. «فواتير البيع» for a cashier (the simple list, `Sales.list_sales` for one day) stops at 200 invoices with no
   word about it, and the screen adds up the rows it got and prints the result as the day's total. On a till
   that sold 205 invoices the cashier reads «200 فاتورة — 2,000.00 ج» while the day is 205 and 2,050.00, and
   the same list is what the printed/Excel copy of that screen carries.
2. The home screen's «توصيلات مفتوحة» alert counts every open delivery in the pharmacy, not this branch's: with a
   second branch, its courier cash shows on this branch's first screen as if it were this till's.
"""
from datetime import timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.core import accounts
from app.db import new_id
from app.inventory import service as inv
from app.reports.service import home
from app.sales.service import Sales
from tests.helpers import DBTestCase

from tests.test_sales import TODAY


class ListCapCase(DBTestCase):
    def setUp(self):
        super().setUp()
        self.s = Sales(self.db)
        from app.sales.cash import CashDrawer
        CashDrawer(self.db).open(self.ctx, 50000)
        self.item = cat.create_item(self.db, self.ctx, {"name_en": "Panadol 500mg", "pack_size": 1,
                                                       "public_price": 1000})
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, self.item, "B1",
                                        (TODAY + timedelta(days=400)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=self.item, qty_delta=400, batch_id=b,
                              movement_type="purchase", unit_cost=Decimal("6"))

    def sell_one(self):
        sid = self.s.create(self.ctx)
        d = self.s.add_line(self.ctx, sid, self.item, units=1)
        self.s.complete(self.ctx, sid, paid_cash=d["total"],
                        safety_decisions={i: "تم" for i in range(len(self.s.safety_check(self.ctx, sid)))})


class TestDayListIsNotCut(ListCapCase):
    def test_a_busy_day_lists_every_invoice_and_its_total(self):
        """205 invoices sold on the day: the list a cashier reads (and prints) carries all of them."""
        for _ in range(205):
            self.sell_one()
        rows = self.s.list_sales(self.ctx)
        self.assertEqual(len(rows), 205)                     # before the fix: 200, and nothing said so
        day = self.s.day_summary(self.ctx)
        self.assertEqual(sum(r["total"] for r in rows if r["status"] != "voided"), day["total"])
        self.assertEqual(day["total"], 205 * 1000)


class TestHomeDeliveriesAreThisBranch(DBTestCase):
    def test_another_branch_delivery_is_not_on_this_branch_home(self):
        ctx = self.ctx
        b2 = new_id()
        with self.db.transaction():
            self.db.execute("INSERT INTO branches (id, org_id, name) VALUES (?,?,?)", (b2, ctx.org_id, "فرع تاني"))
        accounts.add_user(self.db, ctx, username="cashier2", full_name="كاشير الفرع التاني",
                          password="Cashier-Pass-2026", role_code="assistant", branch_id=b2)
        ctx2 = accounts.resolve_session(self.db, accounts.login(self.db, "cashier2", "Cashier-Pass-2026")["token"])
        self.assertEqual(ctx2.branch_id, b2)
        s = Sales(self.db)
        item = cat.create_item(self.db, ctx, {"name_en": "Vial", "pack_size": 1, "public_price": 5000})
        with self.db.transaction():
            batch = inv.get_or_create_batch(self.db, ctx2, item, "B2", (TODAY + timedelta(days=300)).isoformat())
            inv.post_movement(self.db, ctx2, item_id=item, qty_delta=10, batch_id=batch,
                              movement_type="purchase", unit_cost=Decimal("30"), branch_id=b2)
        sid = s.create(ctx2)
        d = s.add_line(ctx2, sid, item, units=1)
        s.set_details(ctx2, sid, {"kind": "delivery", "delivery": {"address": "شارع 2", "phone": "01000000002"}})
        s.complete(ctx2, sid, paid_cash=d["total"],
                   safety_decisions={i: "تم" for i in range(len(s.safety_check(ctx2, sid)))})
        # the other branch's home screen says a delivery is with its courier
        mine = [a for a in home(self.db, ctx2)["alerts"] if "توصيل" in a["text"]]
        self.assertEqual(len(mine), 1)
        # this branch's home screen must not: it never saw that courier or that money
        other = [a for a in home(self.db, ctx)["alerts"] if "توصيل" in a["text"]]
        self.assertEqual(other, [], f"another branch's delivery cash shows here: {other}")
