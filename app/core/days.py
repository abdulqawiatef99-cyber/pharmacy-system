"""One reader for a day that arrives from a screen: the day/month/year field's own ISO, or the text a person typed.

The field hands over its own ISO when it holds a real day, and the text when it cannot read what was typed, so the
day-first reading of typed text lives here and nowhere else. The dialect itself is `parse_expiry`'s
(app/purchasing/model.py): "01/11/2026" is 1 November, "11/2026" is a month and not a day, Arabic-Indic digits are
digits. Owner 05/12/2026: what is stored is ISO, what he reads and types is day/month/year.
"""
from __future__ import annotations

from .errors import ValidationFailed

BAD_DAY = "تاريخ غير صحيح — اكتبه يوم/شهر/سنة، مثال 26/11/2026"


def read_day(v, message: str = BAD_DAY) -> str | None:
    """The day as ISO, or None when nothing was given. A day that cannot be read is refused with `message`."""
    from ..purchasing.model import parse_date
    if v is None or str(v).strip() == "":
        return None
    iso = parse_date(str(v).strip())
    if not iso:
        raise ValidationFailed(message)
    return iso


def read_day_required(v, message: str = BAD_DAY, required_message: str | None = None) -> str:
    """The day as ISO. Nothing given is refused as missing (`required_message`), unreadable text as `message`."""
    if v is None or str(v).strip() == "":
        raise ValidationFailed(required_message or message)
    return read_day(v, message)
