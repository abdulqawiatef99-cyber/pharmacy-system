"""One clock: the pharmacy's day is Africa/Cairo, written down, and the time is shown in Latin digits.

Measured on 45b2034d: local_day_bounds() and local_today() (app/sales/service.py:125-142) took their timezone from
whatever Windows the PC ran, while the browser asked for Africa/Cairo by name (app/web/app.js:1939). A PC set to
another timezone gave "today" two meanings on one screen. And the time was formatted with `ar-EG`, so it read
«١٠:٠٦ ص» while every amount beside it read «1,234.56».
Display and day-selection only: no amount is computed differently."""
import io
import os
import shutil
import subprocess
import time as time_mod
import unittest
from datetime import date, datetime
from zoneinfo import ZoneInfo

from app.sales import service as svc
from app.sales.service import PHARMACY_TZ, _local_date, local_day_bounds, local_today

APP_JS = os.path.join(os.path.dirname(__file__), "..", "app", "web", "app.js")
NODE = shutil.which("node")
CAIRO = ZoneInfo("Africa/Cairo")


class TzCase(unittest.TestCase):
    """Runs with a chosen TZ and always puts the machine's own back."""

    def with_tz(self, tz, fn):
        old = os.environ.get("TZ")
        try:
            if tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = tz
            time_mod.tzset()
            return fn()
        finally:
            if old is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old
            time_mod.tzset()


class TestTheDayIsCairoWhateverThePcSays(TzCase):
    def test_the_bounds_do_not_move_with_the_pc(self):
        day = date(2026, 11, 1)
        seen = {self.with_tz(tz, lambda: local_day_bounds(day))
                for tz in (None, "UTC", "Africa/Cairo", "America/New_York", "Asia/Tokyo", "Europe/London")}
        self.assertEqual(len(seen), 1, seen)

    def test_today_does_not_move_with_the_pc(self):
        seen = {self.with_tz(tz, local_today) for tz in (None, "UTC", "America/New_York", "Asia/Tokyo")}
        self.assertEqual(len(seen), 1, seen)

    def test_the_bounds_are_midnight_to_midnight_in_cairo(self):
        for day in (date(2026, 11, 1), date(2026, 7, 1)):        # winter and summer: DST is Cairo's, not the PC's
            lo, hi = local_day_bounds(day)
            start = datetime.strptime(lo, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=ZoneInfo("UTC")).astimezone(CAIRO)
            end = datetime.strptime(hi, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=ZoneInfo("UTC")).astimezone(CAIRO)
            self.assertEqual((start.date(), start.hour, start.minute), (day, 0, 0))
            self.assertEqual((end.hour, end.minute), (0, 0))
            self.assertEqual((end.date() - start.date()).days, 1)

    def test_summer_and_winter_differ_by_the_dst_hour(self):
        winter = local_day_bounds(date(2026, 11, 1))[0]          # UTC+2
        summer = local_day_bounds(date(2026, 7, 1))[0]           # UTC+3
        self.assertEqual((winter, summer), ("2026-10-31T22:00:00.000000Z", "2026-06-30T21:00:00.000000Z"))

    def test_the_timezone_is_the_one_the_rest_of_the_program_uses(self):
        self.assertEqual(str(PHARMACY_TZ), "Africa/Cairo")

    def test_a_sale_at_cairo_midnight_belongs_to_the_new_day(self):
        # 22:30 UTC on 1 November is 00:30 on 2 November in Cairo: the sale is the 2nd's, not the 1st's
        self.assertEqual(self.with_tz("UTC", lambda: _local_date("2026-11-01T22:30:00.000000Z")), date(2026, 11, 2))
        self.assertEqual(self.with_tz("America/New_York", lambda: _local_date("2026-11-01T22:30:00.000000Z")),
                         date(2026, 11, 2))

    def test_today_is_cairos_today(self):
        self.assertEqual(local_today(), self.with_tz("UTC", lambda: datetime.now(CAIRO).date()))


