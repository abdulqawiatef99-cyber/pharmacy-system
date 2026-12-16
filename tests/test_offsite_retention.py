"""Full review 2026-12-15, P1-3: the flash drive keeps its own retention (offsite_keep_*), not the PC's keep_*.

With the PC set to keep a year of backups (keep_daily 60, keep_weekly 52) the flash drive filled up and the
off-device copy stopped. Now the flash drive keeps offsite_keep_* (default 10 / 7 / 4), and a full flash drive
loses its oldest copies first so the new one still gets there. The PC's folder is never touched by this path.
"""
import os
import shutil
from collections import namedtuple
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from app.core import autobackup
from app.core.autobackup import AutoBackup
from app.core.errors import ValidationFailed
from tests.helpers import DBTestCase

Usage = namedtuple("Usage", "total used free")
NOW = datetime(2026, 12, 15, 10, 0)


def auto_name(t: datetime) -> str:
    return f"pharmacy-backup-{t:%Y%m%d-%H%M%S}-auto.zip"


class OffsiteCase(DBTestCase):
    def setUp(self):
        super().setUp()
        self.usb = self.tmp / "usb"
        self.usb.mkdir()
        self.ab = AutoBackup(self.db, self.tmp / "uploads", self.tmp / "backups", self.tmp / "state")
        self.ab.backup_dir.mkdir(parents=True, exist_ok=True)
        self.flash = self.usb / self.ab.device_folder()
        self.flash.mkdir()
        # the PC keeps a year of backups (the plan after the move to D:)
        self.cfg = {**autobackup.DEFAULTS, "keep_last": 10, "keep_daily": 60, "keep_weekly": 52,
                    "offsite_dir": str(self.usb)}

    def fill_flash(self, n: int) -> list[Path]:
        """n backups on the flash drive, one a day going back from yesterday."""
        out = []
        for i in range(1, n + 1):
            f = self.flash / auto_name(NOW - timedelta(days=i))
            f.write_bytes(b"x" * 100)
            out.append(f)
        return out

    def fill_local(self, n: int) -> list[Path]:
        out = []
        for i in range(1, n + 1):
            f = self.ab.backup_dir / auto_name(NOW - timedelta(days=i))
            f.write_bytes(b"x" * 100)
            out.append(f)
        return out

    def new_backup(self) -> Path:
        f = self.ab.backup_dir / auto_name(NOW)
        f.write_bytes(os.urandom(1000))
        return f

    def on_flash(self) -> list[Path]:
        return sorted(self.flash.glob("pharmacy-backup-*-auto.zip"))


class TestOffsiteRetention(OffsiteCase):
    def test_flash_keeps_its_own_limit_not_the_pcs(self):
        self.fill_flash(40)
        newest = self.new_backup()
        st: dict = {}
        with patch.object(autobackup, "local_today", return_value=NOW.date()):
            self.ab._offsite(newest, self.cfg, st)
        self.assertIsNone(st.get("offsite_error"), st)
        names = [p.name for p in self.on_flash()]
        self.assertIn(newest.name, names)
        # defaults 10 last / 7 days / 4 weeks: at most 10 + 7 + 4, far below the 40 the PC's 60/52 would keep
        self.assertLessEqual(len(names), 10 + 7 + 4)
        self.assertLess(len(names), 40)

    def test_flash_numbers_are_the_owners_choice(self):
        self.fill_flash(40)
        cfg = {**self.cfg, "offsite_keep_last": 3, "offsite_keep_daily": 0, "offsite_keep_weekly": 0}
        st: dict = {}
        self.ab._offsite(self.new_backup(), cfg, st)
        self.assertIsNone(st.get("offsite_error"), st)
        self.assertEqual(len(self.on_flash()), 3)

    def test_local_folder_keeps_the_pcs_retention(self):
        local = self.fill_local(40)
        self.fill_flash(40)
        st: dict = {}
        with patch.object(autobackup, "local_today", return_value=NOW.date()):
            self.ab._offsite(self.new_backup(), self.cfg, st)
            self.assertTrue(all(f.exists() for f in local))            # the flash path never deletes on the PC
            autobackup.prune(self.ab.backup_dir, self.cfg)              # the PC's own prune: 60 days kept
        self.assertTrue(all(f.exists() for f in local))


