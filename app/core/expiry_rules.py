"""How far ahead an expiry date may be (review 14/12/2026, F5; OWNER_RULES section 7: the impossible is refused,
the unusual passes only with a confirmation and a written reason).

A typing slip gives a far date that then never enters any near-expiry list: `0562` meant 05/26 and was stored as
05/2062. Two limits, the same at every door where a date is typed (purchase line, stocktake's new lot, a found
lot at the hand adjustment, a corrected lot):
- more than EXPIRY_MAX_YEARS ahead: no product has it, refused;
- more than EXPIRY_UNUSUAL_YEARS ahead: rare, asks for a written reason.
"""
from __future__ import annotations

from datetime import date

EXPIRY_UNUSUAL_YEARS = 5
EXPIRY_MAX_YEARS = 10
TOO_FAR_MESSAGE = (f"تاريخ الصلاحية بعد أكتر من {EXPIRY_MAX_YEARS} سنين ومش مقبول."
                   " راجع التاريخ (ممكن يكون فيه غلطة كتابة)")
UNUSUAL_MESSAGE = f"تاريخ الصلاحية بعد أكتر من {EXPIRY_UNUSUAL_YEARS} سنين. راجع التاريخ واكتب سبب قبوله"
EXPIRED_STOCK_REASON = "التشغيلة منتهية الصلاحية. لو موجودة فعلا على الرف، اكتب سبب واضح لتسجيلها"


def is_expired(expiry_iso: str | None, today: date) -> bool:
    """A recorded ISO expiry is valid through that day, as in purchasing and selling."""
    return bool(expiry_iso and expiry_iso < today.isoformat())


def _years_after(today: date, years: int) -> tuple[int, int, int]:
    return (today.year + years, today.month, today.day)


def expiry_reach(expiry_iso: str | None, today: date) -> str | None:
    """None for a plausible date, "unusual" above 5 years ahead, "too_far" above 10. An empty or unreadable
    date is not this rule's business (None)."""
    if not expiry_iso:
        return None
    try:
        d = date.fromisoformat(expiry_iso)
    except (TypeError, ValueError):
        return None
    key = (d.year, d.month, d.day)
    if key > _years_after(today, EXPIRY_MAX_YEARS):
        return "too_far"
    if key > _years_after(today, EXPIRY_UNUSUAL_YEARS):
        return "unusual"
    return None
