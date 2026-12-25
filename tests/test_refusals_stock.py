"""The refusals of the stock count, the hand adjustment, the hospital's store and the pack correction that no test had ever seen
(counted on 24/12/2026: every test that needs no browser was run, and each line that refuses was looked at).

Every one is refused in the program's words, and not one row of the pharmacy is different after it. Synthetic data only."""
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from app.catalog import repack, service as cat
from app.core.clock import local_today
from app.core.errors import Conflict, NotFound, ValidationFailed
from app.core.messages import msg
from app.inventory import adjust, hospital_store as hs, service as inv
from app.inventory.counting import COUNT_HARD_MAX
from tests.refusals import Refusals
from tests.test_counting import CountCase

LATER = (local_today() + timedelta(days=400)).isoformat()


class Case(Refusals, CountCase):
    """Item a: ten of the lot OLD and ten of NEW. Items b and c: five and seven with no lot. Each unit cost 2.00."""

    def open(self, **more):
        return self.cnt.create(self.ctx, title="جرد", **more)


class TestTheCount(Case):
    def test_a_reason_is_words(self):
        sid = self.open()
        self.refused(ValidationFailed, "اكتب السبب كنص", lambda: self.cnt.record(self.ctx, sid, item_id=self.a, qty=1, reason=5))
        self.cnt.record(self.ctx, sid, item_id=self.a, qty=25)
        self.refused(ValidationFailed, "اكتب السبب كنص", lambda: self.cnt.assign_surplus_batch(self.ctx, sid, item_id=self.a, batch_id=self.ba2, reason=["x"]))

    def test_one_lot_or_a_new_one(self):
        sid = self.open()
        self.refused(ValidationFailed, "اختر تشغيلة موجودة أو اكتب تشغيلة جديدة، مش الاتنين",
                     lambda: self.cnt.record(self.ctx, sid, item_id=self.a, qty=1, batch_id=self.ba1, new_batch=("N1", LATER, "day")))

    def test_adding_to_a_count_stops_at_the_same_ceiling(self):
        """60,000 and then 60,000 more on the same shelf: neither is above the ceiling, the two are."""
        sid = self.open()
        self.cnt.record(self.ctx, sid, item_id=self.b, qty=60000, reason="رقم كبير بسبب", confirm_big_difference=True)
        e = self.refused(ValidationFailed, code="count_qty_over_ceiling",
                         words=f"الكمية {120000:,} أكتر من 100,000 وحدة ومش مقبولة في الجرد. راجع الرقم (ممكن يكون فيه صفر زيادة)",
                         call=lambda: self.cnt.record(self.ctx, sid, item_id=self.b, qty=60000, mode="add", reason="رقم كبير بسبب", confirm_repeat=True))
        self.assertGreater(120000, COUNT_HARD_MAX)
        self.assertEqual(e.status, 422)


class TestTheHandAdjustment(Case):
    def adjust(self, **more):
        return lambda: adjust.adjust(self.db, self.ctx, self.b, **{"reason": "lost", **more})

    def test_what_is_typed(self):
        for typed, words in (({"qty_delta": -1, "reason": "gone"}, "اختر السبب"),
                             ({"qty_delta": -1, "note": 5}, "اكتب الملاحظة كنص"),
                             ({"set_to": -1}, "الرصيد الجديد غير صحيح"),
                             ({"set_to": 1.5}, "الرصيد الجديد غير صحيح"),
                             ({"set_to": True}, "الرصيد الجديد غير صحيح")):
            with self.subTest(typed=typed):
                self.refused(ValidationFailed, words, self.adjust(**typed))

    def test_never_more_than_the_shelf_holds(self):
        """The plan of a removal is asked by the count before its approval and by the removal itself."""
        for item, held in ((self.a, 20), (self.b, 5)):
            with self.subTest(held=held):
                self.assertEqual(sum(n for _, n in adjust.plan_take(self.db, self.ctx, item, held, batch_id=None, reason="lost")), held)
                self.refused(Conflict, "الكمية أكبر من الرصيد المسجل", code="insufficient_stock",
                             call=lambda: adjust.plan_take(self.db, self.ctx, item, held + 1, batch_id=None, reason="lost"))

    def test_a_report_of_no_period(self):
        self.refused(ValidationFailed, "اختر الفترة", lambda: adjust.loss_report(self.db, self.ctx, "", "2026-12-24"))

    def test_nothing_moves_in_no_branch(self):
        nowhere = replace(self.ctx, branch_id=None)
        self.refused(ValidationFailed, msg("sale.branch_required"),
                     lambda: inv.post_movement(self.db, nowhere, item_id=self.b, qty_delta=1, movement_type="adjustment"))


