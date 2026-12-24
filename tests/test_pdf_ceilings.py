"""A supplier's PDF is read under ceilings: what its parts unpack to, how much its pages draw, and in how many places their lines
cross. Past one of them it is refused in words and nothing is left of it; an ordinary invoice reads as it did, row by row, and its
pages are let go one by one while it is read. Invented data only."""
import io
import threading
import zlib
from unittest import mock

import pdfplumber

from app.core import uploads
from app.core.errors import ValidationFailed
from app.core.messages import MESSAGES
from app.purchasing.importers import files
from tests.test_api import APICase, H

BOX = b"/MediaBox [0 0 595 842]"


def part(z: bytes, head: bytes = b"") -> bytes:
    """One part of the file, packed already."""
    return b"<< " + head + b" /Length %d /Filter /FlateDecode >>\nstream\n" % len(z) + z + b"\nendstream"


def pdf(*pages: bytes, forms=()) -> bytes:
    """A PDF of these pages; `forms`: drawings (or a picture) a page can call by /F, each calling the next one."""
    n = len(pages)
    first = 4 + 2 * n
    call = lambda i: b" /XObject << /F %d 0 R >>" % (first + i) if i < len(forms) else b""      # noqa: E731
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Count %d /Kids [%s] >>" % (n, b" ".join(b"%d 0 R" % (4 + 2 * i) for i in range(n))),
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    for i, p in enumerate(pages):
        objs += [b"<< /Type /Page /Parent 2 0 R " + BOX + b" /Resources << /Font << /F1 3 0 R >>" + call(0) + b" >> /Contents %d 0 R >>" % (5 + 2 * i),
                 p if p.startswith(b"<<") else part(zlib.compress(p))]
    objs += [f if f.startswith(b"<<") else part(zlib.compress(f), b"/Type /XObject /Subtype /Form /BBox [0 0 595 842] /Resources <<" + call(i + 1) + b" >>") for i, f in enumerate(forms)]
    out, at = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        at.append(len(out))
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    return (out + b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1) + b"".join(b"%010d 00000 n \n" % a for a in at)
            + b"trailer << /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, len(out)))


def invoice(rows=12, name="Edge Tab") -> bytes:
    """A page with a ruled table: the name, the quantity, the price, the total."""
    out = []
    for r in range(rows):
        for c, word in enumerate((f"{name} {r}", "2", "40.00", "80.00")):
            x, y = 30 + 130 * c, 760 - 20 * r
            out.append(f"{x} {y} 130 20 re S BT /F1 9 Tf {x + 4} {y + 6} Td ({word}) Tj ET\n")
    return "".join(out).encode()


def boxes(rows=40, cells=10) -> bytes:
    """A page whose every cell is a box apart from its neighbours, as some programs draw a table."""
    return "".join(f"{20 + 56 * c} {790 - 19 * r} 51 14 re S BT /F1 6 Tf {23 + 56 * c} {794 - 19 * r} Td ({r}-{c}) Tj ET\n" for r in range(rows) for c in range(cells)).encode()


def squared(n=150) -> bytes:
    """Squared paper: as many lines down as across, a little apart."""
    return "".join(f"10 {10 + 820 * i / n:.1f} m 585 {10 + 820 * i / n:.1f} l S {10 + 575 * i / n:.1f} 10 m {10 + 575 * i / n:.1f} 830 l S\n" for i in range(n)).encode()


def spaces(megabytes: int) -> bytes:
    """One part of a file that is almost nothing until it is unpacked."""
    z = zlib.compressobj(9)
    return b"".join([*(z.compress(b" " * 2 ** 20) for _ in range(megabytes)), z.compress(b"q Q\n"), z.flush()])


