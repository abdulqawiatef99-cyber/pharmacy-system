"""كشكول النواقص كشاشة محادثة (21/12/2026): الردّ، والصورة من الكاميرا أو الملف، وتحويل صنفًا صنفًا،
وعلامة «مطلوب» و«وصل» بيد صاحب الصلاحية، وتلميح فاتورة الشراء (وليس علامة)، واقتراح المساعد المحلي
(يقترح فقط)، وعدّاد ما لم يُقرأ.

What this file holds the program to (the agreed plan, plans/shortage-book-chat-agreed-draft-2026-12-21.md):
- المفتاح مغلق من أول يوم، ولا يفتحه إلا المالك، وكل مسار جديد يفحصه على السيرفر: مغلق = الشكل الجديد غير
  موجود لأي شخص، حتى للمالك، والشاشة القديمة تعمل كما هي؛
- رسالة واحدة قد تذكر صنفين: لكل صنف سطره في shortage_book_conversions، وكل واحد يُعلَّم ويُقفل وحده،
  والصنف الواحد من الرسالة الواحدة يُرفض في المرة الثانية؛
- العلامات يدوية: «مطلوب» ثم «وصل»، خطوة واحدة في كل اتجاه، والحالتان الباقيتان من دورة الطلب في الجدول
  ولا تُكتبان من هذه النسخة؛
- فاتورة شراء معتمدة بعد «مطلوب» تُقرأ كتلميح بجانب العلامة، ولا تغيّر العلامة؛
- المساعد لا يكتب في صنف ولا مخزون ولا ملاحظة: سطوره هو فقط، ومقترحاته مسقوفة، وغير المقبول منها يُمسح
  بعد ٩٠ يومًا؛
- النص كما كُتب (الشاشة هي التي تهربه)، والصور بالمعرّف وراء الصلاحية؛
- النسخ الاحتياطي والاسترجاع يغطيان الجداول والصور الجديدة؛
- مفتاح الإرسال نفسه لا يكتب الرسالة مرتين، وتحويلان في نفس اللحظة لا يكتبان صنفًا مرتين.
"""
import json
import threading
import time
from datetime import datetime, timedelta, timezone

from app import config
from app.catalog import service as cat
from app.core import backup
from app.core import people
from app.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from app.db import Database, new_id
from app.procurement import purchase_plan
from app.procurement import shortage_assist as assist
from app.procurement import shortage_book as book
from app.procurement import suppliers as sup
from tests.helpers import DBTestCase
from tests.test_api import APICase, H

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 60
JPG = b"\xff\xd8\xff\xe0" + b"1" * 60
PW = "Staff-Pass-2026"


def _iso(dt: datetime) -> str:
    """Same shape the program writes (accounts.iso): UTC with microseconds and a Z."""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class Base(APICase):
    def setUp(self):
        super().setUp()
        self.up = self.s.upload_dir
        # أسماء تخص هذا الملف: APICase ينشئ صنفًا باسم Panadol 500mg بنفسه
        self.pan = cat.create_item(self.db, self.ctx, {"name_en": "Panadol Extra 500mg 24 tab",
                                                       "name_ar": "بنادول اكسترا ٥٠٠",
                                                       "pack_size": 2, "public_price": 4000})
        self.amox = cat.create_item(self.db, self.ctx, {"name_en": "Amoxicillin 500mg 20 cap",
                                                        "name_ar": "اموكسيسيلين ٥٠٠", "pack_size": 3,
                                                        "public_price": 9000})
        people.add_user(self.db, self.ctx, username="asst", full_name="منى", password=PW, role_code="assistant")
        people.add_user(self.db, self.ctx, username="mgr", full_name="مدير", password=PW, role_code="manager")
        self.a = self.login("asst", PW)
        self.mgr = self.login("mgr", PW)
        self.aid = self.a.user_id

    def open_chat(self):
        return book.set_chat_enabled(self.db, self.ctx, True)

    def approved_invoice(self, item_id, qty=5, at=None, invoice_no="INV-77"):
        """A purchase invoice already approved and holding the item — the two tables the hint reads, written
        directly: the hint is a read, and the invoice's stock side is another test's business."""
        iid, lid = new_id(), new_id()
        at = at or _iso(datetime.now(timezone.utc) + timedelta(seconds=30))
        with self.db.transaction():
            self.db.execute("INSERT INTO purchase_invoices (id, org_id, branch_id, supplier_id, invoice_no,"
                            " invoice_date, status, source_type, approved_by, approved_at)"
                            " VALUES (?,?,?,?,?,?,?,?,?,?)",
                            (iid, self.ctx.org_id, self.ctx.branch_id, None, invoice_no, at[:10], "approved",
                             "manual", self.ctx.user_id, at))
            self.db.execute("INSERT INTO purchase_invoice_lines (id, invoice_id, org_id, line_no, raw_name,"
                            " item_id, match_status, qty) VALUES (?,?,?,?,?,?,?,?)",
                            (lid, iid, self.ctx.org_id, 1, "صنف", item_id, "confirmed", qty))
        return iid


