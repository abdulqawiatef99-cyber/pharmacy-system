"""كشكول النواقص: a message from every account with its author and its time, pictures, and the button that
turns a message into an item on the shortage list that already exists (the «أضف إلى النواقص» flag and note).
"""
import json
import unittest
from dataclasses import replace
from pathlib import Path

from app import config
from app.catalog import service as cat
from app.core import backup
from app.core import people
from app.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from app.procurement import shortage_book as book
from app.db import Database, new_id
from app.purchasing.service import Purchasing
from app.procurement import suppliers as sup
from tests.fixtures.pictures import picture
from tests.helpers import DBTestCase
from tests.test_api import APICase, H

PNG = picture()
JPG = b"\xff\xd8\xff\xe0" + b"1" * 60
PW = "Staff-Pass-2026"


class Base(DBTestCase):
    def setUp(self):
        super().setUp()
        self.up = self.tmp / "up"
        self.pan = cat.create_item(self.db, self.ctx, {"name_en": "Panadol 500mg 24 tab", "name_ar": "بنادول ٥٠٠",
                                                       "pack_size": 2, "public_price": 4000})
        people.add_user(self.db, self.ctx, username="asst", full_name="منى", password=PW, role_code="assistant")
        self.a = self.login("asst", PW)
        self.aid = self.a.user_id


class TestPosting(Base):
    def test_a_message_keeps_its_author_and_its_time(self):
        m = book.post(self.db, self.up, self.a, "أموكسيسيلين ٥٠٠ خلص من الرف")
        self.assertEqual(m["body"], "أموكسيسيلين ٥٠٠ خلص من الرف")
        self.assertEqual(m["by_name"], "منى")
        self.assertTrue(m["created_at"])
        self.assertEqual(m["images"], [])
        rows = book.listing(self.db, self.ctx)
        self.assertEqual([r["id"] for r in rows], [m["id"]])           # the owner reads the staff's message

    def test_pictures_are_saved_and_read_back(self):
        m = book.post(self.db, self.up, self.a, "", [(PNG, "رف.png"), (JPG, "علبة.jpg")])
        self.assertEqual([i["mime_type"] for i in m["images"]], ["image/png", "image/jpeg"])
        data, mime = book.image(self.db, self.up, self.ctx, m["images"][0]["id"])
        self.assertEqual((data, mime), (PNG, "image/png"))

    def test_a_message_with_neither_words_nor_picture_is_refused(self):
        with self.assertRaises(ValidationFailed):
            book.post(self.db, self.up, self.a, "   ", [])

    def test_a_file_that_is_not_a_picture_is_refused(self):
        with self.assertRaises(ValidationFailed):
            book.post(self.db, self.up, self.a, "", [(b"MZ not an image", "x.exe")])
        self.assertEqual(book.listing(self.db, self.ctx), [])           # nothing was written

    def test_too_many_pictures_and_too_long_a_message(self):
        with self.assertRaises(ValidationFailed):
            book.post(self.db, self.up, self.a, "", [(PNG, "a.png")] * (book.MAX_IMAGES + 1))
        with self.assertRaises(ValidationFailed):
            book.post(self.db, self.up, self.a, "ا" * (book.MAX_TEXT + 1))
        with self.assertRaises(ValidationFailed):
            book.post(self.db, self.up, self.a, "", [(b"\x89PNG" + b"0" * book.MAX_IMAGE_BYTES, "big.png")])

    def test_the_permission_opens_and_closes_for_one_person(self):
        people.set_exception(self.db, self.ctx, self.aid, "shortages.book", "deny")
        closed = self.login("asst", PW)
        with self.assertRaises(Forbidden):
            book.post(self.db, self.up, closed, "مكتوب", [])
        with self.assertRaises(Forbidden):
            book.listing(self.db, closed)
        people.set_exception(self.db, self.ctx, self.aid, "shortages.book", "grant")
        opened = self.login("asst", PW)
        self.assertEqual(book.post(self.db, self.up, opened, "مكتوب", [])["body"], "مكتوب")

    def test_another_pharmacy_sees_nothing(self):
        m = book.post(self.db, self.up, self.a, "رسالة صيدلية الاختبار")
        _org, other = self.second_tenant()
        self.assertEqual(book.listing(self.db, other), [])
        with self.assertRaises(NotFound):
            book.image(self.db, self.up, other, m["images"][0]["id"] if m["images"] else "no-such-image")
        with self.assertRaises(NotFound):
            book.convert(self.db, other, m["id"], self.pan)


