"""One clock for a test module whose tests assume a single day, even when the run crosses midnight.

Several test modules read "today" once, at import (`D = local_today().isoformat()`, `T = local_today()`,
or `T`/`TODAY` imported from another test module), and the program reads it again while the tests run.
A suite that starts before midnight and finishes after it then asks a report for yesterday while the
sales were filed under today: on CI (PR 849, 23:57 -> 00:25 Cairo) 37 date tests failed, and the same
tests passed on the re-run at 00:28.

`load_tests = pinned_day(D)` keeps the pharmacy's clock on the day the module was imported, for that
module's tests only. It shifts whole days only, so the time of day and the order of timestamps are
untouched, and it changes nothing at all unless the run has crossed midnight.
"""
from __future__ import annotations

import unittest
from datetime import date, datetime as _datetime, timedelta

from app.core import accounts, clock


class _Shifted(_datetime):
    """`datetime.now()` that always lands on the pinned day (whole-day shift, nothing else)."""

    _day: date | None = None

    @classmethod
    def now(cls, tz=None):
        real = _datetime.now(tz)
        shift = (_datetime.now(clock.pharmacy_tz()).date() - cls._day).days
        return real - timedelta(days=shift) if shift else real


def _install(day: date):
    """Point both clocks the program reads "today" from at `day`; return what to put back."""
    saved = (clock.datetime, accounts.datetime)
    _Shifted._day = day
    clock.datetime = _Shifted          # local_today(), local_day_bounds(), local_date_of()
    accounts.datetime = _Shifted       # utcnow(): every stored timestamp (sales, movements, audit)
    return saved


def _restore(saved) -> None:
    clock.datetime, accounts.datetime = saved


class _PinnedSuite(unittest.TestSuite):
    """A module's suite, run with the clock pinned."""

    def __init__(self, suite: unittest.TestSuite, day: date):
        super().__init__([suite])
        self._day = day

    def run(self, result, debug=False):
        saved = _install(self._day)
        try:
            return super().run(result, debug)
        finally:
            _restore(saved)


def pinned_day(day) -> "callable":
    """`load_tests = pinned_day(T)`: pin the clock to the day this module's tests were written around.

    `day` is the module's own "today": a date, a datetime or an ISO string."""
    if isinstance(day, _datetime):
        day = day.date()
    elif isinstance(day, str):
        day = date.fromisoformat(day)

    def load_tests(loader, tests, pattern):        # unittest's hook: replaces the module's suite
        return _PinnedSuite(tests, day)

    return load_tests