class TestTheSwitch(Base):
    """الشاشة الجديدة غير موجودة ما دام المفتاح مغلقًا: كل مسار جديد يرفض، لأي شخص، على السيرفر."""

    def test_it_is_closed_by_default(self):
        self.assertFalse(book.chat_enabled(self.db, self.ctx.org_id))
        self.assertFalse(book.chat_state(self.db, self.ctx)["enabled"])

    def test_every_new_route_refuses_while_it_is_closed_even_for_the_owner(self):
        m = book.post(self.db, self.up, self.ctx, "بنادول خلص")
        for call in (lambda: book.states(self.db, self.ctx, [m["id"]]),
                     lambda: book.mark(self.db, self.ctx, m["id"], "any", "requested"),
                     lambda: book.seen(self.db, self.ctx, m["id"]),
                     lambda: book.convert_check(self.db, self.ctx, m["id"], self.pan),
                     lambda: book.suggestion_decide(self.db, self.ctx, m["id"], "any", "rejected")):
            with self.assertRaises(Conflict) as caught:
                call()
            self.assertEqual(caught.exception.code, "shortage_chat_off")
        self.assertEqual(book.unread(self.db, self.ctx), 0)

    def test_every_role_is_refused_while_it_is_closed(self):
        m = book.post(self.db, self.up, self.a, "بنادول خلص")
        for ctx in (self.ctx, self.mgr, self.a):
            with self.assertRaises(Conflict) as caught:
                book.mark(self.db, ctx, m["id"], "any", "requested")
            self.assertEqual(caught.exception.code, "shortage_chat_off")

    def test_the_old_screen_still_works_while_it_is_closed(self):
        m = book.post(self.db, self.up, self.a, "بنادول خلص من الرف")
        rows = book.listing(self.db, self.ctx, 200)
        self.assertEqual([r["id"] for r in rows], [m["id"]])
        self.assertNotIn("suggestions", rows[0])             # الشكل القديم لا يتغيّر وهو مغلق
        self.assertEqual(book.convert(self.db, self.ctx, m["id"], self.pan)["item_id"], self.pan)

    def test_a_reply_is_refused_while_it_is_closed(self):
        first = book.post(self.db, self.up, self.a, "بنادول خلص")
        with self.assertRaises(Conflict):
            book.post(self.db, self.up, self.a, "رد", reply_to=first["id"])

    def test_only_the_owner_opens_it(self):
        with self.assertRaises(Forbidden) as caught:
            book.set_chat_enabled(self.db, self.mgr, True)
        self.assertEqual(caught.exception.code, "owner_only")
        with self.assertRaises(ValidationFailed):
            book.set_chat_enabled(self.db, self.ctx, "yes")
        self.assertTrue(self.open_chat()["enabled"])
        self.assertTrue(book.chat_enabled(self.db, self.ctx.org_id))
        self.assertFalse(book.set_chat_enabled(self.db, self.ctx, False)["enabled"])
        rows = self.db.all("SELECT action FROM audit_log WHERE action='settings.shortage_chat' ORDER BY at")
        self.assertEqual(len(rows), 2)                      # الفتح والإغلاق مكتوبان في سجل العمليات

    def test_a_person_without_the_book_permission_cannot_even_read_the_settings(self):
        people.set_exception(self.db, self.ctx, self.aid, "shortages.book", "deny")
        closed = self.login("asst", PW)
        with self.assertRaises(Forbidden):
            book.chat_state(self.db, closed)


class TestTheConversation(Base):
    def setUp(self):
        super().setUp()
        self.open_chat()

    def test_a_reply_keeps_the_message_it_answers(self):
        first = book.post(self.db, self.up, self.a, "اموكسيسيلين ٥٠٠ خلص")
        answer = book.post(self.db, self.up, self.ctx, "وصل من المخزن", reply_to=first["id"])
        self.assertEqual(answer["reply_to_id"], first["id"])
        self.assertEqual(answer["reply_to"]["preview"], "اموكسيسيلين ٥٠٠ خلص")
        self.assertEqual(answer["reply_to"]["by_name"], "منى")

    def test_a_reply_to_a_message_of_another_pharmacy_is_refused(self):
        _org, other = self.second_tenant()
        foreign = book.post(self.db, self.up, other, "رسالة الصيدلية الثانية")
        with self.assertRaises(NotFound):
            book.post(self.db, self.up, self.a, "رد", reply_to=foreign["id"])
        with self.assertRaises(NotFound):
            book.post(self.db, self.up, self.a, "رد", reply_to="no-such-message")

    def test_a_picture_only_message_is_quoted_as_a_picture(self):
        first = book.post(self.db, self.up, self.a, "", [(PNG, "رف.png")])
        answer = book.post(self.db, self.up, self.ctx, "شوفت الصورة", reply_to=first["id"])
        self.assertEqual(answer["reply_to"]["preview"], "image")

    def test_the_ten_second_refresh_returns_only_what_came_after(self):
        first = book.post(self.db, self.up, self.a, "اول رسالة")
        second = book.post(self.db, self.up, self.a, "تاني رسالة")
        self.assertEqual([m["id"] for m in book.listing(self.db, self.ctx, 50, after=first["id"], chat=True)],
                         [second["id"]])
        with self.assertRaises(NotFound):
            book.listing(self.db, self.ctx, 50, after="no-such-message", chat=True)

    def test_the_states_call_answers_for_the_messages_on_the_screen_only(self):
        first = book.post(self.db, self.up, self.a, "اول رسالة")
        book.post(self.db, self.up, self.a, "تاني رسالة")
        rows = book.states(self.db, self.ctx, [first["id"]])
        self.assertEqual([r["id"] for r in rows], [first["id"]])

    def test_the_unread_count_is_per_person_and_clears_on_seen(self):
        first = book.post(self.db, self.up, self.a, "اول رسالة")
        self.assertEqual(book.unread(self.db, self.ctx), 1)          # رسالة منى، والمالك لم يقرأها
        self.assertEqual(book.unread(self.db, self.a), 0)            # رسالتها هي لا تُعدّ لها
        book.seen(self.db, self.ctx, first["id"])
        self.assertEqual(book.unread(self.db, self.ctx), 0)
        book.post(self.db, self.up, self.a, "تاني رسالة")
        self.assertEqual(book.unread(self.db, self.ctx), 1)

    def test_an_old_message_seen_after_a_new_one_does_not_move_the_counter_backwards(self):
        first = book.post(self.db, self.up, self.a, "اول رسالة")
        second = book.post(self.db, self.up, self.a, "تاني رسالة")
        book.seen(self.db, self.ctx, second["id"])
        book.seen(self.db, self.ctx, first["id"])                    # فتح رسالة قديمة
        self.assertEqual(book.unread(self.db, self.ctx), 0)