class TestConvert(Base):
    def test_a_message_becomes_an_item_on_the_shortage_list(self):
        m = book.post(self.db, self.up, self.a, "أموكسيسيلين ٥٠٠ خلص من الرف", [])
        r = book.convert(self.db, self.ctx, m["id"], self.pan, 3)
        self.assertEqual(r["item_id"], self.pan)
        self.assertEqual(r["message"]["converted_item_id"], self.pan)
        self.assertEqual(r["message"]["converted_by_name"], "Owner")
        it = self.db.one("SELECT shortage_at, shortage_by FROM items WHERE id=?", (self.pan,))
        self.assertTrue(it["shortage_at"])
        self.assertEqual(it["shortage_by"], self.ctx.user_id)
        row = [x for x in sup.shortages(self.db, self.ctx) if x["id"] == self.pan]
        self.assertEqual(len(row), 1)
        self.assertEqual(row[0]["note"], "أموكسيسيلين ٥٠٠ خلص من الرف")
        self.assertEqual(row[0]["asked_qty"], 3)

    def short_already(self):
        """The item is on the shortage list already: marked by the assistant's manager on an earlier day, with a
        note and a quantity."""
        with self.db.transaction():
            self.db.execute("UPDATE items SET shortage_at='2026-12-01', shortage_by=? WHERE id=?", (self.aid, self.pan))
        sup.save_shortage_note(self.db, self.ctx, self.pan, "اطلب من فارما", 10)

    def row(self):
        return [x for x in sup.shortages(self.db, self.ctx) if x["id"] == self.pan][0]

    def test_long_existing_note_leaves_room_for_the_complete_new_message(self):
        self.short_already()
        old, new = "س" * 195, "راجع طلب الصنف مع المورد"
        sup.save_shortage_note(self.db, self.ctx, self.pan, old, 10)
        m = book.post(self.db, self.up, self.a, new)
        book.convert(self.db, self.ctx, m["id"], self.pan)
        note = self.row()["note"]
        self.assertEqual(note, old[:sup.NOTE_MAX - len(" · ") - len(new)] + " · " + new)
        self.assertEqual(len(note), sup.NOTE_MAX)
        self.assertEqual(self.row()["asked_qty"], 10)
        latest = self.db.one("SELECT before_json FROM audit_log WHERE action=? AND entity_id=?"
                             " ORDER BY seq DESC LIMIT 1", ("item.shortage_note", self.pan))
        self.assertEqual(json.loads(latest["before_json"])["note"], old)

    def test_old_phrase_does_not_suppress_a_distinct_shorter_message(self):
        self.short_already()
        sup.save_shortage_note(self.db, self.ctx, self.pan, "الرف فاضي تماما", 10)
        for text in ("الرف", "الرف"):
            m = book.post(self.db, self.up, self.a, text)
            book.convert(self.db, self.ctx, m["id"], self.pan)
            self.assertEqual(self.row()["note"], "الرف فاضي تماما · الرف")

    def test_a_literal_separator_is_not_a_part_boundary_and_manual_edit_resets_parts(self):
        self.short_already()
        manual = "من كلام الموظف · الرف"
        sup.set_shortage_note(self.db, self.ctx, self.pan, manual, 10)

        def convert_text(text):
            m = book.post(self.db, self.up, self.a, text)
            saved = book.convert(self.db, self.ctx, m["id"], self.pan)["note"]
            self.assertEqual(set(saved), {"note", "qty", "at", "by"})
            return saved["note"]

        self.assertEqual(convert_text(manual), manual)
        joined = manual + " · الرف"
        self.assertEqual(convert_text("الرف"), joined)
        self.assertEqual(convert_text("الرف"), joined)
        # Even a manual save with identical visible text is a new, single manual entry.
        sup.set_shortage_note(self.db, self.ctx, self.pan, joined, 10)
        self.assertEqual(convert_text("الرف"), joined + " · الرف")
        latest = self.db.one("SELECT before_json, after_json FROM audit_log WHERE action=? AND entity_id=?"
                             " ORDER BY seq DESC LIMIT 1", ("item.shortage_note", self.pan))
        self.assertEqual(json.loads(latest["before_json"])["note"], joined)
        self.assertEqual(set(json.loads(latest["after_json"])), {"note", "qty", "at", "by"})

    def test_long_messages_with_equal_preview_keep_their_exact_identity(self):
        shared = "س" * sup.NOTE_MAX
        for suffix in (" أ", " ب", " ب"):
            text = shared + suffix
            m = book.post(self.db, self.up, self.a, text)
            book.convert(self.db, self.ctx, m["id"], self.pan)
            self.assertEqual(self.row()["note"], shared)
            parts = sup._notes(self.db, self.ctx.org_id)[self.pan]["_book_parts"]
            self.assertEqual(parts, [[shared, text]])
            self.assertEqual(book.listing(self.db, self.ctx)[-1]["body"], text)

    def test_a_message_that_fills_the_ceiling_has_no_dangling_separator(self):
        self.short_already()
        text = "س" * (sup.NOTE_MAX + 10)
        m = book.post(self.db, self.up, self.a, text)
        book.convert(self.db, self.ctx, m["id"], self.pan)
        self.assertEqual(self.row()["note"], text[:sup.NOTE_MAX])
        self.assertEqual(book.listing(self.db, self.ctx)[0]["body"], text)
        self.assertEqual(self.row()["asked_qty"], 10)

    def test_a_picture_only_message_keeps_the_note_and_the_quantity_already_there(self):
        """Review of release 35, P1: the convert wrote over the item's note and quantity; a picture-only message
        deleted both, and the order plan lost the 10."""
        self.short_already()
        m = book.post(self.db, self.up, self.a, "", [(PNG, "shelf.png")])
        book.convert(self.db, self.ctx, m["id"], self.pan)
        self.assertEqual((self.row()["note"], self.row()["asked_qty"]), ("اطلب من فارما", 10))
        it = self.db.one("SELECT shortage_at, shortage_by FROM items WHERE id=?", (self.pan,))
        self.assertEqual((it["shortage_at"], it["shortage_by"]), ("2026-12-01", self.aid))   # first marked: unchanged

    def test_a_message_with_text_is_added_after_the_note_and_an_empty_quantity_keeps_the_old_one(self):
        self.short_already()
        m = book.post(self.db, self.up, self.a, "الرف فاضي", [])
        book.convert(self.db, self.ctx, m["id"], self.pan, "  ")
        self.assertEqual((self.row()["note"], self.row()["asked_qty"]), ("اطلب من فارما · الرف فاضي", 10))

    def test_a_typed_quantity_replaces_the_old_one_and_the_same_text_is_not_written_twice(self):
        self.short_already()
        m = book.post(self.db, self.up, self.a, "اطلب من فارما", [])
        book.convert(self.db, self.ctx, m["id"], self.pan, 4)
        self.assertEqual((self.row()["note"], self.row()["asked_qty"]), ("اطلب من فارما", 4))

    def test_one_message_becomes_one_item_once(self):
        m = book.post(self.db, self.up, self.a, "ناقص", [])
        book.convert(self.db, self.ctx, m["id"], self.pan)
        with self.assertRaises(Conflict):
            book.convert(self.db, self.ctx, m["id"], self.pan)

    def test_an_item_that_does_not_exist_is_refused(self):
        m = book.post(self.db, self.up, self.a, "ناقص", [])
        with self.assertRaises(NotFound):
            book.convert(self.db, self.ctx, m["id"], "no-such-item")
        self.assertIsNone(self.db.one("SELECT converted_item_id FROM shortage_book_messages WHERE id=?",
                                      (m["id"],))["converted_item_id"])

    def test_a_hidden_item_is_not_converted_by_someone_who_may_not_see_it(self):
        hidden = cat.create_item(self.db, self.ctx, {"name_en": "Hidden item", "public_price": 1000, "hidden": True})
        people.set_exception(self.db, self.ctx, self.aid, "shortages.convert", "grant")
        staff = self.login("asst", PW)
        m = book.post(self.db, self.up, staff, "ناقص", [])
        with self.assertRaises(NotFound):
            book.convert(self.db, staff, m["id"], hidden)
        self.assertEqual(book.convert(self.db, self.ctx, m["id"], hidden)["item_id"], hidden)

    def test_staff_cannot_convert_unless_the_permission_is_open(self):
        m = book.post(self.db, self.up, self.a, "ناقص", [])
        with self.assertRaises(Forbidden):
            book.convert(self.db, self.a, m["id"], self.pan)

    def test_a_staff_member_with_convert_and_without_items_write_can_convert(self):
        """The conversion is its own permission (owner, 14/12): the assistant role has no items.write, and a
        person the owner gives convert to still marks the item short and writes the note."""
        self.assertNotIn("items.write", self.a.permissions)
        people.set_exception(self.db, self.ctx, self.aid, "shortages.convert", "grant")
        staff = self.login("asst", PW)
        m = book.post(self.db, self.up, staff, "شاشة معطرة ناقصة", [])
        r = book.convert(self.db, staff, m["id"], self.pan, 2)
        self.assertEqual(r["item_id"], self.pan)
        row = [x for x in sup.shortages(self.db, self.ctx) if x["id"] == self.pan][0]
        self.assertEqual((row["note"], row["asked_qty"]), ("شاشة معطرة ناقصة", 2))

    def test_an_inactive_item_or_a_service_is_refused(self):
        """The shortage list and the order plan read status='active' and is_service=0: a flag on anything else
        would never show on a screen, so the conversion refuses it instead of writing it silently."""
        archived = cat.create_item(self.db, self.ctx, {"name_en": "Stopped item", "public_price": 1000,
                                                       "status": "inactive"})
        service = cat.create_item(self.db, self.ctx, {"name_en": "Delivery service", "public_price": 1000,
                                                      "is_service": True})
        m = book.post(self.db, self.up, self.a, "ناقص", [])
        for item_id in (archived, service):
            with self.assertRaises(NotFound):
                book.convert(self.db, self.ctx, m["id"], item_id)
        self.assertIsNone(self.db.one("SELECT converted_item_id FROM shortage_book_messages WHERE id=?",
                                      (m["id"],))["converted_item_id"])
        self.assertIsNone(self.db.one("SELECT shortage_at FROM items WHERE id=?", (archived,))["shortage_at"])

    def test_a_bad_quantity_writes_nothing(self):
        m = book.post(self.db, self.up, self.a, "ناقص", [])
        with self.assertRaises(ValidationFailed):
            book.convert(self.db, self.ctx, m["id"], self.pan, "كذا")
        self.assertIsNone(self.db.one("SELECT shortage_at FROM items WHERE id=?", (self.pan,))["shortage_at"])
        self.assertIsNone(self.db.one("SELECT converted_item_id FROM shortage_book_messages WHERE id=?",
                                      (m["id"],))["converted_item_id"])

    def test_a_long_message_is_cut_to_the_note_ceiling(self):
        body = "ا" * book.MAX_TEXT
        m = book.post(self.db, self.up, self.a, body, [])
        book.convert(self.db, self.ctx, m["id"], self.pan)
        row = [x for x in sup.shortages(self.db, self.ctx) if x["id"] == self.pan][0]
        self.assertEqual(row["note"], body[:sup.NOTE_MAX])
        self.assertEqual(len(row["note"]), sup.NOTE_MAX)


