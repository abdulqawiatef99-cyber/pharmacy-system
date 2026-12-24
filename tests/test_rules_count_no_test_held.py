"""Rules of the stock count that no test held (24/12/2026). One small mistake at a time was put into the count, and every test that runs that
line was asked: these are the mistakes that nobody noticed and that matter. Synthetic data only."""
from datetime import timedelta
from decimal import Decimal

from app.core.clock import local_today
from app.core.errors import ValidationFailed
from app.inventory import service as inv
from tests.refusals import Refusals
from tests.test_counting import CountCase

GONE = "مش موجودين على الرف"


class Case(Refusals, CountCase):
    """Item a: ten of the lot OLD and ten of NEW. Items b and c: five and seven with no lot. Each unit cost 2.00."""

    def sold(self, item, n, lot=None):
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=-n, batch_id=lot, movement_type="sale")

    def count(self, sid, item, n, place="", lot=None):
        self.cnt.record(self.ctx, sid, item_id=item, qty=n, location=place, batch_id=lot)

    def problem(self, sid):
        return [r.get("problem") for r in self.cnt.variances(self.ctx, sid)["lines"]]

    def zero(self, sid, **more):
        v = self.cnt.variances(self.ctx, sid)
        return self.cnt.approve(self.ctx, sid, zero_uncounted=True, zero_reason="lost", reason=GONE, shortage_reason="lost",
                                uncounted_item_ids=[u["item_id"] for u in v["uncounted_with_stock"]],
                                uncounted_confirmation=v["uncounted_confirmation"], **more)


class TestCountedInTwoPlaces(Case):
    def test_what_is_sold_after_both_were_counted_stops_nothing(self):
        """Three on the shelf and two in the store room, another item sold between them, then one of this: both its places were counted before
        it was sold, so the count is right as it stands, five less one."""
        sid = self.cnt.create(self.ctx, title="جرد")
        self.count(sid, self.b, 3, "الرف")
        self.sold(self.c, 1)
        self.count(sid, self.b, 2, "المخزن")
        self.sold(self.b, 1)
        self.assertEqual(self.problem(sid), [None])
        self.assertEqual(self.cnt.approve(self.ctx, sid)["adjustment_lines"], 0)
        self.assertEqual(inv.stock_for_item(self.db, self.ctx, self.b)["total_qty"], 4)

    def test_what_is_sold_between_them_does(self):
        sid = self.cnt.create(self.ctx, title="جرد")
        self.count(sid, self.b, 3, "الرف")
        self.sold(self.b, 1)
        self.count(sid, self.b, 2, "المخزن")
        self.assertEqual(self.problem(sid), ["moved_between_counts"])

    def test_another_lot_sold_between_them_is_not_this_one(self):
        sid = self.cnt.create(self.ctx, title="جرد")
        self.count(sid, self.a, 6, "الرف", self.ba2)
        self.sold(self.a, 1, self.ba1)
        self.count(sid, self.a, 4, "المخزن", self.ba2)
        self.assertEqual(self.problem(sid), [None])
        self.sold(self.a, 1, self.ba2)
        self.count(sid, self.a, 1, "الشباك", self.ba2)
        self.assertEqual(self.problem(sid), ["moved_between_counts"])


class TestWhatWasNotCounted(Case):
    def test_a_balance_below_zero_is_brought_up_to_zero(self):
        """Eight were sold of five: zeroing what was not counted adds three, and asks for no lot to take them from."""
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=self.b, qty_delta=-8, movement_type="sale", allow_negative=True)
        sid = self.cnt.create(self.ctx, title="جرد", scope="items", item_ids=[self.b, self.c])
        self.count(sid, self.c, 7)
        self.zero(sid)
        self.assertEqual([inv.stock_for_item(self.db, self.ctx, x)["total_qty"] for x in (self.b, self.c)], [0, 7])
        self.assertEqual(inv.verify_balances(self.db, self.ctx.org_id), [])

    def test_the_owner_is_told_what_has_no_cost(self):
        """Item a, short by one, and item c, not counted, have no recorded cost; b was not counted either and cost 2.00 a unit. The notice says
        10.00 for the lines that have a cost, and that two have none, or it would read as the whole loss."""
        with self.db.transaction():
            self.db.execute("DELETE FROM item_costs WHERE item_id IN (?,?)", (self.a, self.c))
        sid = self.cnt.create(self.ctx, title="جرد")
        self.count(sid, self.a, 19)
        self.zero(sid)
        self.assertEqual(self.db.one("SELECT title FROM notifications WHERE kind='stock_loss'")["title"],
                         "تسوية جرد «جرد»: شطب 3 سطر — 13 وحدة (10.00 ج بالتكلفة للسطور اللي ليها تكلفة، ومش شامل 2 بدون تكلفة مسجلة)")


    def test_the_answer_to_zeroing_is_yes_or_no(self):
        sid = self.cnt.create(self.ctx, title="جرد")
        self.count(sid, self.a, 20)
        for flag in ("yes", 1, None):
            with self.subTest(flag=flag):
                self.refused(ValidationFailed, "قيمة تصفير الأصناف غير المجرودة غير صحيحة", lambda: self.cnt.approve(self.ctx, sid, zero_uncounted=flag, reason=GONE))