class TestConvertingItemByItem(Base):
    def setUp(self):
        super().setUp()
        self.open_chat()

    def test_one_message_naming_two_items_converts_both_each_on_its_own(self):
        m = book.post(self.db, self.up, self.a, "اموكسيسيلين وبنادول خلصوا")
        first = book.convert(self.db, self.ctx, m["id"], self.amox, 3)
        second = book.convert(self.db, self.ctx, m["id"], self.pan, 1)
        self.assertEqual(first["item_id"], self.amox)
        self.assertEqual(second["item_id"], self.pan)
        rows = self.db.all("SELECT item_id, qty, status FROM shortage_book_conversions WHERE message_id=?"
                           " ORDER BY rowid", (m["id"],))
        self.assertEqual([(r["item_id"], r["qty"], r["status"]) for r in rows],
                         [(self.amox, 3, None), (self.pan, 1, None)])
        self.assertEqual([c["item_id"] for c in second["message"]["conversions"]], [self.amox, self.pan])
        for item in (self.amox, self.pan):                    # كل صنف على قائمة النواقص، بملاحظة الرسالة
            row = [x for x in sup.shortages(self.db, self.ctx) if x["id"] == item][0]
            self.assertEqual(row["note"], "اموكسيسيلين وبنادول خلصوا")
        self.assertEqual(second["message"]["converted_item_id"], self.amox)   # العمود القديم يحمل الأول

    def test_the_same_item_from_the_same_message_is_refused_once(self):
        m = book.post(self.db, self.up, self.a, "بنادول خلص")
        book.convert(self.db, self.ctx, m["id"], self.pan)
        with self.assertRaises(Conflict):
            book.convert(self.db, self.ctx, m["id"], self.pan)
        self.assertEqual(self.db.one("SELECT count(*) c FROM shortage_book_conversions WHERE message_id=?",
                                     (m["id"],))["c"], 1)

    def test_each_conversion_has_its_own_mark(self):
        m = book.post(self.db, self.up, self.a, "اموكسيسيلين وبنادول خلصوا")
        a = book.convert(self.db, self.ctx, m["id"], self.amox)["message"]["conversions"][0]["id"]
        p = book.convert(self.db, self.ctx, m["id"], self.pan)["message"]["conversions"][1]["id"]
        book.mark(self.db, self.ctx, m["id"], a, "requested")
        book.mark(self.db, self.ctx, m["id"], p, "arrived")
        rows = {r["id"]: r["status"] for r in self.db.all(
            "SELECT id, status FROM shortage_book_conversions WHERE message_id=?", (m["id"],))}
        self.assertEqual(rows[a], "requested")
        self.assertEqual(rows[p], "arrived")

    def test_a_message_of_another_pharmacy_cannot_be_converted(self):
        _org, other = self.second_tenant()
        book.set_chat_enabled(self.db, other, True)
        m = book.post(self.db, self.up, self.a, "بنادول خلص")
        with self.assertRaises(NotFound):
            book.convert(self.db, other, m["id"], self.pan)

    def test_a_message_converted_before_this_update_still_reads_as_converted(self):
        """الرسائل القديمة: عمود converted_item_id صار له سطر تحويل في الميجريشن، فيظهر كما هو."""
        m = book.post(self.db, self.up, self.a, "بنادول خلص")
        book.convert(self.db, self.ctx, m["id"], self.pan)
        with self.db.transaction():                     # الحالة كما كانت قبل التحديث: عمود واحد بلا سطر
            self.db.execute("DELETE FROM shortage_book_conversions WHERE message_id=?", (m["id"],))
            self.db.execute("INSERT INTO shortage_book_conversions (id, org_id, message_id, item_id, created_by,"
                            " created_at) SELECT 'legacy-'||id, org_id, id, converted_item_id, converted_by,"
                            " coalesce(nullif(converted_at,''), created_at) FROM shortage_book_messages WHERE id=?",
                            (m["id"],))
        row = book.listing(self.db, self.ctx, 50, chat=True)[0]
        self.assertEqual([(c["item_id"], c["status"]) for c in row["conversions"]], [(self.pan, None)])


