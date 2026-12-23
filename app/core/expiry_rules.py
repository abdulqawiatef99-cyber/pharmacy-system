"""How far ahead an expiry date may be (review 14/12/2026, F5; OWNER_RULES section 7: the impossible is refused,
the unusual passes only with a confirmation and a written reason).

A typing slip gives a far date that then never enters any near-expiry list: `0562` meant 05/26 and was stored as
05/2062. Two limits, the same at every door where a date is typed (purchase line, stocktake's new lot, a found
lot at the hand adjustment, a corrected lot):
- more than EXPIRY_MAX_YEARS ahead: no product has it, refused;
- more than EXPIRY_UNUSUAL_YEARS ahead: rare, asks for a written reason.
"""
from __future__ import annotations

from datetime import date, timedelta

EXPIRY_UNUSUAL_YEARS = 5
EXPIRY_MAX_YEARS = 10
TOO_FAR_MESSAGE = (f"تاريخ الصلاحية بعد أكتر من {EXPIRY_MAX_YEARS} سنين ومش مقبول."
                   " راجع التاريخ (ممكن يكون فيه غلطة كتابة)")
UNUSUAL_MESSAGE = f"تاريخ الصلاحية بعد أكتر من {EXPIRY_UNUSUAL_YEARS} سنين. راجع التاريخ واكتب سبب قبوله"
EXPIRED_STOCK_REASON = "التشغيلة منتهية الصلاحية. لو موجودة فعلا على الرف، اكتب سبب واضح لتسجيلها"


def is_expired(expiry_iso: str | None, today: date) -> bool:
    """A recorded ISO expiry is valid through that day, as in purchasing and selling."""
    return bool(expiry_iso and expiry_iso < today.isoformat())


# ------------------------------------------------------------------ a box that shows a month and no day
# «العلبة المكتوب عليها شهر بس» (owner 23/12/2026): sold to the last day of its month, which is what the date means and how it is
# stored; or, by his switch, treated as expired from the first of that month, because most customers read it so. A box
# with a day keeps its day either way. The stored date never changes with the switch: only the last day it may be sold does.
MONTH_ONLY_KEY = "expiry_month_only"        # org_settings: "first" = from the first of the month; anything else = to its end


def last_day_sql(b: str = "b") -> str:
    """SQL of the last day a lot may be sold (NULL with no date), for every question that asks whether it is past its date.
    No parameter: the switch is read by the lot's own pharmacy."""
    return (f"(CASE WHEN {b}.expiry_precision='month' AND {b}.org_id IN (SELECT mo.org_id FROM org_settings mo"      # asked once, not for each lot
            f" WHERE mo.key='{MONTH_ONLY_KEY}' AND mo.value='first') THEN date({b}.expiry_date,'start of month','-1 day')"
            f" ELSE {b}.expiry_date END)")


LAST_DAY = last_day_sql()


def month_stops_first(db, org_id: str) -> bool:
    r = db.one("SELECT value FROM org_settings WHERE org_id=? AND key=?", (org_id, MONTH_ONLY_KEY))
    return bool(r) and r["value"] == "first"


def last_day(lot, stops_first: bool) -> str | None:
    """The same as LAST_DAY, for a lot already read (its `expiry_date` and `expiry_precision`)."""
    day = lot["expiry_date"]
    if day and stops_first and lot["expiry_precision"] == "month":
        return (date.fromisoformat(day).replace(day=1) - timedelta(days=1)).isoformat()
    return day


def set_month_only(db, ctx, stops_first) -> dict:
    from . import audit
    from .errors import Forbidden, ValidationFailed
    ctx.require("settings.manage")
    if not ctx.is_owner:
        raise Forbidden("«العلبة المكتوب عليها شهر بس» يحددها المالك فقط", code="owner_only")
    if not isinstance(stops_first, bool):
        raise ValidationFailed("اختر: تتباع لآخر الشهر، أو تقف من أوله", code="switch_invalid")
    with db.transaction():
        before = month_stops_first(db, ctx.org_id)
        db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?,?,?) ON CONFLICT(org_id, key)"
                   " DO UPDATE SET value=excluded.value", (ctx.org_id, MONTH_ONLY_KEY, "first" if stops_first else "last"))
        audit.record(db, ctx, "settings.expiry_month_only", "organization", ctx.org_id,
                     before={"stops_first": before}, after={"stops_first": stops_first})
    return month_only_setting(db, ctx.org_id)


def month_only_setting(db, org_id: str) -> dict:
    return {"stops_first": month_stops_first(db, org_id)}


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