class TestFullFlash(OffsiteCase):
    def test_full_flash_drops_the_oldest_and_the_copy_succeeds(self):
        cfg = {**self.cfg, "offsite_keep_last": 100, "offsite_keep_daily": 60, "offsite_keep_weekly": 52}
        old = self.fill_flash(8)                               # old[0] newest (yesterday) .. old[-1] oldest
        newest = self.new_backup()
        need = newest.stat().st_size + autobackup.OFFSITE_MARGIN_BYTES
        real = shutil.disk_usage

        def usage(path):
            if Path(path).resolve() == self.flash.resolve():
                # free space grows by one backup's room for each file deleted; 3 must go
                gone = 8 - len(self.on_flash())
                return Usage(10 ** 10, 0, need - max(0, 3 - gone) * 100)
            return real(path)

        st: dict = {}
        with patch.object(autobackup.shutil, "disk_usage", side_effect=usage), \
                patch.object(autobackup, "local_today", return_value=NOW.date()):
            self.ab._offsite(newest, cfg, st)
        self.assertIsNone(st.get("offsite_error"), st)
        self.assertTrue((self.flash / newest.name).exists())
        for f in old[-3:]:
            self.assertFalse(f.exists(), f.name)                 # the three oldest went
        for f in old[:-3]:
            self.assertTrue(f.exists(), f.name)                  # the rest stay

    def growing_usage(self, base: int, count):
        """disk_usage for the flash folder: `base` free plus 100 bytes per copy deleted since the start."""
        real, start = shutil.disk_usage, count()

        def usage(path):
            if Path(path).resolve() == self.flash.resolve():
                return Usage(10 ** 10, 0, base + (start - count()) * 100)
            return real(path)
        return usage

    def test_nothing_deleted_when_room_can_never_be_made(self):
        cfg = {**self.cfg, "offsite_keep_last": 100, "offsite_keep_daily": 60, "offsite_keep_weekly": 52}
        old = self.fill_flash(3)
        newest = self.new_backup()
        real = shutil.disk_usage

        def usage(path):
            if Path(path).resolve() == self.flash.resolve():
                return Usage(10 ** 10, 0, 0)                     # full of other files: never enough room
            return real(path)

        st: dict = {}
        with patch.object(autobackup.shutil, "disk_usage", side_effect=usage), \
                patch.object(autobackup.shutil, "copyfile", side_effect=OSError("No space left on device")):
            self.ab._offsite(newest, cfg, st)
        self.assertTrue(st.get("offsite_error"))                 # still reported as failed
        self.assertTrue(all(f.exists() for f in old))            # no old copy lost for nothing

    def test_newest_good_copy_on_the_flash_is_never_deleted(self):
        old = self.fill_flash(3)
        # room is made only by deleting both older copies; the newest one is never a candidate
        with patch.object(autobackup.shutil, "disk_usage",
                          side_effect=self.growing_usage(1000 - 200, lambda: len(self.on_flash()))):
            removed = autobackup.free_space_for(self.flash, 1000)
        self.assertEqual(sorted(removed), sorted([old[1].name, old[2].name]))
        self.assertTrue(old[0].exists())

    def incomplete_flash(self, n: int) -> list[Path]:
        out = []
        for i in range(1, n + 1):
            f = self.flash / auto_name(NOW - timedelta(days=i)).replace("-auto.zip", autobackup.INCOMPLETE)
            f.write_bytes(b"x" * 100)
            out.append(f)
        return out

    def test_only_incomplete_copies_keeps_the_newest_one(self):
        inc = self.incomplete_flash(3)
        count = lambda: len(list(self.flash.glob("*" + autobackup.INCOMPLETE)))
        with patch.object(autobackup.shutil, "disk_usage", side_effect=self.growing_usage(1000 - 200, count)):
            removed = autobackup.free_space_for(self.flash, 1000)
        self.assertEqual(sorted(removed), sorted([inc[1].name, inc[2].name]))
        self.assertTrue(inc[0].exists())
        # needing more than the two older ones can give: the newest is still not deleted, and nothing else either
        inc = self.incomplete_flash(3)
        with patch.object(autobackup.shutil, "disk_usage", side_effect=self.growing_usage(1000 - 300, count)):
            removed = autobackup.free_space_for(self.flash, 1000)
        self.assertEqual(removed, [])
        self.assertTrue(all(f.exists() for f in inc))

    def flash_three(self, size: int = 100) -> tuple[Path, Path, Path]:
        """20261210 complete, 20261212 complete, 20261214 -auto-incomplete: the shape of a crash mid-copy."""
        out = []
        for t in (datetime(2026, 12, 10, 10, 0), datetime(2026, 12, 12, 10, 0)):
            f = self.flash / auto_name(t)
            f.write_bytes(b"x" * size)
            out.append(f)
        inc = self.flash / auto_name(datetime(2026, 12, 14, 10, 0)).replace("-auto.zip", autobackup.INCOMPLETE)
        inc.write_bytes(b"x" * size)
        out.append(inc)
        return tuple(out)

    def test_newest_incomplete_copy_is_never_deleted_for_the_newest_complete_one(self):
        """The flash drive's newest data is its newest file, complete or not: that file is never the one deleted.

        Flash: 20261210 complete, 20261212 complete, 20261214 -auto-incomplete, nothing free, and deleting
        both older copies frees exactly what the new copy needs. Protecting only the newest complete copy
        (20261212) left the newest file of all (20261214) and the older complete copy (20261210) as the only
        candidates, so both went and the flash kept data older than the owner had on it. Now both newest
        files stay and the copy fails with the existing message instead (review 2026-12-15).
        """
        older, newest_complete, newest_incomplete = self.flash_three()
        with patch.object(autobackup.shutil, "disk_usage",
                          side_effect=self.growing_usage(0, lambda: len(list(self.flash.glob("*auto*"))))):
            removed = autobackup.free_space_for(self.flash, 200)          # 2 copies must go to make the room
        self.assertEqual(removed, [])
        self.assertTrue(all(f.exists() for f in (older, newest_complete, newest_incomplete)))

    def test_full_flash_keeps_the_newest_incomplete_copy_and_the_copy_fails(self):
        """The same through the real copy path: nothing is deleted, the copy is reported as failed."""
        older, newest_complete, newest_incomplete = self.flash_three(40 * 1024 ** 2)
        cfg = {**self.cfg, "offsite_keep_last": 100, "offsite_keep_daily": 60, "offsite_keep_weekly": 52}
        newest = self.new_backup()
        need = newest.stat().st_size + autobackup.OFFSITE_MARGIN_BYTES
        real, start = shutil.disk_usage, self.on_flash()

        def usage(path):
            if Path(path).resolve() == self.flash.resolve():
                freed = sum(f.stat().st_size for f in start if f.exists())
                return Usage(10 ** 10, 0, max(0, 80 * 1024 ** 2 - freed))    # 0 free: the flash is full
            return real(path)

        st: dict = {}
        with patch.object(autobackup.shutil, "disk_usage", side_effect=usage), \
                patch.object(autobackup.shutil, "copyfile", side_effect=OSError("No space left on device")):
            self.ab._offsite(newest, cfg, st)
        self.assertTrue(st.get("offsite_error"))                          # still reported as failed
        self.assertTrue(all(f.exists() for f in (older, newest_complete, newest_incomplete)))
        self.assertGreaterEqual(need, 40 * 1024 ** 2)

    def test_space_freeing_never_touches_the_pc_folder(self):
        local = self.fill_local(5)
        self.fill_flash(3)
        with patch.object(autobackup.shutil, "disk_usage",
                          side_effect=self.growing_usage(1000 - 200, lambda: len(self.on_flash()))):
            removed = autobackup.free_space_for(self.flash, 1000)
        self.assertTrue(removed)
        self.assertTrue(all(f.exists() for f in local))


