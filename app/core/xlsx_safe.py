"""Spreadsheet formula injection guard (#139).

openpyxl stores any string that starts with "=" as a live formula, and Excel treats text typed or
pasted with = + - @ (or a leading tab / carriage return) as the start of one. Item and supplier names
can come from supplier or E-Stock files, so every exported workbook passes through ``as_text`` right
before it is saved: each such string cell is written as plain text, never as a formula.
"""
from __future__ import annotations

TRIGGERS = ("=", "+", "-", "@", "\t", "\r")


def as_text(wb) -> None:
    if getattr(wb, "write_only", False):
        # its rows are gone to the file and cannot be walked: each must have been written through text_row
        for ws in wb.worksheets:
            if not getattr(ws, "_rows_as_text", False):
                raise ValueError(f"write_only sheet {ws.title!r} not written through text_row")
        return
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for cell in row:
                v = cell.value
                if isinstance(v, str) and (cell.data_type == "f" or v.startswith(TRIGGERS)):
                    cell.data_type = "s"


def text_row(ws, values: list) -> list:
    """The same guard for a write_only sheet, which cannot be walked after it is written: a row for
    ``ws.append`` where each such string is a cell already marked as plain text."""
    from openpyxl.cell import WriteOnlyCell
    ws._rows_as_text = True
    out = []
    for v in values:
        if isinstance(v, str) and v.startswith(TRIGGERS):
            v = WriteOnlyCell(ws, value=v)
            v.data_type = "s"
        out.append(v)
    return out