class TestAMachineWithNoTimeZoneDatabase(TzCase):
    """Windows ships no IANA database and tzdata is not in requirements.txt (checked: no line mentions it), so the
    program has to open on a PC that cannot name Africa/Cairo - the same care app/reports/export.py:13-17 takes."""

    def test_the_program_still_opens_and_the_day_still_works(self):
        old = svc.PHARMACY_TZ
        try:
            svc.PHARMACY_TZ = None                     # what a Windows PC without tzdata sees
            self.assertIsNone(svc._tz())               # None = the machine's own zone, per moment
            lo, hi = svc.local_day_bounds(date(2026, 11, 1))
            self.assertLess(lo, hi)
            self.assertIsInstance(svc.local_today(), date)
            self.assertEqual(svc._local_date("2026-11-01T12:00:00.000000Z"), date(2026, 11, 1))
        finally:
            svc.PHARMACY_TZ = old

    def test_the_fallback_is_the_machine_clock(self):
        old = svc.PHARMACY_TZ
        try:
            svc.PHARMACY_TZ = None
            self.assertEqual(self.with_tz("UTC", lambda: svc.local_day_bounds(date(2026, 11, 1))),
                             ("2026-11-01T00:00:00.000000Z", "2026-11-02T00:00:00.000000Z"))
        finally:
            svc.PHARMACY_TZ = old

    def test_the_fallback_keeps_daylight_saving_per_day(self):
        """Without tzdata the machine's zone is worked out for the day asked about, not one offset taken now: a
        summer day read in winter keeps its summer bounds (a fixed offset put them an hour off)."""
        old = svc.PHARMACY_TZ
        try:
            svc.PHARMACY_TZ = None
            summer = self.with_tz("America/New_York", lambda: svc.local_day_bounds(date(2026, 7, 1)))
            winter = self.with_tz("America/New_York", lambda: svc.local_day_bounds(date(2026, 12, 1)))
            self.assertEqual(summer[0], "2026-07-01T04:00:00.000000Z")
            self.assertEqual(winter[0], "2026-12-01T05:00:00.000000Z")
            self.assertEqual(self.with_tz("America/New_York", lambda: svc._local_date("2026-07-01T03:30:00.000000Z")),
                             date(2026, 6, 30))
        finally:
            svc.PHARMACY_TZ = old


@unittest.skipUnless(NODE, "Node not available")
class TestTheClockUsesLatinDigits(unittest.TestCase):
    def setUp(self):
        self.src = io.open(APP_JS, encoding="utf-8").read()

    def test_the_arabic_locale_asks_for_latin_digits(self):
        line = [ln for ln in self.src.splitlines() if ln.startswith("const LOC = ")][0]
        self.assertIn('"ar-EG-u-nu-latn"', line)
        self.assertNotIn('"ar-EG"', line)

    def test_the_twelve_or_twenty_four_setting_is_untouched(self):
        self.assertIn('const H12 = () => (ME?.time_format ?? "12") !== "24";', self.src)

    def test_the_time_really_comes_out_in_latin_digits(self):
        js = ('const t = new Date("2026-11-01T08:06:00.000Z");'
              'console.log([t.toLocaleTimeString("ar-EG-u-nu-latn", {timeZone: "Africa/Cairo", hour: "2-digit",'
              ' minute: "2-digit", hour12: true}),'
              ' t.toLocaleTimeString("ar-EG", {timeZone: "Africa/Cairo", hour: "2-digit", minute: "2-digit",'
              ' hour12: true})].join("|"));')
        r = subprocess.run([NODE, "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        latin, arabic = r.stdout.strip().split("|")
        self.assertRegex(latin, r"^[0-9]{2}:[0-9]{2}", latin)                 # 10:06
        self.assertFalse(any("\u0660" <= ch <= "\u0669" for ch in latin), latin)
        self.assertTrue(any("\u0660" <= ch <= "\u0669" for ch in arabic), arabic)   # what it said before
