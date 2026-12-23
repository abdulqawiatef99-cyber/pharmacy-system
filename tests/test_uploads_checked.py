"""An uploaded picture or PDF opens and is of a size this PC can draw, or it is refused in words and nothing is kept;
a kept file is shown only as a picture or a PDF."""
import io
import struct
import unittest
import zlib

from PIL import Image

from app.core import uploads
from app.core.errors import ValidationFailed
from app.core.messages import msg
from tests.fixtures.make_invoices import excel_invoice
from tests.fixtures.pictures import picture
from tests.test_api import FUT, APICase, H

PDF = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n2 0 obj\n<< /Type /Pages /Kids [] /Count 0 >>\nendobj\ntrailer << /Root 1 0 R >>\nstartxref\n0\n%%EOF\n"


def saying(width: int, height: int) -> bytes:
    """A PNG of a few bytes whose first lines say this width and height."""
    part = lambda name, body: struct.pack(">I", len(body)) + name + body + struct.pack(">I", zlib.crc32(name + body))  # noqa: E731
    return (b"\x89PNG\r\n\x1a\n" + part(b"IHDR", struct.pack(">IIBBBBB", width, height, 1, 0, 0, 0, 0))
            + part(b"IDAT", zlib.compress(b"\x00")) + part(b"IEND", b""))


def noise(kind: str, width: int = 300, height: int = 200) -> bytes:
    out = io.BytesIO()
    Image.effect_noise((width, height), 60).convert("RGB").save(out, kind)
    return out.getvalue()


def jpeg_saying(width: int, height: int) -> bytes:
    data = bytearray(picture(8, 8, "JPEG"))
    at = data.index(b"\xff\xc0") + 5
    data[at:at + 4] = struct.pack(">HH", height, width)
    return bytes(data)