class TestRetentionAfterTheCopy(OffsiteCase):
    """Review 2026-12-16 (P2): the flash drive's retention dropped its old copies before the new one was written, so
    a copy that then failed (a drive full of other files, a stick pulled out) had cost them for nothing; with the
    default 10 / 7 / 4 and 40 copies on the drive, 28 went and no new copy arrived. Now the retention runs only after
    the new copy is written and checked; before it, copies go only to make room, only when the room can be made, and
    the ones the retention drops anyway go first."""

    def test_a_drive_full_of_other_files_loses_no_copy(self):
        old = self.fill_flash(40)                              # far more than the default 10 / 7 / 4 keeps
        real = shutil.disk_usage

        def usage(path):
            if Path(path).resolve() == self.flash.resolve():
                return Usage(10 ** 10, 0, 0)                   # full of other files: the room can never be made
            return real(path)

        st: dict = {}
        with patch.object(autobackup.shutil, "disk_usage", side_effect=usage), \
                patch.object(autobackup.shutil, "copyfile", side_effect=OSError("No space left on device")), \
                patch.object(autobackup, "local_today", return_value=NOW.date()):
            self.ab._offsite(self.new_backup(), self.cfg, st)
        self.assertTrue(st.get("offsite_error"))               # still reported as failed
        self.assertEqual([f.name for f in old if not f.exists()], [])

    def test_a_failed_copy_with_room_on_the_drive_loses_no_copy(self):
        old = self.fill_flash(40)
        real = shutil.disk_usage

        def usage(path):
            if Path(path).resolve() == self.flash.resolve():
                return Usage(10 ** 10, 0, 10 ** 10)            # plenty of room: nothing has to go before the copy
            return real(path)

        st: dict = {}
        with patch.object(autobackup.shutil, "disk_usage", side_effect=usage), \
                patch.object(autobackup.shutil, "copyfile", side_effect=OSError("the drive was pulled out")), \
                patch.object(autobackup, "local_today", return_value=NOW.date()):
            self.ab._offsite(self.new_backup(), self.cfg, st)
        self.assertTrue(st.get("offsite_error"))
        self.assertEqual([f.name for f in old if not f.exists()], [])

    def test_room_comes_from_the_copies_the_retention_drops_and_only_as_much_as_needed(self):
        """d1..d14 on the drive; retention 2 last / 0 days / 2 weeks keeps d1, d2 and d9 (the newest of its week).
        Room for 6 more copies is needed and the copy then fails: d14..d10 and d8 go, d9 stays although it is older
        than d8, and d3..d7 stay too (the retention runs only after a copy that was written and checked)."""
        old = self.fill_flash(14)                              # old[0] = d1 (yesterday) .. old[13] = d14
        cfg = {**self.cfg, "offsite_keep_last": 2, "offsite_keep_daily": 0, "offsite_keep_weekly": 2}
        newest = self.new_backup()
        need = newest.stat().st_size + autobackup.OFFSITE_MARGIN_BYTES
        real = shutil.disk_usage

        def usage(path):
            if Path(path).resolve() == self.flash.resolve():
                gone = 14 - len(self.on_flash())               # 100 bytes of room per copy deleted; 6 must go
                return Usage(10 ** 10, 0, need - max(0, 6 - gone) * 100)
            return real(path)

        st: dict = {}
        with patch.object(autobackup.shutil, "disk_usage", side_effect=usage), \
                patch.object(autobackup.shutil, "copyfile", side_effect=OSError("the drive was pulled out")), \
                patch.object(autobackup, "local_today", return_value=NOW.date()):
            self.ab._offsite(newest, cfg, st)
        self.assertTrue(st.get("offsite_error"))
        d = {i + 1: f for i, f in enumerate(old)}
        self.assertEqual(sorted(f.name for f in old if not f.exists()),
                         sorted(d[i].name for i in (8, 10, 11, 12, 13, 14)))


