"""A picture or a PDF somebody uploads, looked at before it is kept: does it open, and can this PC draw it?

Which types a screen takes is that screen's own list. A picture says its width and height in its first bytes, and a
small file can say a huge one: only those bytes are read here, nothing is drawn. A file cut off on its way opens nowhere,
so it is refused while the person who has it is still at the counter.
"""
from __future__ import annotations

import io
import threading
import zlib
from contextlib import contextmanager

from PIL import Image

from .errors import ValidationFailed
from .messages import msg

MAX_PIXELS = 65_000_000            # a phone of 64 megapixels; on the screen that is 260 MB of the PC's memory
# The mark a whole picture ends with. It is looked for after the place its drawing begins, because the little picture a
# camera keeps inside ends with one too; what a phone adds behind it is no matter. A cut-off WEBP does not open at all.
_ENDS = {"PNG": b"IEND\xaeB`\x82", "JPEG": b"\xff\xd9", "WEBP": b""}


def _picture_format(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG"):
        return "PNG"
    if data.startswith(b"\xff\xd8\xff"):
        return "JPEG"
    return "WEBP" if data[:4] == b"RIFF" and data[8:12] == b"WEBP" else None


def check(data: bytes) -> None:
    """Refuses, in words, a picture or a PDF that does not open and a picture too big to draw. Any other file passes."""
    kind = _picture_format(data)
    if kind:
        try:
            with Image.open(io.BytesIO(data), formats=(kind,)) as picture:
                pixels, whole = picture.width * picture.height, _ENDS[kind] in data[picture.fp.tell():]
        except Image.DecompressionBombError:
            pixels, whole = MAX_PIXELS + 1, True
        except Exception:                      # whatever the reader says of it, the file is the person's and not a fault here
            pixels, whole = 0, False
        if pixels > MAX_PIXELS:
            raise ValidationFailed(msg("upload.picture_dimensions"), code="picture_dimensions")
        if not whole:
            raise ValidationFailed(msg("upload.picture_unreadable"), code="file_unreadable")
    elif data.startswith(b"%PDF"):             # marks only: a reader would give a made-up file minutes of this PC's time
        end = data.rstrip(b"\x00 \t\r\n")[-4096:]
        if b"obj" not in data or b"startxref" not in end and b"%%EOF" not in end:
            raise ValidationFailed(msg("upload.pdf_unreadable"), code="file_unreadable")


# ------------------------------------------------------------------ a PDF that is read word by word (a supplier's invoice)
# It is read inside the server that sells at the same moment, so what is read of a file has a ceiling: what its parts unpack to,
# how much its pages draw, and in how many places their lines cross. A page of an ordinary invoice, 45 rows of 10 cells, is
# 65,000 words and 510 corners; what is past the ceilings is no invoice, and is refused in words.
MAX_PDF_PART = 64 * 1024 * 1024        # one part of the file once unpacked; a whole Arabic font is 23 MB
MAX_PDF_PAGE_WORDS = 1_000_000         # words and numbers of what one page draws, each time it draws it
MAX_PDF_WORDS = 10_000_000             # of the whole file
MAX_PDF_CORNERS = 5_000                # places where the lines of one page cross: its tables are looked for from each to all
_reading, _once = threading.local(), threading.Lock()


def _too_heavy() -> ValidationFailed:
    _reading.heavy = True              # the PDF library hands on an error of its own instead of this one
    return ValidationFailed(msg("upload.pdf_heavy"), code="pdf_heavy")


class _Unpack:
    """What the PDF library calls `zlib`, with a ceiling."""
    error = zlib.error

    class decompressobj:               # for a damaged part, which it unpacks byte by byte
        def __init__(self):
            self._part, self._left = zlib.decompressobj(), MAX_PDF_PART // 16

        def decompress(self, data: bytes) -> bytes:
            out = self._part.decompress(data)
            self._left -= len(out)
            if self._left < 0:
                raise _too_heavy()
            return out

    @staticmethod
    def decompress(data: bytes) -> bytes:
        part = zlib.decompressobj()
        out = part.decompress(data, MAX_PDF_PART)
        if part.unconsumed_tail:
            raise _too_heavy()
        if not part.eof:
            raise zlib.error("incomplete stream")          # as zlib.decompress says it: the library then keeps what there is
        return out


def _hold_the_library() -> None:
    """Once, before the first file: every part it unpacks and every word it reads passes here, wherever in the file they are."""
    from pdfminer import pdftypes, psparser
    with _once:
        if pdftypes.zlib is _Unpack:
            return
        pdftypes.zlib, read = _Unpack, psparser.PSBaseParser.nexttoken

        def nexttoken(self):
            if (left := getattr(_reading, "words", None)) is not None:
                _reading.words = left = left - 1
                if left < _reading.stop:
                    raise _too_heavy()
            return read(self)
        psparser.PSBaseParser.nexttoken = nexttoken


@contextmanager
def reading_pdf(data: bytes):
    """The opened file (pdfplumber), under the ceilings above; past one of them it is refused in words."""
    import pdfplumber
    _hold_the_library()
    _reading.words, _reading.stop, _reading.heavy = MAX_PDF_WORDS, 0, False
    try:
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            yield pdf
    except Exception:
        if _reading.heavy:
            raise _too_heavy() from None
        raise
    finally:
        _reading.words = None


def pdf_pages(pdf):
    """Its pages one after the other, each let go when the next is asked for: sixty kept together were 900 MB."""
    for page in pdf.pages:
        _reading.stop = max(0, _reading.words - MAX_PDF_PAGE_WORDS)
        yield page
        page.close()


def pdf_tables(page) -> list:
    """The tables of a page. The library looks for them from every place where two lines cross to every other one, so those are
    counted first."""
    from pdfplumber.table import TableFinder, TableSettings, edges_to_intersections
    finder = TableFinder.__new__(TableFinder)              # its lines alone: its own beginning goes on to the cells
    finder.page, finder.settings = page, TableSettings.resolve(None)
    lines = finder.get_edges()
    down = sum(e["orientation"] == "v" for e in lines)
    if down * (len(lines) - down) > 1_000 * MAX_PDF_CORNERS or len(edges_to_intersections(      # past that the counting is long by itself
            lines, finder.settings.intersection_x_tolerance, finder.settings.intersection_y_tolerance)) > MAX_PDF_CORNERS:
        raise _too_heavy()
    return page.extract_tables()
