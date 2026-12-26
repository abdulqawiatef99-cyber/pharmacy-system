"""Extraction result model + robust value parsers shared by all importers.

Every extracted field carries a *source* so the UI can tell the pharmacist
where a value came from (spec §6):
  read     - read directly from the document
  inferred - computed/derived by the system (e.g. net price from public price
             and discount) or produced by an AI model
  db       - taken from the pharmacy database
  user     - typed or confirmed by a person
and a confidence in [0, 1].
"""
from __future__ import annotations

import calendar
import re
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

_AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹٫٬٪", "01234567890123456789.,%")

LINE_FIELDS = ("raw_name", "raw_code", "raw_barcode", "qty", "bonus_qty", "public_price",
               "discount_pct", "unit_net_price", "tax_amount", "line_total", "batch_no",
               "expiry_date")


@dataclass
class ExtractedLine:
    raw_name: str
    raw_code: str | None = None
    raw_barcode: str | None = None
    qty: int | None = None
    bonus_qty: int | None = None
    public_price: Decimal | None = None     # EGP per pack
    discount_pct: Decimal | None = None     # 12.5 means 12.5 %
    unit_net_price: Decimal | None = None   # EGP per pack after discount
    tax_amount: Decimal | None = None       # EGP for the line
    line_total: Decimal | None = None       # EGP
    batch_no: str | None = None
    expiry_date: str | None = None          # ISO date
    expiry_precision: str | None = None
    sources: dict = field(default_factory=dict)
    confidence: dict = field(default_factory=dict)

    def paper_total(self) -> int | None:
        """What a line with no total of its own comes to by its figures as they are written, in piasters, rounded once. None where the program keeps
        those figures whole, and works it out itself. A box is kept to the piaster and a discount to the hundredth of one per cent: 10.005 a box, kept
        as 10.01, made ten thousand boxes fifty pounds dearer. A total that stands there and could not be read is no total to put in place: a person says it."""
        if self.line_total is not None or "line_total" in self.confidence or not self.qty or self.qty <= 0:
            return None
        if self.unit_net_price is not None:
            return None if (self.unit_net_price * 100) % 1 == 0 else to_piasters(self.unit_net_price * self.qty)
        if self.public_price is None or self.discount_pct is None or (self.public_price * 100) % 1 == 0 and (self.discount_pct * 100) % 1 == 0:
            return None
        return to_piasters(self.public_price * self.qty * (100 - self.discount_pct) / 100)


@dataclass
class ExtractedInvoice:
    method: str                              # structured | pdf_text | ai_vision
    supplier_name: str | None = None
    invoice_no: str | None = None
    invoice_date: str | None = None
    declared_total: Decimal | None = None
    extra_discount: Decimal | None = None
    extra_tax: Decimal | None = None
    lines: list[ExtractedLine] = field(default_factory=list)
    model: str | None = None
    warnings: list[str] = field(default_factory=list)
    usage: dict = field(default_factory=dict)     # provider tokens/cost, for real cost tracking
    header_texts: list[str] = field(default_factory=list)   # text above the table (letterhead)
    header_sources: dict = field(default_factory=dict)
    header_confidence: dict = field(default_factory=dict)
    titles_only: bool = False                     # the titles of a table, and not one filled cell under them

    def nothing_read(self) -> bool:
        """No line, no table (its titles were not found, or nothing is written under them), and nothing of the head: number,
        day, supplier, total. Rows that were not understood are something: a person reads them."""
        return not self.lines and ("header_not_found" in self.warnings or self.titles_only) and all(
            v is None for v in (self.supplier_name, self.invoice_no, self.invoice_date, self.declared_total))

    def to_json(self) -> dict:
        def conv(v):
            if isinstance(v, Decimal):
                return str(v)
            if isinstance(v, dict):
                return {k: conv(x) for k, x in v.items()}
            if isinstance(v, list):
                return [conv(x) for x in v]
            return v
        return conv(asdict(self))


