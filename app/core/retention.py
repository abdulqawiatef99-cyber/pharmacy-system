"""Keeping the database small without losing anything that matters.

Never deleted: invoices (sales and purchases), customer and supplier accounts, cash drawer,
expenses, stock movements, the audit log — the law requires keeping the books for years and
they stay manageable (measured on a synthetic year of a mid-size pharmacy, 80,000 invoices: under 1 GB of
database, docs/specs/09 section 4; backups are compressed).

Cleaned once a day: notifications older than 180 days, expired or closed sign-in sessions after
30 days, and the short-lived retry cache. Old automatic backups are pruned by the backup job.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path

from ..db import Database

log = logging.getLogger("pharm.retention")
NOTIFICATION_DAYS = 180
SESSION_DAYS = 30
# the books: no cleanup job may ever name these tables (the first three also refuse DELETE by trigger)
KEPT_FOR_EVER = ("audit_log", "safety_events", "stock_movements", "sales", "purchase_invoices")


def _log_max_mb() -> int:
    from . import dbhealth
    return dbhealth.LOG_MAX_BYTES // (1024 * 1024)


def clean(db: Database) -> dict:
    out = {}
    with db.transaction():
        old = f"-{NOTIFICATION_DAYS} days"
        db.execute("DELETE FROM notification_reads WHERE notification_id IN (SELECT id FROM notifications WHERE"
                   " created_at < strftime('%Y-%m-%dT%H:%M:%fZ','now',?))", (old,))
        out["notifications"] = db.execute("DELETE FROM notifications WHERE created_at < strftime('%Y-%m-%dT%H:%M:%fZ','now',?)",
                                          (old,)).rowcount
        out["sessions"] = db.execute(
            "DELETE FROM sessions WHERE (expires_at < strftime('%Y-%m-%dT%H:%M:%fZ','now',?) OR"
            " (revoked_at IS NOT NULL AND revoked_at < strftime('%Y-%m-%dT%H:%M:%fZ','now',?)))",
            (f"-{SESSION_DAYS} days", f"-{SESSION_DAYS} days")).rowcount
        # the retry cache: the requests clean it at most once an hour themselves; here whatever the hour
        from . import idempotency
        out["retry_cache"] = idempotency.prune(db, force=True)
    # No PRAGMA optimize / ANALYZE: statistics gathered on a small database go stale after a bulk load
    # and made the planner scan whole tables (#249); the queries are built for SQLite's default plans.
    return out


def _dir_size(p: Path) -> int:
    total = 0
    if p and p.exists():
        for root, _, files in os.walk(p):
            for f in files:
                try:
                    total += (Path(root) / f).stat().st_size
                except OSError:
                    pass
    return total


_sizes_cache: dict[tuple, tuple[float, dict]] = {}
_sizes_lock = threading.Lock()
SIZES_MAX_AGE = 30.0          # seconds: the program page shows sizes, not live counters (M-062)


def sizes(db: Database, db_path: Path, upload_dir: Path, backup_dir: Path, *, max_age: float = SIZES_MAX_AGE) -> dict:
    """What takes space on the disk, for the program page. The row counts and the two folder walks (four counts and
    two directory trees, seconds on a multi-year database) are reused for `max_age` seconds; 0 recomputes."""
    def f(p: Path) -> int:
        try:
            return p.stat().st_size
        except OSError:
            return 0
    from . import raw_copies
    key = (str(db_path), str(upload_dir), str(backup_dir))
    now = time.monotonic()
    with _sizes_lock:
        hit = _sizes_cache.get(key)
    if hit is not None and max_age > 0 and now - hit[0] < max_age:
        heavy = hit[1]
    else:
        first = db.one("SELECT min(completed_at) d FROM sales WHERE status='completed'")["d"]
        heavy = {"uploads": _dir_size(upload_dir), "backups": _dir_size(backup_dir),
                 "rows": {t: db.one(f"SELECT count(*) c FROM {t}")["c"] for t in ("sales", "sale_lines", "purchase_invoices",
                                                                                "stock_movements", "audit_log", "notifications")},
                 "since": first[:10] if first else None}
        with _sizes_lock:
            _sizes_cache[key] = (time.monotonic(), heavy)
    return {"db": f(db_path) + f(db_path.with_name(db_path.name + "-wal")), "uploads": heavy["uploads"],
            "backups": heavy["backups"], "rows": dict(heavy["rows"]), "since": heavy["since"],
            "raw_copies": raw_copies.listing(backup_dir),        # not backups; never removed by the -auto retention
            "policy": {"notifications_days": NOTIFICATION_DAYS, "sessions_days": SESSION_DAYS,
                       "kept_for_ever": list(KEPT_FOR_EVER), "server_log_max_mb": _log_max_mb()}}