class TestTheSmallCountOfTheDay(Case):
    def test_with_nothing_left_to_count_there_is_none(self):
        """Everything on the shelf was counted this fortnight: no empty count is opened."""
        sid = self.cnt.create(self.ctx, title="جرد")
        for item, n in ((self.a, 20), (self.b, 5), (self.c, 7)):
            self.count(sid, item, n)
        self.refused(ValidationFailed, "مفيش أصناف تتجرد النهارده (كل اللي عليه رصيد اتجرد في آخر أسبوعين)", lambda: self.cnt.create_daily(self.ctx))

    def test_it_takes_what_was_not_counted_lately(self):
        sid = self.cnt.create(self.ctx, title="جرد")
        self.count(sid, self.a, 20)
        self.assertEqual({p["item_id"] for p in self.cnt.daily_pick(self.ctx)}, {self.b, self.c})


class TestTheShelfNeverGoesBelowZero(Case):
    def test_whatever_takes_from_it(self):
        """The one writer of the stock: more than a lot holds is refused for every kind of movement, though another lot of the item has it."""
        from app.core.errors import Conflict
        from app.core.messages import msg
        for kind in ("sale", "damage", "adjustment", "supplier_return", "purchase_reversal"):
            with self.subTest(kind):
                def take(n, kind=kind):
                    with self.db.transaction():
                        inv.post_movement(self.db, self.ctx, item_id=self.a, qty_delta=-n, batch_id=self.ba1, movement_type=kind, unit_cost=Decimal("2"))
                e = self.refused(Conflict, msg("inventory.stock_gone"), lambda: take(11), code="insufficient_stock")
                self.assertEqual((e.details["available"], e.details["requested"]), (10, 11))
        self.assertEqual(self.db.one("SELECT count(*) n FROM stock_movements WHERE qty_delta<0")["n"], 0)

    def test_a_lot_that_ends_exactly(self):
        self.sold(self.a, 10, self.ba1)
        self.assertEqual(inv.batch_qty(self.db, self.ctx.org_id, self.ctx.branch_id, self.a, self.ba1), 0)


class TestTheOwnersLotOfAnotherDay(Case):
    def test_a_surplus_on_an_item_with_an_expired_lot_waits_for_its_lot(self):
        """One more than the books say, on an item with a lot that has expired: it is not put on the shelf untracked, and the lot he picks takes it."""
        with self.db.transaction():
            old = inv.get_or_create_batch(self.db, self.ctx, self.b, "OUT", (local_today() - timedelta(days=40)).isoformat())
            good = inv.get_or_create_batch(self.db, self.ctx, self.b, "IN", (local_today() + timedelta(days=400)).isoformat())
        sid = self.cnt.create(self.ctx, title="جرد")
        self.count(sid, self.b, 6)
        line = self.cnt.variances(self.ctx, sid)["lines"][0]
        self.assertEqual((line["problem"], {c["id"]: c["expired"] for c in line["batch_choices"]}), ("surplus_requires_batch", {old: True, good: False}))
        self.cnt.assign_surplus_batch(self.ctx, sid, item_id=self.b, batch_id=good)
        self.cnt.approve(self.ctx, sid)
        self.assertEqual(inv.batch_qty(self.db, self.ctx.org_id, self.ctx.branch_id, self.b, good), 1)