class TestTheMarks(Base):
    def setUp(self):
        super().setUp()
        self.open_chat()
        self.m = book.post(self.db, self.up, self.a, "اموكسيسيلين ٥٠٠ محتاجين ٣ علب")
        self.conv = book.convert(self.db, self.ctx, self.m["id"], self.amox, 3)["message"]["conversions"][0]["id"]

    def test_requested_then_arrived(self):
        self.assertEqual(book.mark(self.db, self.ctx, self.m["id"], self.conv, "requested")["status"], "requested")
        self.assertEqual(book.mark(self.db, self.ctx, self.m["id"], self.conv, "arrived")["status"], "arrived")
        row = self.db.one("SELECT status, status_by FROM shortage_book_conversions WHERE id=?", (self.conv,))
        self.assertEqual((row["status"], row["status_by"]), ("arrived", self.ctx.user_id))

    def test_a_mark_steps_one_way_at_a_time_and_can_be_removed(self):
        book.mark(self.db, self.ctx, self.m["id"], self.conv, "requested")
        self.assertIsNone(book.mark(self.db, self.ctx, self.m["id"], self.conv, None)["status"])   # ضغط بالخطأ
        book.mark(self.db, self.ctx, self.m["id"], self.conv, "requested")
        book.mark(self.db, self.ctx, self.m["id"], self.conv, "arrived")
        with self.assertRaises(Conflict):
            book.mark(self.db, self.ctx, self.m["id"], self.conv, None)      # وصل ← بدون في خطوة واحدة ممنوع
        self.assertEqual(book.mark(self.db, self.ctx, self.m["id"], self.conv, "requested")["status"], "requested")
        self.assertIsNone(book.mark(self.db, self.ctx, self.m["id"], self.conv, None)["status"])
        self.assertIsNone(self.db.one("SELECT status FROM shortage_book_conversions WHERE id=?",
                                      (self.conv,))["status"])

    def test_an_unknown_mark_is_refused(self):
        with self.assertRaises(ValidationFailed):
            book.mark(self.db, self.ctx, self.m["id"], self.conv, "sold")

    def test_the_two_later_states_are_kept_for_the_full_cycle_and_refused_here(self):
        for status in ("partly_arrived", "cancelled"):
            with self.assertRaises(ValidationFailed):
                book.mark(self.db, self.ctx, self.m["id"], self.conv, status)
        cols = [r["name"] for r in self.db.all("PRAGMA table_info(shortage_book_conversions)")]
        self.assertIn("status", cols)

    def test_marking_needs_the_convert_permission(self):
        with self.assertRaises(Forbidden):
            book.mark(self.db, self.a, self.m["id"], self.conv, "requested")   # المساعد لا يعلّم طلب شراء

    def test_a_conversion_of_another_message_is_refused(self):
        other = book.post(self.db, self.up, self.a, "رسالة تانية")
        with self.assertRaises(NotFound):
            book.mark(self.db, self.ctx, other["id"], self.conv, "requested")

    def test_the_mark_is_written_in_the_audit_log(self):
        book.mark(self.db, self.ctx, self.m["id"], self.conv, "requested")
        row = self.db.one("SELECT after_json FROM audit_log WHERE action='shortage_book.mark' ORDER BY seq DESC")
        self.assertEqual(json.loads(row["after_json"])["status"], "requested")


class TestThePurchaseInvoiceHint(Base):
    def setUp(self):
        super().setUp()
        self.open_chat()
        self.m = book.post(self.db, self.up, self.a, "اموكسيسيلين خلص")
        self.conv = book.convert(self.db, self.ctx, self.m["id"], self.amox, 3)["message"]["conversions"][0]["id"]

    def hint(self):
        row = book.listing(self.db, self.ctx, 50, chat=True)[0]
        return row["conversions"][0].get("invoice_hint")

    def test_an_approved_invoice_after_requested_shows_its_number_and_quantity(self):
        book.mark(self.db, self.ctx, self.m["id"], self.conv, "requested")
        self.approved_invoice(self.amox, qty=7, invoice_no="INV-902")
        hint = self.hint()
        self.assertEqual((hint["invoice_no"], hint["qty"]), ("INV-902", 7))
        # التلميح ليس علامة: الحالة كما هي
        self.assertEqual(self.db.one("SELECT status FROM shortage_book_conversions WHERE id=?",
                                     (self.conv,))["status"], "requested")

    def test_an_invoice_approved_before_the_mark_shows_nothing(self):
        self.approved_invoice(self.amox, at=_iso(datetime.now(timezone.utc) - timedelta(days=2)))
        book.mark(self.db, self.ctx, self.m["id"], self.conv, "requested")
        self.assertIsNone(self.hint())

    def test_an_unmarked_conversion_shows_no_hint(self):
        self.approved_invoice(self.amox)
        self.assertIsNone(self.hint())            # لا «مطلوب» فلا تلميح: الفاتورة ليست طلبًا

    def test_another_item_on_the_invoice_is_not_the_hint(self):
        book.mark(self.db, self.ctx, self.m["id"], self.conv, "requested")
        self.approved_invoice(self.pan, invoice_no="INV-OTHER")
        self.assertIsNone(self.hint())

    def test_another_pharmacys_invoice_is_not_read(self):
        _org, other = self.second_tenant()
        book.mark(self.db, self.ctx, self.m["id"], self.conv, "requested")
        iid, lid = new_id(), new_id()
        at = _iso(datetime.now(timezone.utc) + timedelta(seconds=30))
        with self.db.transaction():
            self.db.execute("INSERT INTO purchase_invoices (id, org_id, branch_id, invoice_no, invoice_date,"
                            " status, source_type, approved_by, approved_at) VALUES (?,?,?,?,?,?,?,?,?)",
                            (iid, other.org_id, other.branch_id, "FOREIGN", at[:10], "approved", "manual",
                             other.user_id, at))
            self.db.execute("INSERT INTO purchase_invoice_lines (id, invoice_id, org_id, line_no, raw_name,"
                            " item_id, match_status, qty) VALUES (?,?,?,?,?,?,?,?)",
                            (lid, iid, other.org_id, 1, "صنف", self.amox, "confirmed", 9))
        self.assertIsNone(self.hint())