class TestOffsiteSettings(DBTestCase):
    def setUp(self):
        super().setUp()
        self.ab = AutoBackup(self.db, self.tmp / "uploads", self.tmp / "backups", self.tmp / "state")

    def test_defaults(self):
        s = self.ab.settings()
        self.assertEqual((s["offsite_keep_last"], s["offsite_keep_daily"], s["offsite_keep_weekly"]), (10, 7, 4))

    def test_saved_apart_from_the_pcs_numbers(self):
        out = self.ab.update_settings(self.ctx, {"keep_daily": 60, "keep_weekly": 52,
                                                           "offsite_keep_daily": 5, "offsite_keep_weekly": 2})
        self.assertEqual((out["keep_daily"], out["keep_weekly"]), (60, 52))
        self.assertEqual((out["offsite_keep_daily"], out["offsite_keep_weekly"]), (5, 2))
        self.assertEqual(self.ab.settings()["offsite_keep_daily"], 5)

    def test_bad_numbers_refused_in_arabic(self):
        ctx = self.ctx
        for bad in ({"offsite_keep_last": 0}, {"offsite_keep_daily": 61}, {"offsite_keep_weekly": 2.5},
                    {"offsite_keep_last": "abc"}):
            with self.assertRaises(ValidationFailed) as e:
                self.ab.update_settings(ctx, bad)
            self.assertRegex(str(e.exception), "[؀-ۿ]")
