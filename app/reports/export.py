"""Any table on screen -> a real Excel file (right-to-left, header row, money as numbers).
The screen sends what it already shows; nothing new is read from the database, so an export
can never reveal more than the person is allowed to see."""
from __future__ import annotations

import io
import re
from datetime import datetime

from ..core.accounts import parse_iso
from ..core.errors import ValidationFailed

try:                                  # the pharmacy's own clock, not the machine's
    from zoneinfo import ZoneInfo
    _CAIRO = ZoneInfo("Africa/Cairo")
except Exception:                     # no time-zone database on this machine
    _CAIRO = None

TYPES = ("text", "money", "int", "num", "date", "moment")
_STORED = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z")     # a moment as the database keeps it, two hours behind Cairo
MAX_ROWS = 50_000
MAX_SHEETS = 8


def _moment(cell, v) -> None:
    """A recorded moment on the pharmacy's clock, year first and on a fixed 24-hour clock (owner 05/12): the column
    is read and sorted in Excel, and a 12-hour «6:05 م» would not sort inside the same day. The screens and the
    receipt follow the 12/24 setting; this column does not, on purpose."""
    if v in (None, ""):
        return
    try:
        try:
            dt = parse_iso(str(v))
        except ValueError:
            dt = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        dt = dt.astimezone(_CAIRO) if _CAIRO else dt.astimezone()
    except (TypeError, ValueError):
        _text(cell, v)
        return
    _text(cell, dt.strftime("%Y-%m-%d %H:%M"))


def _text(cell, v) -> None:
    """Always plain text: a name like "=HYPERLINK(...)" must never become an Excel formula."""
    cell.value = str(v)[:500]
    cell.data_type = "s"


def _sheet_name(n: str, used: set[str]) -> str:
    n = re.sub(r"[\[\]:*?/\\]", " ", str(n or "Sheet")).strip()[:28] or "Sheet"
    base, i = n, 2
    while n in used:
        n, i = f"{base} {i}", i + 1
    used.add(n)
    return n


def xlsx(spec: dict) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    sheets = spec.get("sheets")
    if not isinstance(sheets, list) or not 1 <= len(sheets) <= MAX_SHEETS:
        raise ValidationFailed("لا يوجد جدول للتصدير")
    wb = Workbook()
    wb.properties.creator = None                      # no author, instead of the library's name as one
    wb.remove(wb.active)
    used: set[str] = set()
    room = Alignment(horizontal="right", indent=1)    # a figure never touches the words of the column on its right
    for sh in sheets:
        cols, rows = sh.get("columns") or [], sh.get("rows") or []
        if not cols or len(rows) > MAX_ROWS:
            raise ValidationFailed("الجدول فارغ أو كبير جدًا")
        cols = [{"label": str(c.get("label", ""))[:80], "type": c.get("type") if c.get("type") in TYPES else "text",
                 **({"format": str(c["format"])[:40]} if c.get("format") else {})} for c in cols]
        ws = wb.create_sheet(_sheet_name(sh.get("name"), used))
        ws.sheet_view.rightToLeft = bool(sh.get("rtl", True))     # an English sheet reads left to right
        r0 = 1
        for line in (spec.get("title"), spec.get("subtitle")):
            if line:
                c0 = ws.cell(r0, 1)
                _text(c0, str(line)[:200])
                c0.font = Font(bold=r0 == 1, size=13 if r0 == 1 else 10)
                r0 += 1
        if r0 > 1:
            r0 += 1
        for j, c in enumerate(cols, 1):
            cell = ws.cell(r0, j)
            _text(cell, c["label"])
            cell.font = Font(bold=True)
            cell.fill = PatternFill("solid", fgColor="E8E6DF")
            cell.alignment = Alignment(horizontal="center")
        widths = [len(c["label"]) + 2 for c in cols]
        for i, row in enumerate(rows, r0 + 1):
            if not isinstance(row, list):
                raise ValidationFailed("صف غير صحيح")
            for j, c in enumerate(cols, 1):
                v = row[j - 1] if j - 1 < len(row) else None
                if v in (None, ""):
                    continue
                cell = ws.cell(i, j)
                t = c["type"]
                try:
                    if t == "money":
                        cell.value, cell.number_format = round(int(v) / 100, 2), "#,##0.00"
                    elif t == "int":
                        cell.value, cell.number_format = int(v), "#,##0"
                    elif t == "num":
                        cell.value = float(v)
                    elif t == "moment" or (t == "text" and _STORED.fullmatch(str(v))):      # nor under a column of words
                        _moment(cell, v)
                    elif t == "date" and re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(v)):
                        # a real date cell (sorting and filters keep working) shown day/month/year (owner 05/12), or in
                        # the shape the sheet asks for (an English sheet writes 07 Dec 2026: 07/12 reads as 12 July)
                        cell.value, cell.number_format = (datetime.strptime(str(v), "%Y-%m-%d").date(),
                                                          c.get("format") or "dd/mm/yyyy")
                    else:
                        _text(cell, v)
                except (TypeError, ValueError):
                    _text(cell, v)
                figure = isinstance(cell.value, (int, float))
                if figure:
                    cell.alignment = room
                widths[j - 1] = max(widths[j - 1], min(60, len(str(v)) + (5 if figure else 2)))
        if sh.get("total"):
            tr = r0 + len(rows) + 1
            for j, v in enumerate(sh["total"], 1):
                if v in (None, ""):
                    continue
                cell = ws.cell(tr, j)
                if cols[j - 1]["type"] == "money" and isinstance(v, int):
                    cell.value, cell.number_format = round(v / 100, 2), "#,##0.00"
                elif isinstance(v, (int, float)):
                    cell.value = v
                else:
                    _text(cell, v)
                if isinstance(cell.value, (int, float)):
                    cell.alignment = room
                cell.font = Font(bold=True)
        for j, w in enumerate(widths, 1):
            ws.column_dimensions[get_column_letter(j)].width = w
        ws.freeze_panes = ws.cell(r0 + 1, 1)
    from ..core.xlsx_safe import as_text
    as_text(wb)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