class TestTheHospitalsStore(Case):
    def setUp(self):
        super().setUp()
        hs.set_enabled(self.db, self.ctx, True)

    def load(self, *lines, ctx=None, ref="manual-of-this-test"):
        return lambda: hs.post_opening(self.db, ctx or self.ctx, list(lines), ref)

    def line(self, **more):
        return {"item_id": self.b, "units": 6, "expiry_date": LATER, "batch_no": "H1", "unit_cost": "12", **more}

    def test_its_opening_stock(self):
        service = cat.create_item(self.db, self.ctx, {"name_ar": "قياس تجربة", "public_price": 1000, "is_service": 1})
        nowhere = replace(self.ctx, branch_id=None)
        for call, words in ((self.load(self.line(), "a line"), "سطر 2: غير صحيح"),
                            (self.load(self.line(), self.line(item_id=service)), "سطر 2: خدمة مالهاش مخزون"),
                            (self.load(*[self.line()] * (hs.MAX_ROWS + 1)), f"أكتر من {hs.MAX_ROWS} سطر"),
                            (self.load(self.line(), ctx=nowhere), "لا يوجد فرع محدد"),
                            (lambda: hs.stock(self.db, nowhere), "لا يوجد فرع محدد")):
            with self.subTest(words=words):
                self.refused(ValidationFailed, words, call)

    def test_a_lot_of_the_pharmacys_is_never_turned_into_the_hospitals(self):
        """The pharmacy holds a lot whose number is the one the hospital's line would take: its three units stay the pharmacy's."""
        with self.db.transaction():
            lot = inv.get_or_create_batch(self.db, self.ctx, self.b, "HK-H1", LATER, "day")
            inv.post_movement(self.db, self.ctx, item_id=self.b, qty_delta=3, batch_id=lot, movement_type="opening", unit_cost=Decimal("2"))
        with mock.patch.object(inv, "get_or_create_batch", return_value=lot):
            self.refused(Conflict, "التشغيلة HK-H1 بتاعة الصيدلية", self.load(self.line()), code="pharmacy_lot")
        self.assertEqual(self.db.one("SELECT owner FROM batches WHERE id=?", (lot,))["owner"], "pharmacy")

    def test_what_was_written_is_counted_before_it_stays(self):
        """A line that is written with another quantity takes the whole load back."""
        post = inv.post_movement

        def one_short(db, ctx, **k):
            return post(db, ctx, **{**k, "qty_delta": k["qty_delta"] - 1})
        with mock.patch.object(inv, "post_movement", side_effect=one_short):
            self.refused(Conflict, "عدد أو مجموع الرصيد اللي اتسجل مش مطابق للي اتقرا، ومااتسجلش أي رصيد", self.load(self.line()), code="mismatch")

    def test_a_file_with_nothing_to_move_or_too_much(self):
        head = ",".join(hs.CSV_COLUMNS) + "\n"
        self.refused(ValidationFailed, "مفيش ولا سطر ينفع يتنقل", lambda: hs.load_estock_csv(self.db, self.ctx, head + "1,2,no-such-code,x,1,2027-01-01,5,9\n", confirm=True))
        self.refused(ValidationFailed, "الملف كبير جدًا", lambda: hs.read_estock_csv(self.db, self.ctx, "x" * 20_000_001))

    def test_a_database_that_does_not_know_the_store_yet(self):
        with mock.patch.object(hs, "_has_owner", return_value=False):
            self.refused(Conflict, "قاعدة البيانات محتاجة تحديث الأول", lambda: hs.set_enabled(self.db, self.ctx, True), code="needs_update")


class TestThePackCorrection(Case):
    def fix(self, item=None, pack=10, **more):
        return lambda: repack.correct_pack(self.db, self.ctx, item or self.b, pack, "العبوة اتسجلت غلط", **more)

    def test_while_it_is_being_counted(self):
        sid = self.open()
        self.cnt.record(self.ctx, sid, item_id=self.b, qty=5)
        self.refused(Conflict, "الصنف في جرد مفتوح: اعتمد الجرد أو الغيه الأول", self.fix(), code="pack_in_count")
        self.cnt.cancel(self.ctx, sid)
        self.assertTrue(self.fix()()["done"])

    def test_with_a_balance_below_zero(self):
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=self.b, qty_delta=-6, movement_type="adjustment", allow_negative=True)
        self.refused(Conflict, "فيه رصيد بالسالب على الصنف ده: اعمل جرد للصنف الأول وبعدين صحّح العبوة", self.fix(), code="pack_negative")

    def test_into_an_item_that_exists_already(self):
        cat.create_item(self.db, self.ctx, {"name_en": "Cataflam 50mg 20 tab", "pack_size": 10}, force=True)
        self.refused(Conflict, "فيه صنف تاني بنفس الاسم والعبوة الجديدة: ادمجهم الأول أو فرّق الاسم", self.fix(), code="pack_duplicate")

    def test_the_name_of_the_small_unit_and_an_item_that_is_not_there(self):
        for name in ("", "   ", "x" * 31, 5):
            with self.subTest(name=name):
                self.refused(ValidationFailed, "اكتب اسم الوحدة الصغيرة (من 1 لـ 30 حرف)", self.fix(base_unit_name=name))
        self.refused(NotFound, "الصنف غير موجود", self.fix("no-such-item", expected_pack=1))
