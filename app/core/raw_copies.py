"""Raw safety copies of the database: not backups, but sometimes the only copy of something (review e-backup 6).

Two kinds are written next to the backups when the normal verified backup cannot be made:
- ``pre-migrate-UNVERIFIED-<stamp>.db``: before a database update, when the verified backup failed
  (manage.py _backup_before_migration). The update then ran on the live data.
- ``RAW-damaged-database-<stamp>/``: before a restore, when the live database failed its check
  (backup._raw_copy). The restore then replaced the live data.

Neither is a backup ZIP, so the restore button and ``manage.py restore`` cannot use them, and the
automatic retention (``-auto`` backups only) never removes them. This module lists them for the program
page, and removes ONLY an unverified pre-update copy, and only when it is old and a newer backup that passes
its check exists: the live data went on from that copy, so the newer backup holds it. A RAW-damaged folder
is never removed by the program: it can hold sales made after the backup that the restore brought back,
and nothing else has them.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta
from pathlib import Path

from ..db import Database

log = logging.getLogger("pharm.backup")

UNVERIFIED = re.compile(r"^pre-migrate-UNVERIFIED-\d{8}-\d{6}(?:-\d+)?\.db$")
RAW_DAMAGED = re.compile(r"^RAW-damaged-database-\d{8}-\d{6}(?:-\d+)?$")
BACKUP_ZIP = re.compile(r"^pharmacy-backup-.*\.zip$")
KEEP_DAYS = 90            # an unverified pre-update copy is kept at least this long
NOTES = {
    "unverified_premigrate": "نسخة خام من قبل تحديث قاعدة البيانات (النسخة العادية فشلت ساعتها). مش بترجع بزر"
                             " الاسترجاع؛ لو احتجتها كلّم المطوّر. بتتمسح لوحدها بعد 90 يوم لو فيه نسخة احتياطية"
                             " سليمة أحدث منها.",
    "raw_damaged": "نسخة خام من البيانات اللي كانت على الجهاز قبل استرجاع نسخة (كانت بايظة ساعتها). ممكن تكون"
                   " فيها مبيعات مش موجودة في أي نسخة تانية، فالبرنامج مش بيمسحها أبدًا. مش بترجع بزر"
                   " الاسترجاع؛ لو احتجتها كلّم المطوّر.",
}


def _size(p: Path) -> int:
    if p.is_file():
        return p.stat().st_size
    total = 0
    for f in p.rglob("*"):
        try:
            if f.is_file():
                total += f.stat().st_size
        except OSError:
            pass
    return total


def _dirs(backup_dir: Path) -> list[Path]:
    """The backup folder and its direct sub-folders (pre-restore, pre-update...)."""
    out = [backup_dir]
    try:
        out += sorted(p for p in backup_dir.iterdir() if p.is_dir() and not RAW_DAMAGED.match(p.name))
    except OSError:
        pass
    return out


def _found(backup_dir: Path) -> list[tuple[str, Path]]:
    found = []
    for d in _dirs(backup_dir):
        try:
            entries = list(d.iterdir())
        except OSError:
            continue
        for p in entries:
            if p.is_file() and UNVERIFIED.match(p.name):
                found.append(("unverified_premigrate", p))
            elif p.is_dir() and RAW_DAMAGED.match(p.name):
                found.append(("raw_damaged", p))
    return found


def listing(backup_dir: Path, *, now: datetime | None = None) -> list[dict]:
    """Every raw copy in the backup folder (and one level below), oldest first."""
    now = now or datetime.now()
    out = []
    for kind, p in _found(Path(backup_dir)):
        try:
            when = datetime.fromtimestamp(p.stat().st_mtime)
            size = _size(p)
        except OSError:
            continue
        out.append({"kind": kind, "name": p.name, "folder": p.parent.name, "path": str(p), "bytes": size,
                    "when": when.isoformat(timespec="seconds"), "age_days": max(0, (now - when).days),
                    "note": NOTES[kind]})
    out.sort(key=lambda r: r["when"])
    return out


def _newest_good_backup(backup_dir: Path) -> datetime | None:
    """When the newest backup ZIP in the backup folder was written, if it passes its check; else None."""
    from . import backup
    zips = []
    for d in _dirs(backup_dir):
        try:
            zips += [(p.stat().st_mtime, p) for p in d.iterdir() if p.is_file() and BACKUP_ZIP.match(p.name)]
        except OSError:
            continue
    if not zips:
        return None
    mtime, newest = max(zips)
    hard, _ = backup.split_problems(backup.quick_check(newest))      # a missing attachment is not a bad database
    return None if hard else datetime.fromtimestamp(mtime)


def clean(db: Database | None, backup_dir: Path, *, now: datetime | None = None,
          keep_days: int = KEEP_DAYS) -> list[str]:
    """Remove the unverified pre-update copies older than keep_days when a newer backup passes its check.
    RAW-damaged folders are never removed. Each removal is written in the audit log. Returns removed names."""
    now = now or datetime.now()
    old = [r for r in listing(backup_dir, now=now)
           if r["kind"] == "unverified_premigrate" and now - datetime.fromisoformat(r["when"]) > timedelta(days=keep_days)]
    if not old:
        return []                                  # the usual case: no ZIP is opened
    good = _newest_good_backup(Path(backup_dir))
    if good is None:
        return []
    removed = []
    for r in old:
        if datetime.fromisoformat(r["when"]) >= good:
            continue
        p = Path(r["path"])
        try:
            p.unlink()
            for side in ("-wal", "-shm", "-journal"):
                Path(str(p) + side).unlink(missing_ok=True)
        except OSError as e:
            log.warning("could not remove the old raw copy %s: %s", p, e)
            continue
        removed.append(r["name"])
    if removed and db is not None:
        from . import audit
        with db.transaction():
            for o in db.all("SELECT id FROM organizations"):
                audit.record(db, None, "backup.raw_cleaned", "system", None,
                             after={"removed": removed, "keep_days": keep_days,
                                    "newer_backup_at": good.isoformat(timespec="seconds")}, org_id=o["id"])
    return removed


def clean_quietly(db: Database, backup_dir: Path) -> None:
    """At start, in the background: never stops the program."""
    try:
        removed = clean(db, backup_dir)
        if removed:
            log.info("old raw copies removed: %s", ", ".join(removed))
    except Exception:  # noqa: BLE001
        log.exception("cleaning old raw copies failed")