class TestDuplicatesAtConversion(Base):
    def setUp(self):
        super().setUp()
        self.open_chat()
        self.m = book.post(self.db, self.up, self.a, "بنادول محتاجينه")

    def test_an_item_already_on_the_shortage_list_is_reported(self):
        book.convert(self.db, self.ctx, book.post(self.db, self.up, self.a, "بنادول خلص")["id"], self.pan, 2)
        c = book.convert_check(self.db, self.ctx, self.m["id"], self.pan)
        self.assertTrue(c["already_short"])
        self.assertFalse(c["open_order"])
        self.assertEqual(c["qty"], 2)                        # الكمية والملاحظة الموجودتان تُعرضان
        r = book.convert(self.db, self.ctx, self.m["id"], self.pan, 4)
        self.assertTrue(r["warnings"])                       # التحويل يمرّ ويقول ما وجده

    def test_an_item_in_an_open_order_is_reported(self):
        supplier = self.db.one("SELECT id FROM suppliers WHERE org_id=? LIMIT 1", (self.ctx.org_id,))["id"]
        purchase_plan.create_order(self.db, self.ctx, supplier_id=supplier,
                                   lines=[{"item_id": self.pan, "packs": 5}])
        c = book.convert_check(self.db, self.ctx, self.m["id"], self.pan)
        self.assertTrue(c["open_order"])
        self.assertFalse(c["already_short"])

    def test_a_clean_item_says_nothing(self):
        c = book.convert_check(self.db, self.ctx, self.m["id"], self.pan)
        self.assertEqual((c["already_short"], c["open_order"], c["note"], c["qty"]), (False, False, None, None))

    def test_the_check_needs_the_convert_permission(self):
        with self.assertRaises(Forbidden):
            book.convert_check(self.db, self.a, self.m["id"], self.pan)