class TestCheck(unittest.TestCase):
    def refused(self, data, key):
        with self.assertRaises(ValidationFailed) as e:
            uploads.check(data)
        self.assertEqual(str(e.exception), msg(key))

    def test_what_a_phone_and_a_scanner_send_passes(self):
        for data in (picture(), picture(1600, 1200, "JPEG"), picture(300, 200, "WEBP"), saying(9280, 6920), saying(6936, 9248), jpeg_saying(8160, 6144), PDF,
                     picture(400, 300, "MPO"), picture(400, 300, "JPEG") + b"a film behind it \xff\xda" * 40, picture() + b"\x00" * 50,
                     PDF.replace(b"1 0 obj", b"1\t0\tobj").replace(b"2 0 obj", b"2 0\nobj"), PDF + b"\x00" * 6000):
            uploads.check(data)

    def test_a_file_cut_off_on_its_way(self):
        """Its first lines are whole: the picture opened, and half of it was grey."""
        for kind in ("PNG", "JPEG", "WEBP"):
            whole = noise(kind)
            uploads.check(whole)
            for part in (len(whole) // 3, len(whole) - 20):
                with self.subTest(kind=kind, part=part):
                    self.refused(whole[:part], "upload.picture_unreadable")
        little, big = noise("JPEG", 60, 40), noise("JPEG")
        camera = big[:2] + b"\xff\xe2" + struct.pack(">H", len(little) + 2) + little + big[2:]          # keeps a little picture inside
        uploads.check(camera)
        self.refused(camera[:-20], "upload.picture_unreadable")
        first_page = PDF + b"3 0 obj\n" + b"x" * 9000
        self.refused(first_page, "upload.pdf_unreadable")
        uploads.check(first_page + b"\nendobj\nstartxref\n12\n%%EOF")

    def test_a_picture_too_big_to_draw(self):
        for data in (saying(20000, 20000), saying(8100, 8100), saying(100, 1_000_000), jpeg_saying(12000, 9000), jpeg_saying(65000, 65000)):
            self.refused(data, "upload.picture_dimensions")

    def test_a_file_that_does_not_open(self):
        for data in (b"\x89PNG", b"\x89PNG\r\n\x1a\n" + b"0" * 100, picture()[:20], b"\xff\xd8\xff", b"\xff\xd8\xff\xe0" + b"1" * 60, b"RIFF\x04\x00\x00\x00WEBP"):
            self.refused(data, "upload.picture_unreadable")
        for data in (b"%PDF", b"%PDF-1.4\nnot a paper", PDF[:60]):
            self.refused(data, "upload.pdf_unreadable")

    def test_any_other_file_is_not_its_business(self):
        for data in (b"", b"RIFF", b"\x00\x01", "الصنف,الكمية".encode(), b"PK\x03\x04"):
            uploads.check(data)


class TestDoors(APICase):
    def setUp(self):
        super().setUp()
        self.http_login()
        self.sale = self.c.post("/api/sales", json={}, headers=H).json()["id"]

    def kept(self):
        return self.db.one("SELECT count(*) n FROM source_files")["n"], len([p for p in (self.tmp / "up").rglob("*") if p.is_file()])

    def test_every_door_refuses_it_and_keeps_nothing(self):
        for data, key in ((saying(20000, 20000), "upload.picture_dimensions"), (picture()[:20], "upload.picture_unreadable")):
            for path, field in ((f"/api/sales/{self.sale}/attachments", "file"), ("/api/shortage-book", "image"), ("/api/purchases/import", "file")):
                with self.subTest(path=path, key=key):
                    r = self.c.post(path, files={field: ("x.png", data, "image/png")}, data={"text": "رف"}, headers=H)
                    self.assertEqual((r.status_code, r.json()["error"]["message"]), (422, msg(key)))
        r = self.c.post(f"/api/sales/{self.sale}/attachments", files={"file": ("x.pdf", b"%PDF-1.4\n", "application/pdf")}, headers=H)
        self.assertEqual((r.status_code, r.json()["error"]["message"]), (422, msg("upload.pdf_unreadable")))
        self.assertEqual(self.kept(), (0, 0))

    def test_a_kept_file_is_shown_only_as_a_picture_or_a_pdf(self):
        proof = self.c.post(f"/api/sales/{self.sale}/attachments", files={"file": ("p.png", picture(), "image/png")}, headers=H).json()["attachments"][0]["id"]
        shelf = self.c.post("/api/shortage-book", files={"image": ("s.png", picture(9, 9), "image/png")}, data={"text": "رف"}, headers=H).json()["images"][0]["id"]
        for path in (f"/api/attachments/{proof}", f"/api/shortage-book/images/{shelf}"):
            r = self.c.get(path)
            self.assertEqual((r.status_code, r.headers["content-type"], r.headers["content-disposition"]), (200, "image/png", "inline"))
        with self.db.transaction():
            self.db.execute("UPDATE source_files SET mime_type='text/html'")
        for path in (f"/api/attachments/{proof}", f"/api/shortage-book/images/{shelf}"):
            r = self.c.get(path)
            self.assertEqual((r.status_code, r.headers["content-type"], r.headers["content-disposition"]),
                             (200, "application/octet-stream", "attachment; filename=source"))
            self.assertEqual(r.headers["x-content-type-options"], "nosniff")

    def test_a_sheet_is_downloaded_by_its_type_whatever_its_name(self):
        """A name that ended in Arabic letters answered 500 to its own download."""
        sheet = excel_invoice([("PANADOL 500 MG 24 TAB", 10, 0, 40, 20, 32, 320, "P1", FUT, None)])
        table = "رقم الفاتورة,A-7\nالصنف,الكمية,الإجمالي\nPanadol 500mg 24 tab,2,64\n".encode("utf-8-sig")
        for name, data, ending in (("فاتورة.ملف", sheet, ".xlsx"), ("فاتورة.جدول", table, ".csv"), ("a.txt", table + b"\n", ".csv")):
            with self.subTest(name=name):
                r = self.c.post("/api/purchases/import", files={"file": (name, data, "application/octet-stream")}, headers=H)
                self.assertEqual(r.status_code, 201, r.text)
                got = self.c.get(f"/api/files/{r.json()['invoice']['source_file_id']}")
                self.assertEqual((got.status_code, got.headers["content-disposition"], got.content), (200, f"attachment; filename=source{ending}", data))
                self.c.post(f"/api/purchases/{r.json()['invoice']['id']}/cancel", json={"reason": "تجربة"}, headers=H)