class TestAPI(APICase):
    def setUp(self):
        super().setUp()
        people.add_user(self.db, self.ctx, username="asst", full_name="منى", password=PW, role_code="assistant")
        self.aid = self.db.one("SELECT id FROM users WHERE username='asst'")["id"]

    def test_write_with_a_picture_read_it_back_and_convert(self):
        self.http_login()
        r = self.c.post("/api/shortage-book", data={"text": "بنادول ناقص"},
                        files=[("image", ("shelf.png", PNG, "image/png"))], headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        msg = r.json()
        self.assertEqual((msg["by_name"], msg["body"]), ("Owner", "بنادول ناقص"))
        self.assertEqual(len(msg["images"]), 1)
        lst = self.c.get("/api/shortage-book", headers=H)
        self.assertEqual([m["id"] for m in lst.json()["items"]], [msg["id"]])
        img = self.c.get(f"/api/shortage-book/images/{msg['images'][0]['id']}")
        self.assertEqual((img.status_code, img.headers["content-type"]), (200, "image/png"))
        conv = self.c.post(f"/api/shortage-book/{msg['id']}/convert", json={"item_id": self.pan, "qty": 2}, headers=H)
        self.assertEqual(conv.status_code, 200, conv.text)
        self.assertEqual(conv.json()["item_id"], self.pan)
        short = self.c.get("/api/shortages", headers=H).json()["items"]
        self.assertEqual([x["note"] for x in short if x["id"] == self.pan], ["بنادول ناقص"])

    def test_a_picture_that_is_not_a_picture_is_refused(self):
        self.http_login()
        r = self.c.post("/api/shortage-book", data={"text": "ملف"},
                        files=[("image", ("x.pdf", b"%PDF-1.4 not a picture", "application/pdf"))], headers=H)
        self.assertEqual(r.status_code, 422, r.text)

    def test_a_staff_account_with_the_permission_closed_is_refused(self):
        people.set_exception(self.db, self.ctx, self.aid, "shortages.book", "deny")
        self.http_login("asst", PW)
        self.assertEqual(self.c.get("/api/shortage-book", headers=H).status_code, 403)
        r = self.c.post("/api/shortage-book", data={"text": "مكتوب"}, headers=H)
        self.assertEqual(r.status_code, 403, r.text)

    def test_five_pictures_get_the_book_message(self):
        self.http_login()
        files = [("image", (f"p{i}.png", PNG, "image/png")) for i in range(book.MAX_IMAGES + 1)]
        r = self.c.post("/api/shortage-book", data={"text": "صور"}, files=files, headers=H)
        self.assertEqual(r.status_code, 422, r.text)
        self.assertIn("أقصى عدد صور", r.json()["error"]["message"])

    def test_a_picture_over_the_ceiling_is_refused_on_the_api(self):
        self.http_login()
        big = PNG + b"0" * book.MAX_IMAGE_BYTES
        r = self.c.post("/api/shortage-book", data={"text": "صورة"},
                        files=[("image", ("big.png", big, "image/png"))], headers=H)
        self.assertEqual(r.status_code, 422, r.text)
        self.assertIn("8 ميجابايت", r.json()["error"]["message"])

    def test_a_staff_account_writes_and_the_owner_converts(self):
        self.http_login("asst", PW)
        r = self.c.post("/api/shortage-book", data={"text": "شاشة معطرة ناقصة"}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        mid = r.json()["id"]
        self.assertEqual(self.c.post(f"/api/shortage-book/{mid}/convert", json={"item_id": self.pan},
                                     headers=H).status_code, 403)          # converting is not theirs by default
        self.http_login()
        self.assertEqual(self.c.post(f"/api/shortage-book/{mid}/convert", json={"item_id": self.pan},
                                     headers=H).status_code, 200)


class TestBackupAndRestore(Base):
    """A picture in the shortage book lives in uploads/<org>/shortage-book/: the backup's own verification must
    know that folder, or every update refuses the backup it just made (Codex on the merged patch, 14/12)."""

    def test_a_message_with_a_picture_survives_a_real_backup_and_restore(self):
        m = book.post(self.db, self.up, self.a, "أموكسيسيلين ٥٠٠ خلص", [(PNG, "رف.png")])
        archive = backup.create(self.db, self.up, self.tmp / "backups")
        info = backup.verify_archive(archive)
        self.assertEqual(info["problems"], [])

        restored = self.tmp / "restored"
        restored.mkdir()
        new_db, new_up = restored / "pharmacy.db", restored / "uploads"
        backup.restore(archive, new_db, new_up, self.tmp / "pre-restore")
        db2 = Database(new_db)
        try:
            row = db2.one("SELECT id, body FROM shortage_book_messages WHERE id=?", (m["id"],))
            self.assertEqual(row["body"], "أموكسيسيلين ٥٠٠ خلص")
            path = db2.one("SELECT f.storage_path FROM shortage_book_images si"
                           " JOIN source_files f ON f.id=si.file_id WHERE si.message_id=?", (m["id"],))["storage_path"]
            picture = Path(path)
            self.assertTrue(picture.exists(), "the picture did not come back with the restore")
            self.assertEqual(picture.read_bytes(), PNG)
            self.assertIn("shortage-book", picture.as_posix())
        finally:
            db2.close()


class TestTheSamePictureInTheBookAndAnInvoice(DBTestCase):
    """One source_files record serves every screen that uploaded the same bytes. A picture sent to the shortage
    book first is still the purchase invoice's original when the same picture is uploaded there: get_file must
    find it in the book's folder (Codex on #800)."""

    def setUp(self):
        super().setUp()
        self.up = self.tmp / "up"
        self.s = replace(config.load(), upload_dir=self.up, data_dir=self.tmp, backup_dir=self.tmp / "backups")
        self.purch = Purchasing(self.db, self.s)

    def test_the_picture_opens_as_an_invoice_and_in_the_book(self):
        m = book.post(self.db, self.up, self.ctx, "", [(PNG, "رف.png")])
        file_id, sha = self.purch._store_file(self.ctx, PNG, "invoice.png", "image/png")
        row = self.db.one("SELECT id, storage_path FROM source_files WHERE id=?", (file_id,))
        self.assertIn("shortage-book", row["storage_path"].replace("\\", "/"))   # the book's record was reused
        self.assertEqual(row["id"], self.db.one("SELECT f.id FROM shortage_book_images si JOIN source_files f"
                                                " ON f.id=si.file_id WHERE si.message_id=?", (m["id"],))["id"])
        with self.db.transaction():
            self.db.execute("INSERT INTO purchase_invoices (id, org_id, branch_id, invoice_no, supplier_name_raw,"
                            " status, source_type, source_file_id) VALUES (?,?,?,?,?,?,?,?)",
                            (new_id(), self.ctx.org_id, self.ctx.branch_id, "INV-BOOK-1", "مورد تجريبي", "draft",
                             "image", file_id))
        data, mime, name = self.purch.get_file(self.ctx, file_id)
        self.assertEqual((data, mime, name), (PNG, "image/png", "رف.png"))
        self.assertEqual(book.image(self.db, self.up, self.ctx, m["images"][0]["id"]), (PNG, "image/png"))
