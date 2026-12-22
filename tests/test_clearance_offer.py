"""«عرض التصريف» (owner 22/12/2026): near-expiry and unsold stock as a ready offer, with the items suppliers lack beside
them. Read only. Invented data."""
import io
import json
from datetime import timedelta
from decimal import Decimal

from openpyxl import load_workbook

from app.core import accounts
from app.core.clock import local_today
from app.core.errors import Forbidden, NotFound, ValidationFailed
from app.db import new_id
from app.inventory import service as inv
from app.procurement import clearance as cl
from app.procurement import purchase_plan as pp
from tests.test_api import APICase, H
from tests.test_u4_purchase_plan import MONTHS12, TODAY, PlanBase


class Base(PlanBase):
    def lot(self, item, qty, days=None, cost=None, kind="opening"):
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, item, f"L{new_id()[:6]}",
                                        (TODAY + timedelta(days=days)).isoformat()) if days is not None else None
            inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=qty, movement_type=kind,
                              ref_type="test", ref_id=new_id(), batch_id=b, unit_cost=Decimal(cost) if cost else None)
        return b

    def offer(self, **kw):
        return cl.offer(self.db, self.ctx, today=TODAY, **kw)

    def got(self, group, **kw):
        return {r["item_id"]: r["packs"] for r in self.offer(**kw)[group]["rows"]}


class TestGroups(Base):
    def test_near_offers_only_what_our_own_sales_will_leave(self):
        a, b, c = self.item("Aaa"), self.item("Bbb"), self.item("Ccc")
        for i in (a, b, c):
            self.months(i, dict.fromkeys(MONTHS12, 30))                # one a day
        self.lot(a, 100, 60)                                           # 60 will sell before it ends
        self.lot(b, 40, 60)                                            # all of it will sell
        self.lot(c, 100, 400)                                          # not near
        self.assertEqual(self.got("near"), {a: 40})
        self.assertEqual(self.got("slow"), {})

    def test_two_near_lots_share_the_same_sales(self):
        a = self.item("Aaa")
        self.months(a, dict.fromkeys(MONTHS12, 30))
        self.lot(a, 30, 30)
        self.lot(a, 50, 60)                                            # 30 more sell by then
        self.assertEqual([(r["packs"], r["days_left"]) for r in self.offer()["near"]["rows"]], [(20, 60)])

    def test_slow_is_what_did_not_sell_and_whole_boxes_only(self):
        a, b = self.item("Aaa", pack_size=3), self.item("Bbb", pack_size=3)
        self.lot(a, 8, 500)
        self.lot(b, 2, 500)
        self.assertEqual(self.got("slow"), {a: 2})

    def test_what_was_bought_inside_the_period_is_not_slow_yet(self):
        a = self.item("Aaa")
        self.lot(a, 5, 700, kind="purchase", cost="20.00")
        later = local_today() + timedelta(days=40)                      # the movement is written now, read 40 days on

        def slow(days):
            return [r["item_id"] for r in cl.offer(self.db, self.ctx, days=days, today=later)["slow"]["rows"]]
        self.assertEqual((slow(60), slow(30)), ([], [a]))

    def test_expired_and_recalled_stock_is_never_offered(self):
        a, b = self.item("Aaa"), self.item("Bbb")
        self.lot(a, 5, -1)
        lot = self.lot(b, 5, 500)
        self.assertEqual(self.got("slow"), {b: 5})
        for state in ("confirmed", "pending"):
            with self.subTest(state=state):
                self.recall(b, lot, state)
                self.assertEqual(self.got("slow"), {})
                with self.assertRaises(ValidationFailed):
                    cl.price(self.db, self.ctx, [{"item_id": b, "batch": lot, "packs": 1, "discount_bp": 0}], today=TODAY)
        self.recall(b, lot, "not_ours")
        self.assertEqual(self.got("slow"), {b: 5})

    def recall(self, item, lot, state):
        self.db.conn.execute("PRAGMA foreign_keys=OFF")
        with self.db.transaction():
            self.db.execute("DELETE FROM recall_matches")
            self.db.execute("INSERT INTO recall_matches (id, org_id, notice_item_id, item_id, batch_id, match_basis,"
                            " qty_in_stock, status) VALUES (?,?,'notice-x',?,?,'batch_only',5,?)",
                            (new_id(), self.ctx.org_id, item, lot, state))
        self.db.conn.execute("PRAGMA foreign_keys=ON")

    def test_a_sweetener_is_what_a_supplier_lacks_less_a_month_of_ours(self):
        a, b, c = self.item("Aaa"), self.item("Bbb"), self.item("Ccc")
        for i in (a, b, c):
            self.months(i, dict.fromkeys(MONTHS12, 10))
        self.lot(a, 25, 700)
        self.lot(b, 8, 700)                                            # under a month of our own sales
        self.lot(c, 25, 700)                                           # nobody said it is lacking
        o = pp.create_order(self.db, self.ctx, supplier_id=self.s1, now=TODAY,
                            lines=[{"item_id": a, "packs": 5}, {"item_id": b, "packs": 5}, {"item_id": c, "packs": 5}])
        for i in (a, b):
            pp.set_line(self.db, self.ctx, o["id"], i, status="na", now=TODAY)
        r = self.offer()["sweet"]["rows"]
        self.assertEqual([(x["item_id"], x["packs"], x["supplier"]) for x in r], [(a, 15, "مورد أ")])

    def test_choices_outside_the_lists_are_refused(self):
        for kw in ({"days": 7}, {"months": 5}):
            with self.assertRaises(ValidationFailed):
                self.offer(**kw)


