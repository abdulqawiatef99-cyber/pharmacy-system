"""An approval of a count posts the differences the approver read, and a service never has a stock (26/12/2026).

He read «2 missing, 100.00», ten boxes came, the shelf was counted again as 8, and the approval of the first report wrote off 12: the number
counted was the same, so the report was taken for the same. And a service took a balance by hand and by a count; it is sold without the
shelf, so nothing ever took it down again. Synthetic data."""
from decimal import Decimal

from app.catalog import service as cat
from app.core.errors import ValidationFailed
from app.inventory import adjust, service as inv
from app.inventory.counting import Counting
from tests.helpers import DBTestCase
from tests.test_codex_1012_s3_count_recount_unseen import CountCase


class TestTheReportHeRead(CountCase):
    def goods(self, qty):
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=self.pan, qty_delta=qty, batch_id=None, movement_type="opening" if qty > 0 else "sale", unit_cost=Decimal("2"))

    def count(self, sid, qty):
        r = self.post(f"/api/counts/{sid}/entries", {"item_id": self.pan, "qty": qty, "recount": True})
        self.assertEqual(r.status_code, 200, r.text)

    def approve(self, sid, seen):
        r = self.post(f"/api/counts/{sid}/approve", {"shortage_reason": "lost", "lines_confirmation": seen["lines_confirmation"]})
        return r.status_code, (r.json().get("error") or {}).get("code")

    def test_the_same_number_after_goods_came_is_another_difference(self):
        sid = self.new_count()
        self.count(sid, 8)
        seen = self.report(sid)
        self.assertEqual(seen["lines"][0]["difference"], -2)
        self.goods(10)
        self.count(sid, 8)
        self.assertEqual(self.approve(sid, seen), (409, "count_changed"))
        self.assertEqual((self.stock(), self.status(sid)), (20, "open"))
        now = self.report(sid)
        self.assertEqual(now["lines"][0]["difference"], -12)
        self.assertEqual(self.approve(sid, now), (200, None))
        self.assertEqual(self.stock(), 8)

    def test_what_moved_after_the_report_asks_for_no_new_one(self):
        """The count stands where it was made: a box sold since, and goods that came since, change neither the number nor the difference."""
        for moved in (-3, 10):
            with self.subTest(moved):
                before, sid = self.stock(), self.new_count()
                self.count(sid, before - 2)
                seen = self.report(sid)
                self.goods(moved)
                self.assertEqual(self.approve(sid, seen), (200, None))
                self.assertEqual(self.stock(), before - 2 + moved)

    def test_the_same_number_again_with_nothing_moved_is_the_same_report(self):
        sid = self.new_count()
        self.count(sid, 8)
        seen = self.report(sid)
        self.count(sid, 8)
        self.assertEqual(self.approve(sid, seen), (200, None))
        self.assertEqual(self.stock(), 8)


class TestAServiceHasNoStock(DBTestCase):
    def setUp(self):
        super().setUp()
        self.visit = cat.create_item(self.db, self.ctx, {"name_en": "Home visit", "is_service": 1, "public_price": 5000})
        self.c = Counting(self.db)

    def refused(self, f):
        with self.assertRaises(ValidationFailed) as e:
            f()
        self.assertEqual(e.exception.code, "service_no_stock")
        self.assertIn("«Home visit» خدمة", e.exception.message)

    def service(self, on: int):
        with self.db.transaction():
            self.db.execute("UPDATE items SET is_service=? WHERE id=?", (on, self.visit))

    def given_before(self, qty):
        """A stock that a release before this one let in."""
        self.service(0)
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=self.visit, qty_delta=qty, movement_type="adjustment")
        self.service(1)

    def stock(self):
        return self.db.one("SELECT coalesce(sum(qty),0) q FROM stock_balances WHERE item_id=?", (self.visit,))["q"]

    def test_no_door_gives_it_one(self):
        sid = self.c.create(self.ctx, title="a count")
        self.refused(lambda: adjust.adjust(self.db, self.ctx, self.visit, qty_delta=5, reason="found"))
        self.refused(lambda: adjust.adjust(self.db, self.ctx, self.visit, set_to=5, reason="found"))
        self.refused(lambda: self.c.record(self.ctx, sid, item_id=self.visit, qty=8))
        with self.assertRaises(ValidationFailed), self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=self.visit, qty_delta=1, movement_type="opening")
        self.assertEqual((self.stock(), self.db.one("SELECT count(*) n FROM stock_movements")["n"]), (0, 0))

    def test_what_it_has_from_before_can_be_taken_out(self):
        self.given_before(5)
        adjust.adjust(self.db, self.ctx, self.visit, set_to=2, reason="lost")
        self.assertEqual(self.stock(), 2)
        sid = self.c.create(self.ctx, title="a count")
        self.c.record(self.ctx, sid, item_id=self.visit, qty=0)
        self.c.approve(self.ctx, sid, shortage_reason="lost")
        self.assertEqual(self.stock(), 0)

    def test_what_a_sale_took_from_the_shelf_comes_back_to_it(self):
        """Sold as a box, its card made a service by an old release, and the customer brings it back: he is not sent away."""
        self.given_before(3)
        for n, kind in ((-1, "sale"), (1, "sale_return")):
            with self.db.transaction():
                inv.post_movement(self.db, self.ctx, item_id=self.visit, qty_delta=n, movement_type=kind, ref_type="sale", ref_id="1")
        self.assertEqual(self.stock(), 3)

    def test_a_count_begun_before_says_which_line_stops_it(self):
        sid = self.c.create(self.ctx, title="a count")
        self.service(0)
        self.c.record(self.ctx, sid, item_id=self.visit, qty=8)
        self.service(1)
        line = self.c.variances(self.ctx, sid)["lines"][0]
        self.assertEqual(line["problem"], "service_no_stock")
        self.assertIn("Home visit", line["problem_message"])
        stops = [i for i in self.c.precheck(self.ctx, sid)["blocking"] if i["item_id"] == self.visit]              # and the check before the approval says how it is put right
        self.assertIn("بصفر", stops[0]["fix"])
        self.c.record(self.ctx, sid, item_id=self.visit, qty=0)
        self.c.approve(self.ctx, sid)
        self.assertEqual((self.stock(), self.db.one("SELECT status FROM count_sessions WHERE id=?", (sid,))["status"]), (0, "approved"))