# ------------------------------------------------------------------ parsers
_CURRENCY = re.compile(r"(ج\.?\s?م\.?|جنيه|egp|l\.?e\.?|le)", re.I)


def _clean_num(v) -> str | None:
    if v is None:
        return None
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float, Decimal)):
        return str(v)
    s = str(v).translate(_AR_DIGITS).strip()
    s = _CURRENCY.sub("", s).replace(" ", "").replace("\u00a0", "")
    if not s or s in "-.,":
        return None
    if re.search(r"[^\d.,\-%]", s):
        return None          # letters mixed in (e.g. '1O', '12a'): unreadable, never guess
    s = s.replace("%", "")
    if "," in s and "." in s:
        s = s.replace(",", "")                          # 1,234.50
    elif "," in s:
        head, _, tail = s.rpartition(",")
        s = s.replace(",", "") if len(tail) == 3 else head.replace(",", "") + "." + tail
    return s


def parse_decimal(v) -> Decimal | None:
    s = _clean_num(v)
    if s is None:
        return None
    try:
        d = Decimal(s)
    except InvalidOperation:
        return None
    return d if d.is_finite() else None


def parse_int(v) -> int | None:
    d = parse_decimal(v)
    if d is None:
        return None
    if d != d.to_integral_value():
        return None          # 2.5 boxes is not a valid pack quantity: leave for review
    return int(d)


_QTY_BONUS = re.compile(r"^\s*(\d{1,5})\s*\+\s*(\d{1,5})\s*$")


def parse_qty_bonus(v) -> tuple[int, int] | None:
    """Egyptian invoices often print quantity and bonus together: '10+2'."""
    if v is None or isinstance(v, (int, float)):
        return None
    m = _QTY_BONUS.match(str(v).translate(_AR_DIGITS))
    return (int(m.group(1)), int(m.group(2))) if m else None


def parse_percent(v) -> Decimal | None:
    """'12%' -> 12, '12.5' -> 12.5. Fractions like 0.12 are NOT guessed here;
    the caller decides at column level (see normalize_percent_column)."""
    d = parse_decimal(v)
    if d is None or d < 0 or d > 100:
        return None
    return d


class PercentCell(float):
    """A number that its Excel cell shows as a per cent: 0.25 that the person reads as 25%."""


# in a line's field_sources beside its fields' marks: the small discount as its file writes it («0.25»), when nothing in the
# file says whether it is 25% or a quarter of one per cent. It is read as 25%, and the invoice waits for a person's word
DISCOUNT_UNSAID = "discount_unsaid"


def normalize_percent_column(values: list[Decimal | None], *, sure: bool = False) -> tuple[list[Decimal | None], bool]:
    """If every non-empty value in a discount column is <= 1, the sheet stores
    fractions (0.12) -> convert to percent. Returns (values, converted).
    A column of nothing but ones is 1%, as written: read as fractions the whole invoice was free (#284). Unless the sheet
    says that it writes fractions (`sure`): a 1 beside a total of nothing, or beside a cell that is shown as a per cent."""
    present = [v for v in values if v is not None]
    if all(v <= 1 for v in present) and any(0 < v < 1 or v == 1 and sure for v in present):
        return [v * 100 if v is not None else None for v in values], True
    return values, False


def to_piasters(d: Decimal | None) -> int | None:
    if d is None:
        return None
    return int((d * 100).quantize(Decimal("1"), ROUND_HALF_UP))


def pct_to_bp(d: Decimal | None) -> int | None:
    if d is None:
        return None
    return int((d * 100).quantize(Decimal("1"), ROUND_HALF_UP))


_MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_abbr) if m}
_MONTHS.update({m.lower(): i for i, m in enumerate(calendar.month_name) if m})


def _year(y: int) -> int:
    return 2000 + y if y < 100 else y


def _month_end(y: int, m: int) -> str:
    return date(y, m, calendar.monthrange(y, m)[1]).isoformat()