class Ceilings(APICase):
    def heavy(self, data, **limits):
        with mock.patch.multiple(uploads, **{"MAX_PDF_WORDS": uploads.MAX_PDF_WORDS, **limits}), self.assertRaises(ValidationFailed) as e:
            files.read_pdf(data)
        self.assertEqual(e.exception.code, "pdf_heavy", str(e.exception))

    def test_an_ordinary_invoice_reads_as_it_did_and_its_pages_are_let_go(self):
        data = pdf(invoice(), invoice(30, "Back Tab"), invoice(5, "Last Tab"), boxes())
        with pdfplumber.open(io.BytesIO(data)) as p:                              # the library alone
            grid = [row for page in p.pages for table in page.extract_tables() for row in table]
            texts = [line for page in p.pages for line in page.extract_text().splitlines()]
        self.assertEqual((len(grid), grid[0]), (47, ["Edge Tab 0", "2", "40.00", "80.00"]))      # a box alone is no table to the library
        self.assertEqual(files.read_pdf(data), (grid, texts, True))
        seen = []
        with uploads.reading_pdf(data) as p:
            for page in uploads.pdf_pages(p):
                self.assertTrue(page.chars)
                self.assertEqual([hasattr(x, "_objects") for x in seen], [False] * len(seen))
                seen.append(page)
        self.assertEqual(len(seen), 4)

    def test_a_part_that_unpacks_past_the_ceiling(self):
        z = spaces(uploads.MAX_PDF_PART // 2 ** 20 + 6)
        self.assertLess(len(z), 200_000)
        self.heavy(pdf(part(z)))
        page = invoice()
        self.heavy(pdf(page), MAX_PDF_PART=len(page) - 1)
        with mock.patch.object(uploads, "MAX_PDF_PART", len(page) + 1):
            self.assertEqual(len(files.read_pdf(pdf(page))[0]), 12)

    def test_a_damaged_part_gives_what_there_is_of_it(self):
        """The end of the packed page is lost: the library reads the rows before it, as ever; past the ceiling it stops."""
        z = zlib.compress(invoice(40), 0)[:-900]
        data = pdf(part(z))
        self.assertGreater(len(files.read_pdf(data)[0]), 30)
        self.heavy(data, MAX_PDF_PART=16 * 2000)

    def test_a_scan_is_a_scan_however_big_its_picture(self):
        """A page that is one picture of 9,000 x 9,000 points, 81 MB once unpacked: nobody unpacks it to look for words."""
        z = zlib.compress(bytes(81_000_000), 1)
        picture = part(z, b"/Type /XObject /Subtype /Image /Width 9000 /Height 9000 /ColorSpace /DeviceGray /BitsPerComponent 8")
        self.assertEqual(files.read_pdf(pdf(b"q 595 0 0 842 0 0 cm /F Do Q\n", forms=[picture])), ([], [], False))

    def test_squared_paper_is_no_invoice(self):
        self.heavy(pdf(squared()))
        self.heavy(pdf(invoice(), squared()))
        self.heavy(pdf(b"".join(b"%d %d m %d %d l S %d %d m %d %d l S\n" % (x, y, x, y + 4, x, y, x + 4, y)     # short ones, everywhere
                                for x in range(10, 580, 9) for y in range(10, 830, 9))))

    def test_what_a_page_draws_again_is_counted_again(self):
        again = pdf(b"/F Do\n" * 10, forms=[b"/F Do\n" * 10] * 3 + [b"1 1 m 2 2 l S\n"])
        self.heavy(again, MAX_PDF_PAGE_WORDS=20_000)

    def test_the_whole_file_has_a_ceiling_of_its_own(self):
        three = pdf(invoice(), invoice(), invoice())
        self.assertEqual(len(files.read_pdf(three)[0]), 36)
        self.heavy(three, MAX_PDF_WORDS=2_000)
        self.heavy(three, MAX_PDF_PAGE_WORDS=500)

    def test_two_files_read_at_once_each_under_its_own(self):
        out, gate = {}, threading.Barrier(2)

        def read(name, data):
            gate.wait(10)
            for _ in range(4):
                try:
                    out.setdefault(name, []).append(len(files.read_pdf(data)[0]))
                except ValidationFailed as e:
                    out.setdefault(name, []).append(e.code)
        both = [threading.Thread(target=read, args=a) for a in (("squared", pdf(squared())), ("invoice", pdf(invoice(), invoice())))]
        [t.start() for t in both], [t.join(60) for t in both]
        self.assertEqual(out, {"squared": ["pdf_heavy"] * 4, "invoice": [24] * 4})

    def test_on_the_way_in_it_is_refused_in_words_and_leaves_nothing(self):
        self.http_login()
        send = lambda **h: self.c.post("/api/purchases/import", files={"file": ("invoice.pdf", pdf(squared()), "application/pdf")}, headers={**H, **h})      # noqa: E731
        r = send()
        self.assertEqual((r.status_code, r.json()["error"]["code"], r.json()["error"]["message"]), (422, "pdf_heavy", MESSAGES["upload.pdf_heavy"]["ar"]))
        self.assertEqual(send(**{"X-UI-Lang": "en"}).json()["error"]["message"], MESSAGES["upload.pdf_heavy"]["en"])
        self.assertEqual([self.db.one(f"SELECT count(*) n FROM {t}")["n"] for t in ("purchase_invoices", "source_files")], [0, 0])
        self.assertEqual([p for p in (self.tmp / "up").rglob("*") if p.is_file()], [])