class TestPrice(Base):
    def setUp(self):
        super().setUp()
        self.a = self.item("Aaa", public_price=3333)
        self.b = self.item("Bbb", public_price=10000)
        self.la = self.lot(self.a, 10, 100, cost="20.00")
        self.lb = self.lot(self.b, 4, 500)                             # no cost known

    def lines(self, **kw):
        return [{"item_id": self.a, "batch": self.la, "packs": 3, "discount_bp": 2500, **kw},
                {"item_id": self.b, "batch": self.lb, "packs": 1, "discount_bp": 0}]

    def test_the_money_adds_up(self):
        p = cl.price(self.db, self.ctx, self.lines(), today=TODAY)
        self.assertEqual([(r["net"], r["total"]) for r in p["rows"]], [(2500, 7500), (10000, 10000)])
        self.assertEqual((p["total"], p["public"]), (17500, 19999))
        # 3 boxes at 20.00 cost 60.00 and bring 75.00; the box with no cost is counted apart, never as profit
        self.assertEqual((p["cost"], p["profit"], p["unknown_cost"]), (6000, 1500, 1))

    def test_impossible_lines_are_refused(self):
        for bad in ({"packs": 0}, {"packs": -1}, {"packs": "1.5"}, {"discount_bp": 10000}, {"discount_bp": -1},
                    {"packs": 11}, {"batch": "x"}, {"discount_bp": None}):
            with self.subTest(bad=bad), self.assertRaises(ValidationFailed):
                cl.price(self.db, self.ctx, self.lines(**bad), today=TODAY)
        for bad in (None, [], [1], self.lines() + self.lines()):
            with self.subTest(bad=bad), self.assertRaises(ValidationFailed):
                cl.price(self.db, self.ctx, bad, today=TODAY)

    def test_the_buyers_file_has_no_cost_and_no_formula(self):
        with self.db.transaction():
            self.db.execute("UPDATE items SET name_en='=1+1' WHERE id=?", (self.b,))
        ws = load_workbook(io.BytesIO(cl.workbook(self.db, self.ctx, self.lines(), today=TODAY))).active
        rows = [[c.value for c in r] for r in ws.iter_rows()]
        self.assertEqual(rows[1], ["الصنف", "الصلاحية", "الكمية (علبة)", "سعر الجمهور", "الخصم %",
                                   "سعر العلبة بعد الخصم", "الإجمالي"])
        self.assertEqual(rows[2][2:], [3, 33.33, 25, 25, 75])
        self.assertEqual((ws["A4"].value, ws["A4"].data_type), ("=1+1", "s"))
        self.assertEqual((rows[-1][2], rows[-1][-1]), (4, 175))
        self.assertNotIn("تكلفة", json.dumps(rows, ensure_ascii=False, default=str))

    def test_an_item_added_by_hand(self):
        r = cl.item_lines(self.db, self.ctx, self.b, today=TODAY)["rows"]
        self.assertEqual([(x["packs"], x["cost"]) for x in r], [(4, None)])
        with self.assertRaises(NotFound):
            cl.item_lines(self.db, self.ctx, self.item("Empty"), today=TODAY)

    def test_who_may_and_nothing_moves(self):
        n = self.db.one("SELECT count(*) n FROM stock_movements")["n"]
        self.offer()
        cl.workbook(self.db, self.ctx, self.lines(), today=TODAY)
        self.assertEqual(self.db.one("SELECT count(*) n FROM stock_movements")["n"], n)
        accounts.add_user(self.db, self.ctx, username="emp2", full_name="e", password="Invented-Pass-2026",
                          role_code="assistant")
        e = self.login("emp2", "Invented-Pass-2026")
        for call in (lambda: cl.offer(self.db, e), lambda: cl.price(self.db, e, self.lines()),
                     lambda: cl.item_lines(self.db, e, self.b), lambda: cl.workbook(self.db, e, self.lines())):
            with self.assertRaises(Forbidden):
                call()
        _org, other = self.second_tenant()
        self.assertEqual(cl.offer(self.db, other, today=TODAY)["slow"]["total"], 0)
        with self.assertRaises(NotFound):
            cl.price(self.db, other, self.lines(), today=TODAY)


class TestHttp(APICase):
    def test_routes(self):
        self.http_login()
        self.assertEqual(self.c.get("/api/procurement/clearance").status_code, 200)
        self.assertEqual(self.c.get("/api/procurement/clearance?months=x").status_code, 422)
        self.assertEqual(self.c.get("/api/procurement/clearance?item_id=x").status_code, 404)
        for path in ("clearance/price", "clearance.xlsx"):
            self.assertEqual(self.c.post(f"/api/procurement/{path}", json={"lines": []}, headers=H).status_code, 422)