def parse_expiry(v, compact: bool = False) -> tuple[str | None, str | None]:
    """Returns (iso_date, precision). Accepts '05/2027', '5-27', '2027-05',
    '31/05/2027', 'MAY-27', 'May 2027', Excel serials and datetime objects.
    Ambiguous or invalid input returns (None, None) — never a guess."""
    if v is None or v == "":
        return None, None
    if isinstance(v, datetime):
        v = v.date()
    if isinstance(v, date):
        return v.isoformat(), "day"
    if isinstance(v, (int, float)) and 20000 < float(v) < 80000:   # Excel serial
        d = date(1899, 12, 30) + timedelta(days=int(v))
        return d.isoformat(), "day"
    s = str(v).translate(_AR_DIGITS).strip().lower()
    s = re.sub(r"^(exp|expiry|ex|صلاحيه|صلاحية|ينتهي)[\s.:]*", "", s)
    try:
        # U2-2 fast entry typed by a person (1128, 112028); never for an imported cell, where 4 or 6 digits may be
        # anything (DDMMYY, a batch number): there it is no date, not a guess
        m = re.fullmatch(r"(\d{2})(\d{2}|\d{4})", s) if compact else None
        if m and len(m.group(2)) == 4 and not 2000 <= int(m.group(2)) <= 2099:
            return None, None
        if m:
            mm, yy = int(m.group(1)), _year(int(m.group(2)))
            return (_month_end(yy, mm), "month") if 1 <= mm <= 12 else (None, None)
        m = re.fullmatch(r"(\d{1,2})\s*[/\-.]\s*(\d{2}|\d{4})", s)              # MM/YY(YY)
        if m:
            mm, yy = int(m.group(1)), _year(int(m.group(2)))
            if 1 <= mm <= 12:
                return _month_end(yy, mm), "month"
            return None, None
        m = re.fullmatch(r"(\d{4})\s*[/\-.]\s*(\d{1,2})", s)                   # YYYY-MM
        if m:
            yy, mm = int(m.group(1)), int(m.group(2))
            return (_month_end(yy, mm), "month") if 1 <= mm <= 12 else (None, None)
        m = re.fullmatch(r"(\d{1,2})\s*[/\-.]\s*(\d{1,2})\s*[/\-.]\s*(\d{2}|\d{4})", s)  # DD/MM/YYYY
        if m:
            dd, mm, yy = int(m.group(1)), int(m.group(2)), _year(int(m.group(3)))
            return date(yy, mm, dd).isoformat(), "day"
        m = re.fullmatch(r"(\d{4})\s*[/\-.]\s*(\d{1,2})\s*[/\-.]\s*(\d{1,2})", s)   # YYYY-MM-DD
        if m:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat(), "day"
        m = re.fullmatch(r"([a-z]{3,9})\s*[/\-. ]\s*(\d{2}|\d{4})", s)          # MAY-27
        if m and m.group(1) in _MONTHS:
            return _month_end(_year(int(m.group(2))), _MONTHS[m.group(1)]), "month"
    except ValueError:
        return None, None
    return None, None


def printed_month(iso: str | None, precision: str | None) -> tuple[str | None, str | None]:
    """A date a FILE gave (the old program's, a supplier's, an Excel cell that shows «Jan-27»): boxes print a month, and a file
    keeps that month as its first day. 2027-01-01 there is a box good until 31/01/2027, as when a person types 01/2027.
    A full date a person typed from the box is not asked here: some boxes do print a day."""
    if iso and precision == "day" and iso.endswith("-01"):
        return _month_end(int(iso[:4]), int(iso[5:7])), "month"
    return iso, precision


def parse_file_expiry(v) -> tuple[str | None, str | None]:
    """parse_expiry() for a value read from a file."""
    return printed_month(*parse_expiry(v))


def parse_date(v) -> str | None:
    if v is None or v == "":
        return None
    if isinstance(v, datetime):
        return v.date().isoformat()
    if isinstance(v, date):
        return v.isoformat()
    iso, precision = parse_expiry(v)
    return iso if precision == "day" else None
