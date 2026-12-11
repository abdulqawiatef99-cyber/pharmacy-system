"""Batch 3, item 4: a zeroing refusal sends the cashier to «قايمة الأصناف اللي ماتجردتش», not to the report's
reason column.

`expired_exceeds_expired_stock` is refused from two places. Zeroing what was not counted with «منتهي الصلاحية» is
fixed in the uncounted list — the list that names those items and holds the zeroing reason — and the check used to
send that person to «تقرير الجرد ← عمود السبب», a column only counted lines have: the item they were told to fix
was not in it. The same code on a counted line keeps that line's own pointer, so neither path sends anyone to the
other's screen. Only the place changes; every word of the message and of the fix stays the one it always was.

Synthetic data only; no pharmacy's own names, amounts or quantities.
"""
from decimal import Decimal

from app.catalog import service as cat
from app.core.errors import Conflict
from app.inventory import service as inv
from app.inventory.counting import Counting
from tests.helpers import DBTestCase

UNCOUNTED_LIST = "قايمة الأصناف اللي ماتجردتش"        # where the zeroing reason is chosen (zero_reason_*)
REASON_COLUMN = "تقرير الجرد ← عمود السبب"           # where a counted line's own reason is chosen
FIX = "اختار تشغيلة المنتهي، أو سجّل الباقي بسببه"    # the words of this refusal, unchanged


class TestWhereTheZeroingRefusalIsFixed(DBTestCase):
    def setUp(self):
        super().setUp()
        self.cnt = Counting(self.db)
        self.a = cat.create_item(self.db, self.ctx, {"name_en": "Panadol 500mg 24 tab", "location": "A1"})
        self.b = cat.create_item(self.db, self.ctx, {"name_en": "Cataflam 50mg 20 tab", "location": "B2"})
        with self.db.transaction():
            # an expired lot holding 1 of the 6 units: too little to cover a zeroing of the whole item
            self.gone = inv.get_or_create_batch(self.db, self.ctx, self.b, "GONE", "2020-01-31")
            for batch, qty in ((None, 5), (self.gone, 1)):
                inv.post_movement(self.db, self.ctx, item_id=self.b, qty_delta=qty, batch_id=batch,
                                  movement_type="opening", unit_cost=Decimal("2"))
            inv.post_movement(self.db, self.ctx, item_id=self.a, qty_delta=5, movement_type="opening",
                              unit_cost=Decimal("2"))

    def zeroing(self, **chosen):
        """The zeroing the screen sends: the uncounted list and its revision, plus whatever the approver chose.
        Returns the session, the check's answer and the same arguments, so the approval can be asked too."""
        if getattr(self, "_open", None):                               # one open full count at a time
            self.cnt.cancel(self.ctx, self._open)
        sid = self.cnt.create(self.ctx, title="جرد")
        self._open = sid
        self.cnt.record(self.ctx, sid, item_id=self.a, qty=5)          # counted with no difference
        v = self.cnt.variances(self.ctx, sid)
        ids = [u["item_id"] for u in v["uncounted_with_stock"]]
        self.assertEqual(ids, [self.b])                                # the 6 units nobody counted
        args = dict(zero_uncounted=True, reason="مش على الرف خالص", uncounted_item_ids=ids,
                    uncounted_confirmation=v["uncounted_confirmation"])
        args.update(chosen)
        return sid, self.cnt.precheck(self.ctx, sid, **args), args

    def test_zeroing_an_uncounted_item_as_expired_names_the_uncounted_list(self):
        sid, p, args = self.zeroing(zero_reason="expired")
        self.assertEqual([i["code"] for i in p["blocking"]], ["expired_exceeds_expired_stock"])
        expired = p["blocking"][0]
        self.assertEqual(expired["item_id"], self.b)
        # the approval itself still refuses the count with the code it always did
        with self.assertRaises(Conflict) as e:
            self.cnt.approve(self.ctx, sid, **args)
        self.assertEqual(e.exception.code, "expired_exceeds_expired_stock")
        # the same place the other zeroing refusals name: one list, so one place to go and fix it
        asked = [i for i in self.zeroing()[1]["blocking"] if i["code"] == "zero_reason_required"]
        self.assertEqual(len(asked), 1)
        self.assertEqual(expired["fix_where"], asked[0]["fix_where"])
        self.assertIn(UNCOUNTED_LIST, expired["fix_where"])
        self.assertNotIn(REASON_COLUMN, expired["fix_where"])
        self.assertEqual(expired["fix"], FIX)                          # the words do not change
        # a zeroing reason the approval refuses for a decrease is fixed in the same list
        refused = [i for i in self.zeroing(zero_reason="found")[1]["blocking"] if i["code"] == "validation_failed"]
        self.assertEqual(len(refused), 1)
        self.assertEqual(refused[0]["fix_where"], asked[0]["fix_where"])

    def test_the_same_refusal_on_a_counted_line_still_points_at_that_line(self):
        sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.ctx, sid, item_id=self.b, qty=2)          # 6 in the books, 2 counted, 1 of them expired
        p = self.cnt.precheck(self.ctx, sid, shortage_reason="expired")
        self.assertEqual([i["code"] for i in p["blocking"]], ["expired_exceeds_expired_stock"])
        line = p["blocking"][0]
        self.assertEqual(line["item_id"], self.b)
        self.assertEqual(line["fix_where"], REASON_COLUMN)             # that line's reason, where it always was
        self.assertEqual(line["fix"], FIX)
        with self.assertRaises(Conflict) as e:
            self.cnt.approve(self.ctx, sid, shortage_reason="expired")
        self.assertEqual(e.exception.code, "expired_exceeds_expired_stock")