class TestTheAssistant(Base):
    def setUp(self):
        super().setUp()
        self.open_chat()

    def test_it_reads_the_item_and_the_quantity_and_writes_nothing(self):
        before = self.db.one("SELECT count(*) c FROM stock_movements")["c"]
        m = book.post(self.db, self.up, self.a, "اموكسيسيلين ٥٠٠ محتاجين ٣ علب")
        s = m["suggestions"][0]
        self.assertEqual((s["item_id"], s["qty"], s["reason"]), (self.amox, 3, "prefix"))
        self.assertIsNone(self.db.one("SELECT shortage_at FROM items WHERE id=?", (self.amox,))["shortage_at"])
        self.assertEqual(self.db.one("SELECT count(*) c FROM stock_movements")["c"], before)
        self.assertEqual(sup._notes(self.db, self.ctx.org_id), {})
        row = self.db.one("SELECT outcome FROM shortage_assist_suggestions WHERE message_id=?", (m["id"],))
        self.assertEqual(row["outcome"], "pending")

    def test_a_message_naming_two_items_gets_two_cards(self):
        m = book.post(self.db, self.up, self.a, "اموكسيسيلين وبنادول خلصوا")
        self.assertEqual([s["item_id"] for s in m["suggestions"]], [self.amox, self.pan])

    def test_the_candidates_kept_with_a_card_are_capped(self):
        for i in range(7):                       # أسماء تحتوي الاسم ولا تبدأ به: خلف الفائز الواضح
            cat.create_item(self.db, self.ctx, {"name_en": f"Amoxicillin syrup {i}",
                                                "name_ar": f"شراب اموكسيسيلين {i}",
                                                "pack_size": 1, "public_price": 1000})
        m = book.post(self.db, self.up, self.a, "اموكسيسيلين خلص")
        self.assertEqual(m["suggestions"][0]["item_id"], self.amox)
        row = self.db.one("SELECT candidates_json FROM shortage_assist_suggestions WHERE message_id=?", (m["id"],))
        self.assertEqual(len(json.loads(row["candidates_json"])), assist.MAX_CANDIDATES)

    def test_no_more_than_five_cards_for_one_message(self):
        names = ["اوجمنتين", "فولتارين", "كونجستال", "زنتاك"]
        for i, n in enumerate(names):
            cat.create_item(self.db, self.ctx, {"name_en": f"Item {i}", "name_ar": n, "pack_size": 1,
                                                "public_price": 1000})
        m = book.post(self.db, self.up, self.a, " و ".join(["اموكسيسيلين", "بنادول"] + names))
        self.assertEqual(len(m["suggestions"]), assist.MAX_SUGGESTIONS)     # ستة أصناف، خمسة كروت

    def test_a_number_inside_the_item_name_is_not_a_quantity(self):
        m = book.post(self.db, self.up, self.a, "بنادول ٥٠٠ خلص من الرف")
        self.assertEqual(m["suggestions"][0]["item_id"], self.pan)
        self.assertIsNone(m["suggestions"][0]["qty"])         # ٥٠٠ تركيز، مش كمية

    def test_two_close_candidates_produce_no_card(self):
        cat.create_item(self.db, self.ctx, {"name_en": "Augmentin 1g 14 tab", "name_ar": "اوجمنتين ١ جم",
                                            "pack_size": 2, "public_price": 12000})
        cat.create_item(self.db, self.ctx, {"name_en": "Augmentin 625mg 14 tab", "name_ar": "اوجمنتين ٦٢٥",
                                            "pack_size": 2, "public_price": 9000})
        m = book.post(self.db, self.up, self.a, "اوجمنتين خلص")
        self.assertEqual(m["suggestions"], [])                # تركيزان: المساعد لا يخمّن
        self.assertEqual(self.db.one("SELECT count(*) c FROM shortage_assist_suggestions")["c"], 0)

    def test_a_name_outside_the_catalog_produces_no_card(self):
        m = book.post(self.db, self.up, self.a, "حاجة اسمها كذا مش موجودة")
        self.assertEqual(m["suggestions"], [])

    def test_a_message_with_no_words_produces_no_card(self):
        m = book.post(self.db, self.up, self.a, "", [(PNG, "رف.png")])
        self.assertEqual(m["suggestions"], [])

    def test_the_parser_reads_arabic_and_english_numbers(self):
        self.assertEqual(assist.quantity("محتاجين ٣ علب"), 3)
        self.assertEqual(assist.quantity("اطلب 12 علبة"), 12)
        # والكيس يُحوَّل إلى علب بعدد الوحدات في العلبة (كودكس، الجولة الرابعة): ١٢ كيسًا وعلبتها ١٢ = علبة واحدة
        self.assertEqual(assist.quantity("اطلب 12 كيس", 12, "كيس"), 1)
        self.assertEqual(assist.quantity("علبتين اوجمنتين"), 2)
        self.assertIsNone(assist.quantity("اموكسيسيلين ٥٠٠"))
        self.assertIsNone(assist.quantity("شريط بنادول ٥"))
        self.assertEqual(assist.query_text("اموكسيسيلين ٥٠٠ محتاجين ٣ علب"), "اموكسيسيلين")

    def test_a_person_who_cannot_read_items_gets_no_suggestion(self):
        people.set_exception(self.db, self.ctx, self.aid, "items.read", "deny")
        closed = self.login("asst", PW)
        m = book.post(self.db, self.up, closed, "اموكسيسيلين ٥٠٠ محتاجين ٣ علب")
        self.assertEqual(m["suggestions"], [])

    def test_an_unaccepted_card_is_pruned_after_ninety_days_and_an_accepted_one_stays(self):
        old = book.post(self.db, self.up, self.a, "اموكسيسيلين خلص")["suggestions"][0]["id"]
        kept = book.post(self.db, self.up, self.a, "بنادول خلص")["suggestions"][0]["id"]
        book.suggestion_decide(self.db, self.ctx, book.listing(self.db, self.ctx, 50, chat=True)[1]["id"],
                               kept, "accepted")
        with self.db.transaction():                   # صفّان قديمان: أحدهما لم يُقبل
            self.db.execute("UPDATE shortage_assist_suggestions SET created_at='2026-01-01T00:00:00.000Z'")
        book.post(self.db, self.up, self.a, "رسالة جديدة تكتب سطرًا")
        rows = {r["id"] for r in self.db.all("SELECT id FROM shortage_assist_suggestions")}
        self.assertNotIn(old, rows)
        self.assertIn(kept, rows)


