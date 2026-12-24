"""The pharmacy's clock: one day, Africa/Cairo, whatever the PC's timezone is.

Every "today", every day boundary and every date read from a stored timestamp goes through this module, so a PC
set to another timezone cannot make "today" mean two different days on the same screen. Timestamps stay UTC.

Windows ships no IANA time-zone database and tzdata is not in requirements.txt, so the module must still work
when the name cannot be resolved: it falls back to the machine's own zone worked out per moment (astimezone),
which keeps each day's daylight-saving hour right instead of freezing one offset taken at import time.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone

try:
    from zoneinfo import ZoneInfo
    PHARMACY_TZ = ZoneInfo("Africa/Cairo")
except Exception:                     # no tzdata: the machine's own zone, per moment (see the docstring)
    PHARMACY_TZ = None

STAMP = "%Y-%m-%dT%H:%M:%S.%fZ"


def pharmacy_tz():
    """Cairo when this machine can name it, None when it cannot (None = the machine's own zone)."""
    return PHARMACY_TZ


def local_today() -> date:
    """The pharmacy's today."""
    tz = pharmacy_tz()
    return datetime.now(tz).date() if tz else datetime.now().astimezone().date()


def months_ahead(month: str) -> int:
    """How many months after this one is `YYYY-MM` (negative: before it). A far month is a slip of the finger: money
    booked on it is never seen again."""
    today = local_today()
    return (int(month[:4]) - today.year) * 12 + int(month[5:7]) - today.month


def local_day_bounds(day: date) -> tuple[str, str]:
    """UTC ISO bounds of a calendar day in the pharmacy's timezone, whatever the PC is set to."""
    tz = pharmacy_tz()
    try:
        if tz is None:
            start = datetime.combine(day, time.min).astimezone().astimezone(timezone.utc)
            end = datetime.combine(day + timedelta(days=1), time.min).astimezone().astimezone(timezone.utc)
        else:
            start = datetime.combine(day, time.min, tzinfo=tz).astimezone(timezone.utc)
            end = datetime.combine(day + timedelta(days=1), time.min, tzinfo=tz).astimezone(timezone.utc)
    except OSError as far:           # Windows knows no hour after the year 3000 and says so in its own way: a day out of range, as anywhere else
        raise OverflowError(f"day out of range: {day}") from far
    return start.strftime(STAMP), end.strftime(STAMP)


def same_time_on(day: date) -> str:
    """This very time of the pharmacy's clock on another day, as the tables write a moment. Whole days taken off in UTC are an hour
    off it over a change of the hour."""
    tz = pharmacy_tz()
    at = datetime.combine(day, (datetime.now(tz) if tz else datetime.now()).time(), tzinfo=tz)          # with no zone by name: the machine's own, of that day
    return at.astimezone(timezone.utc).strftime(STAMP)[:23] + "Z"


def local_month_sql(column: str, first: str, last: str) -> tuple[str, list[str], str, str]:
    """To count stored moments by the pharmacy's months, from `first` to `last` ("YYYY-MM"): the SQL that says which month
    the column's moment is in, its parameters, and the UTC moments where the first month begins and the last one ends."""
    y, m, edges = int(first[:4]), int(first[5:7]), []
    while not edges or f"{y:04d}-{m:02d}" <= last:
        edges.append((local_day_bounds(date(y, m, 1))[0], f"{y:04d}-{m:02d}"))
        y, m = y + m // 12, m % 12 + 1
    case = "CASE" + f" WHEN {column} >= ? THEN ?" * len(edges) + " END"                     # the newest month is asked first
    return case, [v for edge in reversed(edges) for v in edge], edges[0][0], local_day_bounds(date(y, m, 1))[0]


def local_date_of(utc_iso: str) -> date:
    """The pharmacy's date of a stored UTC timestamp."""
    return datetime.strptime(utc_iso, STAMP).replace(tzinfo=timezone.utc).astimezone(pharmacy_tz()).date()


def local_day_text(utc_iso: str | None) -> str:
    """The same day as text, for a list or a sort: from midnight to two or three in the morning the day in UTC is still the
    one before. A text that is no stored moment keeps its own first ten characters. The database knows it as pharmacy_day()."""
    try:
        return local_date_of(utc_iso).isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        return str(utc_iso or "")[:10]


def paper_day_sql(written: str, moment: str) -> str:
    """SQL for the day of a paper, one definition for every screen: the date written on it, else the pharmacy's day of that
    stored moment (when it was approved, or entered)."""
    return f"coalesce(nullif({written}, ''), pharmacy_day({moment}))"
