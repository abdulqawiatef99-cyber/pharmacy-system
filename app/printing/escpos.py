"""Thermal receipt printing (80 mm ESC/POS) + cash drawer.

Why an image: most thermal printers have no Arabic code page, and the ones
that do don't shape/join Arabic letters. So the receipt is rendered as a
bitmap (Pillow + libraqm for correct right-to-left shaping; on Windows Pillow's raqm
needs fribidi-0.dll next to python.exe, which the installer ships) and sent with the
standard ESC/POS raster command `GS v 0`, which practically every 80 mm
ESC/POS printer supports. The drawer is opened by the printer's kick pulse.

Printing runs inside the server on the pharmacy PC (the printer is attached
to that PC), so phones/tablets can print too, and the browser never needs
access to USB devices. Transports:
  tcp:IP:PORT        network printers (usually port 9100)       — tested with a fake socket printer
  win:PRINTER NAME   Windows print queue, RAW data (pywin32)     — tested with a fake spooler; checked on the
                     pharmacy PC. After sending, the job must leave the queue (or be printing) within a few
                     seconds, else it is cancelled and reported (#98): a queued job would print, and kick
                     the drawer, by itself when the printer is switched on later.
  file:PATH          write bytes to a device/file (/dev/usb/lp0) — tested with a file
Chosen in Settings → receipt (falls back to PHARM_PRINTER); PHARM_RECEIPT_FONT points to a TTF with Arabic.
"""
from __future__ import annotations

import errno
import os
import re
import socket
import time
import unicodedata
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, features

from .settings import fmt_month

DOTS_80MM = 576          # 72 mm printable at 203 dpi (typical 80 mm printer)
DOTS_58MM = 384          # 48 mm printable (58 mm printer)
# The receipt is one picture, but it is not one printer command. `GS v 0` carries the height in two bytes,
# and the printer keeps the whole image in its own memory, so a tall picture either wraps that field or
# overruns the printer's buffer: it then reads the rest of the data as commands and prints symbols that
# never stop (owner, 7 Dec: the report of a shift open since 22/11). Epson's own reference caps one raster
# command at 2303 dots on the 80 mm family; a band well under that is safe on the clones we support too.
BAND_ROWS = 1024         # rows per raster command (128 mm of paper, 72 KB at 576 dots wide)
GS_V0_MAX_ROWS = 65535   # the command's height field: a taller picture cannot be described at all
MAX_JOB_ROWS = 10000     # the tallest paper one job may be (1.25 m); longer is a report to read on screen
ESC, GS = b"\x1b", b"\x1d"
THRESHOLD = 160          # grey above this prints white, at or below black (thermal heads have no grey)
INIT = ESC + b"@"
CUT = GS + b"V" + b"\x42" + b"\x00"          # feed and partial cut
DRAWER_KICK = ESC + b"p" + b"\x00" + b"\x19" + b"\xfa"   # pin 2, 50 ms on, 500 ms off

FONT_CANDIDATES = [
    os.environ.get("PHARM_RECEIPT_FONT", ""),
    "C:/Windows/Fonts/tahoma.ttf", "C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/segoeui.ttf",
    "/usr/share/fonts/truetype/noto/NotoNaskhArabic-Regular.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
]


class PrinterError(RuntimeError):
    pass


class ShapingMissing(PrinterError):
    """This machine cannot join Arabic letters, so no Arabic receipt can be drawn here at all.

    Its own class for the same reason as PrinterTooLong below: without it the sale receipt answered «راجع الطابعة
    (التشغيل، الورق، الاتصال)» — a cable and a roll of paper — when the answer was a library missing from the
    program on this PC. The printer is fine; the copy of the program is not complete."""


class PrinterTooLong(PrinterError):
    """The paper asked for is longer than the printer can be given (check_length).

    Its own class, so a caller that shows a message of its own says *this* on the screen: the sale receipt
    used to answer every printer failure with «الإيصال لم يطبع» and the cashier could not tell a paper that
    was too long from a printer that was off (review of PR 703, owner 8 Dec). `rows` and `limit` are the dots
    asked for and the ceiling, so the message can carry both in metres."""

    def __init__(self, message: str, rows: int, limit: int):
        super().__init__(message)
        self.rows = rows
        self.limit = limit


def find_font() -> str:
    for f in FONT_CANDIDATES:
        if f and Path(f).exists():
            return f
    raise PrinterError("لا يوجد خط عربي للإيصال؛ حدد PHARM_RECEIPT_FONT")


def shaping_available() -> bool:
    return bool(features.check("raqm"))


def shaping_version() -> str | None:
    """The version of the Arabic shaping library on this machine (raqm), or None when it is not there.

    Without it no Arabic receipt can be drawn here: the renderer refuses rather than print letters that are not
    joined (ShapingMissing), so the cashier is told the real cause and prints the invoice from the screen. Whoever
    asks whether this copy can shape Arabic reads it here, without a terminal."""
    try:
        return features.version("raqm") or None
    except (ValueError, AttributeError):        # an older Pillow without features.version
        return None


def upper_en(value: str | None) -> str:
    """UX-26 (owner 26/11): English letters in capitals on paper; Arabic and signs such as µ are left alone."""
    return re.sub(r"[a-z]+", lambda m: m.group(0).upper(), value or "")


def text_direction(value: str) -> str:
    """UX-26: the base direction of a name, from its first letter (English -> ltr, Arabic or none -> rtl)."""
    for ch in value or "":
        kind = unicodedata.bidirectional(ch)
        if kind == "L":
            return "ltr"
        if kind in ("R", "AL"):
            return "rtl"
    return "rtl"