class TestAcceptAndReject(Base):
    def setUp(self):
        super().setUp()
        self.open_chat()
        self.m = book.post(self.db, self.up, self.a, "اموكسيسيلين ٥٠٠ محتاجين ٣ علب")
        self.sid = self.m["suggestions"][0]["id"]

    def test_accept_converts_through_the_same_convert_path(self):
        r = book.suggestion_decide(self.db, self.ctx, self.m["id"], self.sid, "accepted")
        self.assertEqual(r["message"]["conversions"][0]["item_id"], self.amox)
        row = [x for x in sup.shortages(self.db, self.ctx) if x["id"] == self.amox][0]
        self.assertEqual((row["note"], row["asked_qty"]), ("اموكسيسيلين ٥٠٠ محتاجين ٣ علب", 3))
        self.assertIsNotNone(self.db.one("SELECT shortage_at FROM items WHERE id=?", (self.amox,))["shortage_at"])
        self.assertEqual(self.db.one("SELECT outcome FROM shortage_assist_suggestions WHERE id=?",
                                     (self.sid,))["outcome"], "accepted")

    def test_accepting_twice_is_refused(self):
        book.suggestion_decide(self.db, self.ctx, self.m["id"], self.sid, "accepted")
        with self.assertRaises(NotFound):
            book.suggestion_decide(self.db, self.ctx, self.m["id"], self.sid, "accepted")
        self.assertEqual(self.db.one("SELECT count(*) c FROM shortage_book_conversions WHERE message_id=?",
                                     (self.m["id"],))["c"], 1)

    def test_reject_writes_a_row_only(self):
        book.suggestion_decide(self.db, self.ctx, self.m["id"], self.sid, "rejected")
        self.assertIsNone(self.db.one("SELECT shortage_at FROM items WHERE id=?", (self.amox,))["shortage_at"])
        self.assertEqual(book.listing(self.db, self.ctx, 50, chat=True)[0]["suggestions"], [])

    def test_a_person_without_the_convert_permission_cannot_accept_but_can_reject(self):
        with self.assertRaises(Forbidden):
            book.suggestion_decide(self.db, self.a, self.m["id"], self.sid, "accepted")
        self.assertEqual(book.suggestion_decide(self.db, self.a, self.m["id"], self.sid, "rejected")["outcome"],
                         "rejected")

    def test_a_bad_decision_is_refused(self):
        with self.assertRaises(ValidationFailed):
            book.suggestion_decide(self.db, self.ctx, self.m["id"], self.sid, "maybe")


class TestSafety(Base):
    def setUp(self):
        super().setUp()
        self.open_chat()

    def test_the_message_text_is_stored_exactly_as_written_and_the_screen_escapes_it(self):
        raw = '<img src=x onerror="alert(1)"> & <b>بنادول</b>'
        m = book.post(self.db, self.up, self.a, raw)
        self.assertEqual(m["body"], raw)                     # النص كما كُتب: التهريب في الشاشة لا في التخزين
        self.assertEqual(book.listing(self.db, self.ctx, 50, chat=True)[0]["body"], raw)

    def test_a_picture_is_served_by_its_id_behind_the_permission(self):
        m = book.post(self.db, self.up, self.a, "صورة الرف", [(PNG, "رف.png")])
        image_id = m["images"][0]["id"]
        data, mime = book.image(self.db, self.up, self.ctx, image_id)
        self.assertEqual((data, mime), (PNG, "image/png"))
        people.set_exception(self.db, self.ctx, self.aid, "shortages.book", "deny")
        with self.assertRaises(Forbidden):
            book.image(self.db, self.up, self.login("asst", PW), image_id)
        _org, other = self.second_tenant()
        with self.assertRaises(NotFound):
            book.image(self.db, self.up, other, image_id)

    def test_no_route_serves_a_picture_by_a_path(self):
        """الصورة تُقرأ بالمعرّف: أي اسم ملف مكان المعرّف لا يفتح شيئًا."""
        book.post(self.db, self.up, self.a, "صورة", [(PNG, "رف.png")])
        for bad in ("../pharmacy.db", "رف.png", "/etc/passwd"):
            with self.assertRaises(NotFound):
                book.image(self.db, self.up, self.ctx, bad)


class TestBackupCoversTheNewTables(Base):
    def test_the_conversation_and_its_pictures_come_back_from_a_backup(self):
        self.open_chat()
        m = book.post(self.db, self.up, self.a, "اموكسيسيلين وبنادول خلصوا", [(PNG, "رف.png")])
        book.convert(self.db, self.ctx, m["id"], self.amox, 3)
        conv = book.listing(self.db, self.ctx, 50, chat=True)[0]["conversions"][0]["id"]
        book.mark(self.db, self.ctx, m["id"], conv, "requested")
        cards = book.listing(self.db, self.ctx, 50, chat=True)[0]["suggestions"]
        self.assertEqual(len(cards), 2)
        book.suggestion_decide(self.db, self.ctx, m["id"], cards[0]["id"], "rejected")
        image_id = m["images"][0]["id"]
        arch = backup.create(self.db, self.up, self.tmp / "bk")
        self.assertEqual(backup.verify_archive(arch)["problems"], [])
        new_db, new_up = self.tmp / "other" / "pharmacy.db", self.tmp / "other" / "uploads"
        backup.restore(arch, new_db, new_up, self.tmp / "pre")
        db2 = Database(new_db)
        try:
            ctx2 = self.login("owner", "Owner-Pass-2026", org_id=self.ctx.org_id) if False else self.ctx
            row = db2.one("SELECT status FROM shortage_book_conversions WHERE message_id=?", (m["id"],))
            self.assertEqual(row["status"], "requested")
            self.assertEqual(db2.one("SELECT count(*) c FROM shortage_assist_suggestions WHERE message_id=?"
                                     " AND outcome='rejected'", (m["id"],))["c"], 1)
            self.assertEqual(db2.one("SELECT count(*) c FROM shortage_book_messages WHERE id=?",
                                     (m["id"],))["c"], 1)
            self.assertEqual(db2.one("SELECT reply_to_id FROM shortage_book_messages WHERE id=?",
                                     (m["id"],))["reply_to_id"], None)
            self.assertEqual(backup.integrity_problems(db2), [])
        finally:
            db2.close()
        data, mime = book.image(Database(new_db), new_up, self.ctx, image_id)   # الصورة نفسها بالبايت
        self.assertEqual((data, mime), (PNG, "image/png"))


