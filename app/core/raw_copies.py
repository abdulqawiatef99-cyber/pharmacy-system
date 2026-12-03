"""Raw safety copies of the database: not backups, but sometimes the only copy of something (review e-backup 6).

Two kinds are written next to the backups when the normal verified backup cannot be made:
- ``pre-migrate-UNVERIFIED-<stamp>.db``: before a database update, when the verified backup failed
  (manage.py _backup_before_migration). The update then ran on the live data.
- ``RAW-damaged-database-<stamp>/``: before a restore, when the live database failed its check
  (backup._raw_copy). The restore then replaced the live data.

Neither is a backup ZIP, so the restore button and ``manage.py restore`` cannot use them, and the
automatic retention (``-auto`` backups only) never removes them. This module only lists them for the
program page. Nothing here deletes them: a final delete of data files needs the owner's word, and a
RAW-damaged folder can hold sales made after the backup that the restore brought back.
"""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path



UNVERIFIED = re.compile(r"^pre-migrate-UNVERIFIED-\d{8}-\d{6}(?:-\d+)?\.db$")
RAW_DAMAGED = re.compile(r"^RAW-damaged-database-\d{8}-\d{6}(?:-\d+)?$")
BACKUP_ZIP = re.compile(r"^pharmacy-backup-.*\.zip$")
NOTES = {
    "unverified_premigrate": "نسخة خام من قبل تحديث قاعدة البيانات (النسخة العادية فشلت ساعتها). مش بترجع بزر"
                             " الاسترجاع؛ لو احتجتها كلّم المطوّر. البرنامج مش بيمسحها لوحده.",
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