ReceiptRow = tuple[str, str, str | tuple[str, ...]]
RECEIPT_TEMPLATES = ("detailed", "compact", "large")


def _cell_dir(i: int, value: str, heading: bool, lang: str) -> str:
    """Which way one cell is drawn. A heading row follows the receipt's language — English column titles read
    left to right, as the receipt they belong to does. An item name follows its own letters; the figures are
    always left to right, and the quantity («2 box») follows the paper."""
    if heading:
        return "ltr" if lang == "en" else "rtl"
    if i == 1:
        return text_direction(value)
    if i == 2:
        return "ltr" if lang == "en" else "rtl"
    return "ltr"


def render_receipt(lines: list[ReceiptRow], width: int = DOTS_80MM, font_path: str | None = None,
                   *, template: str = "detailed", header: Image.Image | None = None,
                   footer_codes: tuple[Image.Image, ...] = (), lang: str = "ar") -> Image.Image:
    """Lay out receipt rows in printer dots. Pillow/raqm shapes and reorders each cell."""
    from functools import cache

    from .barcode import code128_modules
    from .labels import bold_font

    if not shaping_available():
        raise ShapingMissing("the Arabic shaping library (raqm) is not on this machine")
    fp = font_path or find_font()
    bold_path = bold_font(fp)
    size = 24 if width >= DOTS_80MM else 20
    size += {"compact": -3, "large": 4}.get(template, 0)
    pad, gap = 8, (5 if template == "compact" else 8)
    span = width - 2 * pad
    y = (header.height if header else 0) + 6
    # Each drawing command uses absolute bounds. The image is allocated after wrapping.
    texts, rules, images = [], [], [(0, 0, header)] if header else []

    @cache
    def font(n, bold):
        return ImageFont.truetype(bold_path if bold else fp, n)

    @cache
    def bounds(value, n, bold, direction):
        return font(n, bold).getbbox(value, anchor="lt", direction=direction)

    def fits(value, room, n, bold, direction):
        x0, _, x1, _ = bounds(value, n, bold, direction)
        return x1 - x0 <= room

    def wrap(value, room, n, bold, direction):
        """Use word breaks first, then split a word that is wider than the cell."""
        for paragraph in value.splitlines():
            if paragraph and fits(paragraph, room, n, bold, direction):
                yield paragraph
                continue
            line = ""
            for word in paragraph.split():
                candidate = f"{line} {word}" if line else word
                if fits(candidate, room, n, bold, direction):
                    line = candidate
                    continue
                if line:
                    yield line
                while not fits(word, room, n, bold, direction):
                    lo, hi = 1, len(word)
                    while lo + 1 < hi:
                        mid = (lo + hi) // 2
                        if fits(word[:mid], room, n, bold, direction):
                            lo = mid
                        else:
                            hi = mid
                    yield word[:lo]
                    word = word[lo:]
                line = word
            if line:
                yield line

    def cell(value, left, right, n, *, bold=False, direction="rtl", align="right", single=False):
        if not value:
            return 0
        if single:
            while n > 8 and not fits(value, right - left, n, bold, direction):
                n -= 1
        row_y = y
        for part in wrap(value, right - left, n, bold, direction):
            x0, y0, x1, y1 = bounds(part, n, bold, direction)
            start = right - x1 if align == "right" else (left + right - x0 - x1) // 2
            texts.append((start, row_y - y0, part, font(n, bold), direction))
            row_y += max(n + 3, y1 - y0 + 3)
        return row_y - y

    # Cell edges in RTL order. Numeric cells share right edges with their headings.
    edges = [width - pad - span * k // 100 for k in (0, 7, 43, 63, 81, 100)]
    for kind, right, left in lines:
        if kind == "rule":
            rules.append((pad, y + 2, width - pad - 1, y + 2))
            y += gap
        elif kind in ("columns", "item"):
            values = (left[0], right, *left[1:])
            heading = kind == "columns"
            n = size - 2
            h = max(cell(value, edges[i + 1] + 3, edges[i] - 3, n,
                         bold=heading, direction=_cell_dir(i, value, heading, lang),
                         single=heading or i in (0, 3, 4))
                    for i, value in enumerate(values))
            y += h + gap
            if heading:
                rules.append((pad, y - 3, width - pad - 1, y - 3))
        elif kind == "barcode":
            try:
                bits = code128_modules(right)
            except ValueError:
                continue                     # old invoice identifiers may not be printable ASCII
            module = min(4, span // (len(bits) + 20))
            if not module:
                continue
            start = (width - len(bits) * module) // 2
            for i, bit in enumerate(bits):
                if bit == "1":
                    x = start + i * module
                    rules.append((x, y + 4, x + module - 1, y + 49))
            y += 55
            y += cell(right, pad, width - pad, size - 3, direction="ltr", align="center") + gap
        elif kind == "footer_codes":
            for code in footer_codes:
                images.append(((width - code.width) // 2, y, code))
                y += code.height + gap
        else:
            if kind == "detail" and right.startswith("خصم "):
                right = f"خصم \u2066{right.removeprefix('خصم ')}\u2069"
            n = {"title": size + 12, "total": size + 10, "small": size - 2, "customer": size + 2,
                 "center": size - 2, "detail": size - 3}.get(kind, size)
            bold = kind in ("title", "total", "customer")     # UX-26: the customer's details bold and larger
            center = kind in ("title", "center")
            if left:
                # The date and invoice number occupy the same row, even at 58 mm.
                middle = pad + (span // 2 if kind == "small" else span * 42 // 100)
                h1 = cell(right, middle + 4, width - pad, n, bold=bold, single=kind == "small")
                h2 = cell(left, pad, middle - 4, n, bold=bold,
                          direction="ltr", single=True)
                y += max(h1, h2) + gap
            else:
                end = edges[1] - 3 if kind == "detail" else width - pad
                y += cell(right, pad, end, n, bold=bold, align="center" if center else "right") + gap

    img = Image.new("L", (width, y + 6), 255)
    draw = ImageDraw.Draw(img)
    for x, top, part in images:
        img.paste(part, (x, top))
    for box in rules:
        draw.rectangle(box, fill=0)
    for x, top, value, face, direction in texts:
        draw.text((x, top), value, font=face, direction=direction, anchor="lt", fill=0)
    return img


def qr_block(width: int, text: str, caption: str = "", font_path: str | None = None,
             max_w: int | None = None, module: int | None = None) -> Image.Image:
    """A QR code with its caption under it (F27), so the customer knows what scanning it does."""
    from . import qr
    m = qr.encode(text)
    target = 168 if width >= DOTS_80MM else 136          # ~21 / 17 mm at 203 dpi
    module = module or max(2, min(6, target // (len(m) + 8)))
    q = qr.image(m, module=module, quiet=4)
    if not caption:
        return q
    # the caption never makes the block wider than max_w (Codex P2 on #103): smaller font, then cut with …
    limit = max(q.width, (max_w or width) - 8)
    rtl = "rtl" if shaping_available() else None
    probe = ImageDraw.Draw(q)
    for size in range(20 if width >= DOTS_80MM else 18, 13, -1):
        f = ImageFont.truetype(font_path or find_font(), size)
        if probe.textlength(caption, font=f, direction=rtl) <= limit:
            break
    while len(caption) > 1 and probe.textlength(caption, font=f, direction=rtl) > limit:
        caption = caption[:-2] + "…"
    tw = probe.textlength(caption, font=f, direction=rtl)
    w = max(q.width, int(tw) + 8)
    img = Image.new("L", (w, q.height + 26), 255)
    img.paste(q, ((w - q.width) // 2, 0))
    ImageDraw.Draw(img).text(((w - tw) / 2, q.height - 6), caption, font=f, fill=0, direction=rtl)
    return img


def receipt_header(width: int, logo_png: bytes | None = None, qr_text: str = "", qr_caption: str = "",
                   font_path: str | None = None) -> Image.Image | None:
    """Logo and/or QR code above the receipt text (F27): logo on the right and QR on the left
    (Arabic reads right to left), or either one centred. Grayscale; raster_bytes makes it 1-bit."""
    from . import logo as logo_mod
    if not logo_png and not qr_text:
        return None
    pad, gap = 8, 16
    # beside a logo the code and its caption keep to the left half; alone, the whole width
    q = qr_block(width, qr_text, qr_caption, font_path,
                 max_w=(width // 2 - pad) if logo_png else width - 2 * pad) if qr_text else None
    lg = None
    if logo_png:
        room = max(1, width - 2 * pad - ((q.width + gap) if q else 0))
        lg = logo_mod.bitmap(logo_png, room, 200 if width >= DOTS_80MM else 160)
    h = max(x.height for x in (q, lg) if x) + 8
    img = Image.new("L", (width, h), 255)
    if lg and q:
        img.paste(lg, (width - pad - lg.width, (h - lg.height) // 2))
        img.paste(q, (pad, (h - q.height) // 2))
    else:
        x = lg or q
        img.paste(x, ((width - x.width) // 2, (h - x.height) // 2))
    return img


def receipt_footer_qr(width: int, text: str, caption: str = "", font_path: str | None = None) -> Image.Image | None:
    """The optional second code, centred under the receipt (F27)."""
    if not text:
        return None
    b = qr_block(width, text, caption, font_path, max_w=width - 16)
    img = Image.new("L", (width, b.height + 12), 255)
    img.paste(b, ((width - b.width) // 2, 6))
    return img


def _note_lines(width: int, text: str, f, draw, rtl: str | None = None) -> list[str]:
    """The lines the footer note draws: one per line of `text`, wrapped on spaces; a word wider than the paper
    is broken by character and carried on to the next line, so nothing is ever clipped (manager 09/12, 741 v3.3).
    `rtl` is the base direction the lines are drawn with, so measuring and drawing agree: Pillow without raqm
    raises on direction="rtl", and a line measured one way and drawn another is a line that can vanish
    (manager 09/12, 741 v3.4)."""
    limit = width - 16

    def fits(s: str) -> bool:
        return draw.textlength(s, font=f, direction=rtl) <= limit

    lines: list[str] = []
    for part in text.split("\n"):
        cur = ""
        for word in part.split():
            if fits(f"{cur} {word}".strip()):
                cur = f"{cur} {word}".strip()
                continue
            if cur:
                lines.append(cur)
                cur = ""
            while not fits(word):                 # a word wider than the paper: break it by character
                cut = max(1, next((n for n in range(len(word) - 1, 0, -1) if fits(word[:n])), 0))
                lines.append(word[:cut])
                word = word[cut:]
            cur = word
        if cur:
            lines.append(cur)
    return lines


def receipt_footer_note(width: int, text: str, font_path: str | None = None) -> Image.Image | None:
    """The short written lines centred under the footer code (741): Facebook and InstaPay, each on its own line
    (one per line of `text`), so a long link wraps inside its own part and never runs into the next one. A part
    that does not fit goes name first and the link under it, and a link wider than the paper is broken by
    character instead of being clipped. No text gives no image."""
    if not text or not text.strip():
        return None
    rtl = "rtl" if shaping_available() else None
    f = ImageFont.truetype(font_path or find_font(), 20 if width >= DOTS_80MM else 18)
    draw = ImageDraw.Draw(Image.new("L", (1, 1), 255))
    lines = _note_lines(width, text, f, draw, rtl)
    if not lines:
        return None
    step = f.size + 6
    img = Image.new("L", (width, step * len(lines) + 12), 255)
    d = ImageDraw.Draw(img)
    for i, line in enumerate(lines):
        tw = d.textlength(line, font=f, direction=rtl)
        d.text((max(0, (width - tw) / 2), 6 + i * step), line, font=f, fill=0, direction=rtl)
    return img


def paper_meters(rows: int) -> float:
    """The paper a raster of `rows` dots takes at 203 dpi (8 dots a millimetre)."""
    return rows / 8 / 1000


def check_length(img: Image.Image, copies: int = 1) -> None:
    """Refuse a job longer than MAX_JOB_ROWS before a byte of it reaches the printer.

    A picture past the printer's own limits is not something the printer survives: `GS v 0` describes the
    height in two bytes and the printer holds the whole image in memory, so past either the rest of the data
    is read as commands (random symbols that never stop, the owner's report of 7 Dec). Long papers are cut
    down where they are built — the shift report summarises its detail lines (documents.shift_rows)."""
    rows = img.height * max(1, copies)
    if rows > MAX_JOB_ROWS:
        raise PrinterTooLong(
            f"الطباعة أطول من الحد المسموح ({paper_meters(rows):.1f} متر، والحد {paper_meters(MAX_JOB_ROWS):.1f} متر) — "
            "اطبع التقرير من صفحته على الشاشة، أو اطبعه مختصر", rows=rows, limit=MAX_JOB_ROWS)


def raster_bands(img: Image.Image, rows: int = BAND_ROWS) -> list[bytes]:
    """The image as several short `GS v 0` commands of at most `rows` dots each (1 bit per dot, MSB first,
    black = 1). The bands join into the same picture: the printer feeds one line at a time, so where the
    picture is cut into commands makes no difference on paper."""
    bw = img.convert("L").point(lambda p: 255 if p > THRESHOLD else 0, mode="1")
    w, h = bw.size
    if h > GS_V0_MAX_ROWS:
        raise PrinterTooLong(
            f"صورة الطباعة أطول من اللي أمر الطابعة يقدر يوصفه ({h} سطر طباعة، والحد {GS_V0_MAX_ROWS}) — "
            "اطبع التقرير من صفحته على الشاشة، أو اطبعه مختصر", rows=h, limit=GS_V0_MAX_ROWS)
    wb = (w + 7) // 8
    px = bw.load()
    out: list[bytes] = []
    for top in range(0, h, rows):
        band = min(rows, h - top)
        data = bytearray()
        for yy in range(top, top + band):
            for xb in range(wb):
                byte = 0
                for bit in range(8):
                    x = xb * 8 + bit
                    if x < w and px[x, yy] == 0:
                        byte |= 0x80 >> bit
                data.append(byte)
        out.append(GS + b"v0" + b"\x00" + bytes([wb & 0xFF, wb >> 8, band & 0xFF, band >> 8]) + bytes(data))
    return out


def raster_bytes(img: Image.Image) -> bytes:
    """ESC/POS `GS v 0` raster image as one command (1 bit per dot, MSB first, black = 1)."""
    return b"".join(raster_bands(img, rows=GS_V0_MAX_ROWS))


def receipt_job(img: Image.Image, open_drawer: bool = False, timing: str = "after", copies: int = 1) -> bytes:
    """One print job; the drawer pulse goes before the receipt, between the image and the cut, or after
    the cut (the owner's setting, #81), and only once whatever the number of copies."""
    check_length(img, copies)
    bands = b"".join(raster_bands(img))          # short commands: a tall picture is more than the printer holds
    kick = DRAWER_KICK if open_drawer else b""
    one = bands + b"\n\n\n" + CUT
    if timing == "before":
        return INIT + kick + one * copies
    if timing == "with":
        return INIT + bands + kick + b"\n\n\n" + CUT + one * (copies - 1)
    return INIT + one * copies + kick


# ---------------------------------------------------------------- transports
def send(target: str, data: bytes, timeout: float = 5.0) -> None:
    if not target or target == "none":
        raise PrinterError("لم تُختر طابعة الإيصال (البرنامج والنسخ الاحتياطي ← طابعة الإيصال والدرج)")
    kind, _, rest = target.partition(":")
    try:
        if kind == "tcp":
            host, _, port = rest.rpartition(":")
            with socket.create_connection((host, int(port)), timeout=timeout) as s:
                s.sendall(data)
        elif kind == "file":
            with open(rest, "wb") as f:
                f.write(data)
        elif kind == "win":
            _send_windows(rest, data)
        else:
            raise PrinterError(f"نوع طابعة غير معروف: {kind}")
    except PrinterError:
        raise
    except (OSError, ValueError) as e:
        raise PrinterError(f"تعذر الوصول للطابعة: {send_reason(e)}") from e


def send_reason(e: BaseException) -> str:
    """Why the printer could not be reached, in the words the cashier reads. The raw Python text («[Errno 111]
    Connection refused», «invalid literal for int()...») used to be shown after the Arabic prefix, which tells
    the person at the counter nothing (review full-2026-12-04, M-064). The error number is kept for support."""
    code = getattr(e, "errno", None)
    suffix = f" (كود {code})" if isinstance(code, int) and code > 0 else ""
    if isinstance(e, ConnectionRefusedError) or code == errno.ECONNREFUSED:
        # something answered and nothing listens on that port: the printer may be on with the wrong address
        return "مفيش أي خدمة شغالة على العنوان والمنفذ دول، فاتأكد إن الطابعة شغالة وراجع العنوان والمنفذ في الإعدادات" + suffix
    if isinstance(e, (TimeoutError, socket.timeout)):
        return "الطابعة ماردتش في الوقت المحدد، اتأكد إنها شغالة وعلى نفس الشبكة وراجع العنوان" + suffix
    if isinstance(e, socket.gaierror):
        return "عنوان الطابعة مش معروف على الشبكة، راجع العنوان في الإعدادات" + suffix
    if code in (errno.EHOSTUNREACH, errno.ENETUNREACH):
        return "الجهاز مش قادر يوصل للعنوان ده: اتأكد إن الواي فاي أو الكابل شغال وإن عنوان الطابعة صح" + suffix
    if isinstance(e, FileNotFoundError):
        return "مسار الطابعة مش موجود على الجهاز، راجع إعداد الطابعة" + suffix
    if isinstance(e, PermissionError):
        return "البرنامج مش مسموح له يطبع على الطابعة دي" + suffix
    if isinstance(e, ValueError):
        return "إعداد الطابعة غير صحيح، راجع إعداد الطابعة (الشكل: tcp:192.168.1.50:9100)"
    if isinstance(e, OSError):
        return "الطابعة مش متاحة دلوقتي، اتأكد إنها شغالة ومتصلة" + suffix
    return "حصل خطأ غير متوقع في الطباعة، جرّب تاني ولو اتكرر ابعته للدعم"


def windows_printers() -> list[str]:   # pragma: no cover - needs Windows
    """Printer names as Windows lists them (local and shared); empty off Windows."""
    try:
        import win32print  # type: ignore
    except ImportError:
        return []
    flags = win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS
    return sorted({p[2] for p in win32print.EnumPrinters(flags, None, 1)})


# #98: how long a Windows job may wait in the queue before the printer counts as not answering
SPOOL_WAIT = 6.0
SPOOL_POLL = 0.25
_JOB_STUCK = 0x2 | 0x20 | 0x40 | 0x200 | 0x400 | 0x1   # ERROR, OFFLINE, PAPEROUT, BLOCKED_DEVQ, USER_INTERVENTION, PAUSED
_JOB_PRINTING = 0x10
_JOB_DONE = 0x80 | 0x1000   # PRINTED, COMPLETE: finished but kept in the queue ("Keep printed documents")


def _send_windows(printer_name: str, data: bytes, wait: float | None = None, clock=time.monotonic,
                  sleep=time.sleep) -> None:
    """RAW job to a Windows queue, then make sure the printer took it (#98). Windows keeps a job for a printer
    that is switched off and reports the printer as ready; the job (and its drawer pulse) would then fire by
    itself when the printer comes back. So: wait until the job has left the queue, or is printing with no
    error, or is marked printed/complete (a queue set to keep printed documents holds finished jobs).
    Otherwise cancel it and raise PrinterError, so the screen warns and nothing fires later."""
    try:
        import win32print  # type: ignore
    except ImportError as e:
        raise PrinterError("الطباعة على Windows تحتاج إلى تثبيت pywin32 (pip install pywin32)") from e
    wait = SPOOL_WAIT if wait is None else wait
    try:
        h = win32print.OpenPrinter(printer_name)
        try:
            job = win32print.StartDocPrinter(h, 1, ("pharmacy-print", None, "RAW"))
            try:
                win32print.StartPagePrinter(h)
                win32print.WritePrinter(h, data)
                win32print.EndPagePrinter(h)
            finally:
                win32print.EndDocPrinter(h)
            await_job(win32print, h, job, wait, clock, sleep)
        finally:
            win32print.ClosePrinter(h)
    except PrinterError:
        raise
    except Exception as e:  # noqa: BLE001 — pywintypes.error is neither OSError nor ValueError
        # a wrong or renamed Windows queue is the normal setup mistake, and its English (1801, 'OpenPrinter',
        # 'The printer name is invalid.') used to reach the checkout screen as it was (M-064 review)
        from .driver import win_error_text
        raise PrinterError(win_error_text(e, "تعذرت الطباعة على طابعة ويندوز، راجع اسم الطابعة في الإعدادات")) from e


def await_job(win32print, h, job: int, wait: float, clock=time.monotonic, sleep=time.sleep) -> None:
    """#98: the job has left the queue, or is printing (or printed) with no error, within `wait` seconds;
    otherwise it is cancelled and PrinterError raised. Shared by the RAW queue and the driver labels (#100)."""
    end = clock() + wait
    while True:
        status = _job_status(win32print, h, job)
        if status is None or (status & (_JOB_PRINTING | _JOB_DONE) and not status & _JOB_STUCK):
            return
        if clock() >= end:
            break
        sleep(SPOOL_POLL)
    try:
        win32print.SetJob(h, job, 0, None, win32print.JOB_CONTROL_DELETE)
        cancelled = True
    except Exception:  # noqa: BLE001 — pywintypes.error; reported below
        cancelled = False
    if cancelled:
        raise PrinterError("الطابعة لا تستجيب (مطفأة أو غير موصلة أو نفد الورق) — أُلغي أمر الطباعة، فلن يُطبع لاحقًا من تلقاء نفسه")
    raise PrinterError("الطابعة لا تستجيب، وتعذر إلغاء أمر الطباعة من ويندوز: امسحه من قائمة الطباعة قبل تشغيل الطابعة")


def _job_status(win32print, h, job: int) -> int | None:
    """The job's status bits, or None once it has left the queue. If Windows will not list the queue,
    None too: the job was handed over and the check is skipped (the behaviour before #98)."""
    try:
        jobs = win32print.EnumJobs(h, 0, 999, 1)
    except Exception:  # noqa: BLE001 — pywintypes.error
        return None
    for j in jobs:
        if j.get("JobId") == job:
            return int(j.get("Status") or 0)
    return None


def _unit(name: str | None, default: str) -> str:
    return name if name not in (None, "", "unit", "pack") else default


def qty_parts(l: dict, lang: str = "ar") -> tuple[int, int, str, str]:
    """(boxes, loose units, box name, unit name) of a sold line: the unit it was sold in (U2-24), never only
    the base units («6 شريط» for one box).

    The language changes only the *default* unit words («علبة»/«وحدة»): a name the pharmacy stored on the item
    («علبة كبيرة», «شريط») is its own words and comes back exactly as stored, in either language."""
    it, q = l["item"], l["qty_base"]
    ps = max(1, it.get("pack_size") or 1)
    pack_default, unit_default = ("box", "unit") if lang == "en" else ("علبة", "وحدة")
    pack, unit = _unit(it.get("pack_unit"), pack_default), _unit(it.get("base_unit"), unit_default)
    return (q // ps, q % ps, pack, unit) if ps > 1 else (0, q, pack, unit)


def qty_text(l: dict, lang: str = "ar") -> str:
    b, u, pack, unit = qty_parts(l, lang)
    return " + ".join(x for x in (f"{b} {pack}" if b else "", f"{u} {unit}" if u else "") if x) or "0"


def unit_price(l: dict) -> int | None:
    """Price before discount of one sold unit (a box when sold in whole boxes), whole piastres half up. None when
    the line left from batches at different public prices: an average was never charged (Codex P1 on #423), so the
    receipt shows the quantity and the line total only."""
    b, u, _, _ = qty_parts(l)
    gross = l.get("gross")
    if gross is None:
        return None
    packs = {(a.get("pack_price"), a.get("pack_size")) for a in l.get("allocations") or []
             if a.get("pack_price") is not None}
    if len(packs) > 1:
        return None
    n = b if b and not u else (b * max(1, l["item"].get("pack_size") or 1) + u)
    return (2 * gross + n) // (2 * n) if n else None


def public_price_rows(line: dict, lang: str = "ar") -> list[tuple[str, int | None, int]]:
    """Receipt rows share saved allocation prices across browser and thermal rendering."""
    _, _, pack, unit = qty_parts(line, lang)
    return [(f"{row['qty']} {pack if row['pack'] else unit}", row["price"], row["gross"])
            for row in line.get("official_prices", [])] or [
                (qty_text(line, lang), unit_price(line), line.get("gross", line["line_total"]))]


def _spread(line: dict, rows: list[tuple[str, int | None, int]], off: int) -> list[tuple[str, int | None, int]]:
    """UX-26: a hidden discount taken off the line's rows by their share of the gross (the sales rule: whole piastres,
    largest remainders, never more than a row's amount), so the printed rows still add up to what was paid. The price
    shown is the net one when it divides exactly, else the row's own public price (never a rounded price)."""
    from ..sales.service import spread
    counts = [r["qty"] for r in line.get("official_prices") or []]
    if len(counts) != len(rows):
        b, u, _, _ = qty_parts(line)
        counts = [b if b and not u else b * max(1, line["item"].get("pack_size") or 1) + u]
    cuts = spread(off, [g for _, _, g in rows])
    out = []
    for i, ((qty, price, gross), cut) in enumerate(zip(rows, cuts)):
        net = gross - cut
        n = counts[i] if i < len(counts) else 0
        out.append((qty, net // n if n and net % n == 0 else price, net))
    return out


def discount_view(sale: dict, cfg: dict, lang: str = "ar") -> dict:
    """UX-26 (owner 26/11): what the receipt shows of the discounts. A hidden kind is folded into the lines, so the
    customer sees net amounts that add up to the same final total. item/invoice = None when hidden."""
    show_item, show_inv = cfg.get("show_item_discount", True), cfg.get("show_invoice_discount", True)
    lines, hidden = [], 0
    for line in sale["lines"]:
        inv = line.get("invoice_share") or 0
        item = (line["discount"] - inv if line.get("discount") is not None else line.get("discount_amount") or 0)
        off = (0 if show_item else item) + (0 if show_inv else inv)
        rows = public_price_rows(line, lang)
        if off and line.get("gross") is None and not line.get("official_prices"):
            off = 0                       # an old line known only by its net total: nothing more to take off
        lines.append((line, _spread(line, rows, off) if off else rows, item if show_item else 0))
        hidden += off
    inv_total = sum(line.get("invoice_share") or 0 for line in sale["lines"])
    item_total = sale["discount_total"] - inv_total
    shown = (item_total if show_item else 0) + (inv_total if show_inv else 0)
    return {"lines": lines, "subtotal": (sale.get("subtotal") or 0) - hidden,
            "item": item_total if show_item else None, "invoice": inv_total if show_inv else None, "shown": shown}


def policy_text(n: int, restricted: bool, lang: str = "ar") -> str:
    """The return-policy line, the same on the thermal and the browser receipt (B1), in the receipt's language."""
    if lang == "en":
        text = ("Returns are not available on this invoice" if n <= 0 else
                f"Return within {n} day{'s' if n != 1 else ''} with this invoice")
        return text + (" · Items marked ✱ cannot be returned or exchanged" if restricted else "")
    if n <= 0:
        text = "المرتجع غير متاح بهذه الفاتورة"
    else:
        days = {1: "يوم واحد", 2: "يومين"}.get(n) or (f"{n} أيام" if 3 <= n <= 10 else f"{n} يومًا")
        text = f"المرتجع خلال {days} بهذه الفاتورة"
    return text + (" · الأصناف التي عليها ✱ لا تُقبل إعادتها ولا استبدالها" if restricted else "")


def _receipt_amount(piasters: int) -> str:
    """The amount as every screen and every message shows it: 1,234.56. Measured on 58 mm: "1,234.56" is 78 of the
    368 printable dots at the receipt's font size, so the separator costs 5 dots and breaks nothing (10/12)."""
    pounds, remainder = divmod(abs(piasters), 100)
    return f"{'-' if piasters < 0 else ''}{pounds:,}.{remainder:02d}"


def receipt_lines(org_name: str, sale: dict, when: str, cfg: dict | None = None, *, seller: str = "",
                  cashier: str = "", given: int = 0, return_days: int | None = None) -> list[ReceiptRow]:
    """Build the thermal receipt from the saved sale and its public-price allocations."""
    cfg = cfg or {}
    # جزء ج: the words the program writes on the customer's copy follow the print setting, the same one the
    # browser receipt and the return slip already use. What the pharmacy typed (its name, its lines, its header,
    # its footer, its own unit words) is never translated: it prints as typed, on either language.
    rl = "en" if cfg.get("receipt_lang") == "en" else "ar"

    def L(ar: str, en: str) -> str:
        return en if rl == "en" else ar

    amount = _receipt_amount
    out = [("title", cfg.get("title") or org_name, "")]
    out.extend(("center", ln, "") for ln in cfg.get("lines") or () if ln)
    if cfg.get("header"):
        out.append(("center", cfg["header"], ""))
    for key, label in (("tax_no", L("رقم التسجيل الضريبي", "Tax registration no.")),
                       ("cr_no", L("السجل التجاري", "Commercial register"))):
        if cfg.get(key):
            out.append(("small", f"{label}: {cfg[key]}", ""))
    out.extend([("rule", "", ""), ("small", L(f"فاتورة رقم {sale['sale_no']}", f"Invoice {sale['sale_no']}"), when)])
    if cfg.get("show_cashier", True) and (seller or cashier):
        # UX-26 (owner 26/11): one name, the person who made the sale (the one who completed it if unknown)
        out.append(("small", L(f"البائع: {seller or cashier}", f"Seller: {seller or cashier}"), ""))
    voided = sale.get("status") == "voided"
    if voided:                                   # the void slip (owner 04/12): what was cancelled, why, when, by whom
        out.extend([("rule", "", ""), ("total", L("إيصال إلغاء", "VOID RECEIPT"), ""),
                    ("center", L("هذه الفاتورة ملغاة", "This invoice is cancelled"), "")])
        if sale.get("void_reason"):
            out.append(("small", L(f"السبب: {sale['void_reason']}", f"Reason: {sale['void_reason']}"), ""))
        if sale.get("voided_when"):
            out.append(("small", L(f"أُلغيت: {sale['voided_when']}", f"Voided: {sale['voided_when']}"), ""))
        if sale.get("voided_by_name"):
            out.append(("small", L(f"ألغاها: {sale['voided_by_name']}", f"Voided by: {sale['voided_by_name']}"), ""))
        out.append(("center", L("أُعيدت هذه الأصناف إلى المخزون", "These items went back to stock"), ""))

    customer, delivery = sale.get("customer") or {}, sale.get("delivery") or {}
    is_delivery = sale.get("kind") == "delivery"
    is_credit = bool(sale.get("on_credit"))
    if (customer and cfg.get("show_customer", True)) or is_delivery or is_credit:
        if customer.get("name"):
            code = customer.get("estock_code")
            suffix = L(f" (كود {code})", f" (code {code})") if code is not None else ""
            out.append(("customer", L(f"العميل: {customer['name']}{suffix}",
                                      f"Customer: {customer['name']}{suffix}"), ""))
        phone = delivery.get("phone") or customer.get("phone")
        address = delivery.get("address") or customer.get("address1")
        if phone:
            out.append(("customer", L(f"موبايل: {phone}", f"Mobile: {phone}"), ""))
        if address and (is_delivery or is_credit):
            out.append(("customer", L(f"العنوان: {address}", f"Address: {address}"), ""))

    # owner 21/11 (review h-ux 2): «نقدي» not «كاش», «بطاقة» not «فيزا» (GLOSSARY), delivery is not a payment
    method_names = ({"cash": "Cash", "card": "Card", "transfer": "Wallet", "credit": "Credit"} if rl == "en" else
                    {"cash": "نقدي", "card": "بطاقة", "transfer": "محفظة", "credit": "آجل"})
    pays = sale.get("payments") or [
        {"method": method, "amount": sale[key]}
        for key, method in (("paid_cash", "cash"), ("paid_card", "card"),
                            ("paid_transfer", "transfer"), ("on_credit", "credit"))
        if sale.get(key)
    ]
    methods = list(dict.fromkeys(method_names.get(p["method"], p["method"]) for p in pays))
    payment_type = " / ".join(methods)
    if payment_type:
        out.append(("small", L(f"الدفع: {payment_type}", f"Payment: {payment_type}"), ""))
    out.extend([("rule", "", ""), ("columns", L("الصنف", "Item"),
                                   (L("م", "#"), L("الكمية", "Qty"), L("السعر", "Price"), L("الإجمالي", "Total")))])

    lines = sale["lines"]
    view = discount_view(sale, cfg, rl)
    number = pieces = 0
    for line, prices, line_discount in view["lines"]:
        item = line["item"]
        if item.get("hide_on_receipt"):
            name = "—"
        elif cfg.get("names") == "both":
            name = " / ".join(dict.fromkeys(n for n in (item.get("name_en"), item.get("name_ar")) if n))
        else:
            name = item.get("name_ar" if cfg.get("names") == "ar" else "name_en")
        name = upper_en(name or item["name"]) + (" ✱" if item.get("no_return") else "")
        for qty, price, gross in prices:
            number += 1
            out.append(("item", name, (str(number), qty, amount(price) if price is not None else "—", amount(gross))))
        saved_prices = line.get("official_prices")
        if saved_prices:
            pieces += sum(p["qty"] for p in saved_prices)
        else:
            boxes, loose, _, _ = qty_parts(line)
            pieces += boxes + loose
        if cfg.get("show_expiry"):
            dates = sorted({a["expiry_date"] for a in line.get("allocations") or () if a.get("expiry_date")})
            if dates:      # the month the way a person reads it (owner 05/12); two lots in one month are said once
                months = dict.fromkeys(fmt_month(d) for d in dates)
                out.append(("detail", L(f"الصلاحية: {' / '.join(months)}", f"Expiry: {' / '.join(months)}"), ""))
        bp = line.get("discount_bp") or 0
        if line_discount > 0 and cfg.get("template") != "compact":
            percent = f" {amount(bp).rstrip('0').rstrip('.')}%" if bp else ""
            out.append(("detail", L(f"خصم{percent} −{amount(line_discount)}",
                                     f"Discount{percent} −{amount(line_discount)}"), ""))

    out.append(("rule", "", ""))
    if lines and cfg.get("show_item_count", True):
        kinds = {line.get("item_id") or i for i, line in enumerate(lines)}
        out.append(("small", L(f"عدد الأصناف: {len(kinds)}", f"Items: {len(kinds)}"), ""))
    if lines:
        out.append(("small", L(f"عدد القطع: {pieces}", f"Pieces: {pieces}"), ""))
    if sale.get("subtotal") is not None:
        out.append(("row", L("الإجمالي قبل الخصم", "Subtotal"), amount(view["subtotal"])))
    if view["item"] is not None:
        out.append(("row", L("خصم الأصناف", "Item discount"), amount(view["item"])))
    if view["invoice"] is not None:
        out.append(("row", L("خصم الفاتورة", "Invoice discount"), amount(view["invoice"])))
    total_discount = view["shown"]
    if sale.get("delivery_fee"):
        out.append(("row", L("رسوم التوصيل", "Delivery fee"), amount(sale["delivery_fee"])))
    rounding = sale.get("rounding") or 0
    if rounding and cfg.get("show_rounding", False):      # UX-26: hidden by default; the total is the final amount
        out.append(("row", L("التقريب", "Rounding"), ("+" if rounding > 0 else "") + amount(rounding)))
    out.extend([("rule", "", ""), ("total", L("المطلوب", "Total due"), amount(sale["total"] + rounding)),
                ("rule", "", "")])
    for p in pays:
        label = method_names.get(p["method"], p["method"])
        channel = f" · {p['channel']}" if p.get("channel") else ""
        if p["method"] == "cash" and is_delivery and delivery.get("status") not in ("delivered", "settled"):
            label = L("نقدي عند الاستلام", "Cash on delivery")
        elif p["method"] != "credit":
            label = L("مدفوع ", "Paid ") + label
        out.append(("row", label + channel, amount(p["amount"])))
    cash = sale.get("paid_cash") or 0
    if cfg.get("show_change", True) and cash and given > cash:
        out.extend([("row", L("المدفوع من العميل", "Customer paid"), amount(given)),
                    ("total", L("الباقي", "Change"), amount(given - cash))])
    if total_discount > 0:
        out.append(("center", L(f"وفّرت: {amount(total_discount)} ج", f"You saved: {amount(total_discount)} EGP"), ""))
    if is_credit:
        # Sales.get provides the invoice balances only while the account is unchanged.
        if customer.get("balance_before") is not None and customer.get("balance") is not None:
            out.extend([("row", L("الرصيد السابق", "Previous balance"), amount(customer["balance_before"])),
                        ("row", L("الرصيد الحالي", "Current balance"), amount(customer["balance"]))])

    out.append(("rule", "", ""))
    if return_days is not None and cfg.get("show_return_policy", True) and not voided:
        restricted = any(line["item"].get("no_return") for line in lines)
        out.extend(("small", part, "") for part in policy_text(return_days, restricted, rl).split(" · "))
    # the last line: the shipped sentence follows the receipt's language, the owner's own line prints as typed.
    # A record without the flag is an old one, and its footer is his (settings.footer_for holds that rule).
    from .settings import DEFAULT_FOOTER
    footer_text = cfg.get("footer") or ""
    own = cfg.get("footer_own")
    if own is None:
        own = bool(footer_text.strip()) and footer_text.strip() != DEFAULT_FOOTER
    if rl == "en":
        if own and footer_text.strip():
            out.append(("center", footer_text, ""))
    else:
        footer = footer_text.removeprefix("شكرًا لزيارتكم — ")
        if footer and footer != "شكرًا لزيارتكم":
            out.append(("center", footer, ""))
    out.extend([("barcode", str(sale["sale_no"]), ""), ("footer_codes", "", ""),
                ("center", L("شكرًا لزيارتكم", "Thank you for your visit"), "")])
    return out