class TestTheSendKeyAndTwoPeopleAtOnce(Base):
    def setUp(self):
        super().setUp()
        self.open_chat()

    def test_the_same_send_key_writes_one_message(self):
        self.http_login()
        h = {**H, "Idempotency-Key": "sbk-send-1"}
        first = self.c.post("/api/shortage-book", json={"text": "بنادول خلص"}, headers=h)
        self.assertEqual(first.status_code, 200, first.text)
        second = self.c.post("/api/shortage-book", json={"text": "بنادول خلص"}, headers=h)
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(second.json()["id"], first.json()["id"])
        self.assertEqual(second.headers.get("Idempotent-Replay"), "true")
        self.assertEqual(self.db.one("SELECT count(*) c FROM shortage_book_messages")["c"], 1)

    def test_two_people_convert_two_items_of_the_same_message_at_once(self):
        m = book.post(self.db, self.up, self.a, "اموكسيسيلين وبنادول خلصوا")
        errors = []

        def convert_as(ctx, item):
            try:
                book.convert(self.db, ctx, m["id"], item, 1)
            except Exception as e:                 # noqa: BLE001 — يُسجَّل ليُقرأ في التأكيد
                errors.append(e)

        threads = [threading.Thread(target=convert_as, args=(self.ctx, self.amox)),
                   threading.Thread(target=convert_as, args=(self.mgr, self.pan))]
        for t in threads:
            t.start()
        for t in threads:
            t.join(20)
        self.assertEqual(errors, [])
        self.assertEqual(self.db.one("SELECT count(*) c FROM shortage_book_conversions WHERE message_id=?",
                                     (m["id"],))["c"], 2)

    def test_two_people_converting_the_same_item_at_once_get_one_row(self):
        m = book.post(self.db, self.up, self.a, "بنادول خلص")
        errors = []

        def convert_as(ctx):
            try:
                book.convert(self.db, ctx, m["id"], self.pan, 1)
            except Conflict as e:
                errors.append(e)

        threads = [threading.Thread(target=convert_as, args=(self.ctx,)),
                   threading.Thread(target=convert_as, args=(self.mgr,))]
        for t in threads:
            t.start()
        for t in threads:
            t.join(20)
        self.assertEqual(len(errors), 1)                       # واحد ينجح وواحد يُرفض، ولا سطرين
        self.assertEqual(self.db.one("SELECT count(*) c FROM shortage_book_conversions WHERE message_id=?",
                                     (m["id"],))["c"], 1)


class TestTheRoutes(Base):
    def setUp(self):
        super().setUp()
        self.http_login()

    def test_the_settings_route_answers_the_screen(self):
        r = self.c.get("/api/shortage-book/settings", headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json(), {"enabled": False, "owner": True, "can_convert": True, "unread": 0})

    def test_the_switch_is_the_owners_and_answers_in_arabic_when_it_refuses(self):
        r = self.c.post("/api/shortage-book/switch", json={"on": True}, headers={**H, "Idempotency-Key": "s1"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["enabled"])
        r = self.c.post("/api/shortage-book/switch", json={"on": "نعم"}, headers={**H, "Idempotency-Key": "s2"})
        self.assertEqual(r.status_code, 422, r.text)
        self.assertIn("اختر", r.json()["error"]["message"])

    def test_the_mark_route_needs_the_conversion_permission(self):
        self.c.post("/api/shortage-book/switch", json={"on": True}, headers={**H, "Idempotency-Key": "s3"})
        self.c.post("/api/auth/logout", headers=H)
        r = self.c.post("/api/auth/login", json={"username": "asst", "password": PW}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        m = book.post(self.db, self.up, self.a, "بنادول خلص")
        conv = book.convert(self.db, self.ctx, m["id"], self.pan)["message"]["conversions"][0]["id"]
        r = self.c.post(f"/api/shortage-book/{m['id']}/conversions/{conv}/mark", json={"status": "requested"},
                        headers={**H, "Idempotency-Key": "m1"})
        self.assertEqual(r.status_code, 403, r.text)
        self.assertEqual(r.json()["error"]["message"],
                         "ليس لديك صلاحية: تحويل رسالة في كشكول النواقص إلى صنف ناقص")

    def test_a_mark_on_a_conversion_that_is_not_there_is_a_404(self):
        self.c.post("/api/shortage-book/switch", json={"on": True}, headers={**H, "Idempotency-Key": "s4"})
        m = book.post(self.db, self.up, self.a, "بنادول خلص")
        r = self.c.post(f"/api/shortage-book/{m['id']}/conversions/nope/mark", json={"status": "requested"},
                        headers={**H, "Idempotency-Key": "m2"})
        self.assertEqual(r.status_code, 404, r.text)
        self.assertIn("غير محوَّل", r.json()["error"]["message"])

    def test_the_picture_route_is_behind_the_permission(self):
        m = book.post(self.db, self.up, self.a, "صورة", [(PNG, "رف.png")])
        image_id = m["images"][0]["id"]
        self.assertEqual(self.c.get(f"/api/shortage-book/images/{image_id}", headers=H).status_code, 200)
        self.c.post("/api/auth/logout", headers=H)
        self.assertEqual(self.c.get(f"/api/shortage-book/images/{image_id}", headers=H).status_code, 401)
