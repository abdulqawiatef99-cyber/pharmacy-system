"""How many sign-in attempts really happened, per (pharmacy, address, account, minute).

Why a table and not the audit log: an attempt the ceiling refuses never reaches the password check, so it writes
no audit row at all - a screen built on the log showed 10 tries where 12 were made (SD-04b). The log stays the
record of what was refused and why; this table is the count, and it is updated in one statement per attempt.

The count is one pharmacy's business: an attempt on an account that belongs to one pharmacy is counted for that
pharmacy and shown only there. A name that belongs to no pharmacy, or to more than one, carries no org, and no
screen reads those rows - guessing which pharmacy was meant would put one pharmacy's attempts on another's screen.

Additive: the migration creates one table and touches nothing else.
"""
from __future__ import annotations

import logging
import threading
import weakref
from datetime import datetime, timedelta

from .accounts import iso, utcnow
from ..db import Database

RETENTION_MINUTES = 43200      # 30 days: the counter is what gives an old log row its meaning ("10 + 4 refused")
MAX_ROWS = 50000               # and the table is capped, so a guesser cannot grow the file without limit
PENDING_MAX_KEYS = 4096        # refusals waiting in memory: bounded like RateLimiter's MAX_KEYS, so a guesser
                               # cannot grow the process's memory either
FLUSH_SECONDS = 15             # how often the waiting refusals reach the file (a screen open writes them at once)

log = logging.getLogger("pharm.login")


def minute_now() -> str:
    return iso(utcnow())[:16]


def cutoff(now: str) -> str:
    """The oldest minute still kept, for a counter row's minute string ('YYYY-MM-DDTHH:MM')."""
    return (datetime.fromisoformat(now) - timedelta(minutes=RETENTION_MINUTES)).strftime("%Y-%m-%dT%H:%M")


def org_for(db: Database, account: str) -> str | None:
    """The one pharmacy this account belongs to, or None when the name belongs to none or to more than one.

    Read-only, and asked before anyone is signed in: the login path knows the typed name, not the pharmacy. A
    name that resolves to two pharmacies is left with no org rather than guessed (the owner's rule: no guessing).
    """
    rows = db.all(
        "SELECT m.org_id FROM users u JOIN memberships m ON m.user_id = u.id"
        " JOIN organizations o ON o.id = m.org_id"
        " WHERE u.username = ? AND m.is_active = 1 AND o.status = 'active'",
        ((account or "").strip(),))
    return rows[0]["org_id"] if len(rows) == 1 else None


def bump(db: Database, ip: str | None, account: str, org_id: str | None, kind: str) -> None:
    """Count one attempt. kind is 'failed' (the password was checked and was wrong) or 'refused' (the ceiling
    refused it before the check, so no audit row exists for it). The row is created with 1 in the column being
    counted and 0 in the other, so the first attempt of a minute is not lost."""
    column = "failed" if kind == "failed" else "refused"
    other = "refused" if column == "failed" else "failed"
    org = org_id or ""                           # '' is "no pharmacy": never a real org id, never displayed
    now = minute_now()
    key = (org, (ip or ""), (account or "").lower(), now)
    with db.transaction():                       # one transaction: the count and the pruning of old minutes
        # the table is a bounded counter (30 days, 50 000 rows), not an archive - the log is the archive. The
        # pruning runs here, on the path that creates a row, so a guesser cannot grow the file without limit
        # (RateLimiter keeps MAX_KEYS=4096 for the same reason).
        fresh = db.one("SELECT 1 FROM login_attempts WHERE org_id = ? AND ip = ? AND account = ? AND minute = ?",
                       key) is None
        if fresh:
            db.execute("DELETE FROM login_attempts WHERE minute < ?", (cutoff(now),))
        db.execute(
            "INSERT INTO login_attempts (org_id, ip, account, minute, " + column + ", " + other + ")"
            " VALUES (?, ?, ?, ?, 1, 0) "
            "ON CONFLICT(org_id, ip, account, minute) DO UPDATE SET " + column + " = " + column + " + 1",
            key)
        if fresh:
            # then a hard ceiling on rows, newest minutes kept: the oldest go first, which is what a cap means (a
            # run of guesses must not push the file up for ever). After the insert, so the table is at MAX_ROWS
            # when this returns - before it, a fresh row would leave MAX_ROWS + 1 behind.
            db.execute("DELETE FROM login_attempts WHERE rowid IN ("
                       " SELECT rowid FROM login_attempts ORDER BY minute DESC LIMIT -1 OFFSET ?)", (MAX_ROWS,))


# ------------------------------------------------------------------ refused attempts, held in memory
# A refused attempt (the ceiling said no before the password was checked) used to open a write transaction on the
# till's own database, before the 429 went back: one synchronous write per refused guess, plus a delete of old
# minutes for every account string that was new. A run of guesses therefore competed with the checkout's writes
# on the same SQLite file, and each unknown name it typed displaced an older attempt row (Codex audit 4, P1 7).
# Now the refusal is only counted in memory, and the counts reach the table in one go: every FLUSH_SECONDS, and at
# once when the owner's audit screen is opened. The count itself is not given up - it is the only trace a refused
# attempt leaves (it writes no audit row), so the screen still shows the tries the ceiling refused (SD-04b).
#
# One bucket per database: a program has one till, and a test process opens a new database per test - refusals
# counted for one must never be written into another.
_pending: "weakref.WeakKeyDictionary[Database, dict[tuple[str, str, str], int]]" = weakref.WeakKeyDictionary()
_pending_lock = threading.Lock()


def note_refusal(db: Database, ip: str | None, account: str, minute: str | None = None) -> None:
    """Count one refused attempt in memory. No database work at all: this runs on the path that answers 429.

    The key is the table's own (address, account, minute) - the account lowercased, as it is stored - so the count
    is filed in the minute it happened, whatever minute the flush later runs in. A full bucket drops the new
    refusal instead of growing without limit: the budget itself already refused the request, and the counter is a
    screen, not the security.
    """
    key = ((ip or ""), (account or "").lower(), minute or minute_now())
    with _pending_lock:
        bucket = _pending.get(db)
        if bucket is None:
            bucket = _pending[db] = {}
        if key in bucket:
            bucket[key] += 1
        elif len(bucket) < PENDING_MAX_KEYS:
            bucket[key] = 1


def pending(db: Database) -> int:
    """How many refusals are waiting in memory for this database (for a test or a diagnostic)."""
    with _pending_lock:
        return sum(_pending.get(db, {}).values())


def flush(db: Database) -> int:
    """Write the refusals counted since the last flush, one row per (pharmacy, address, account, minute).

    One transaction for all of them: the pruning of old minutes and the row cap run once, after the insert, so a
    guesser's stream never turns into one transaction per guess. The pharmacy is resolved here, not on the refused
    request's path, and a name that belongs to no pharmacy (or to more than one) is stored under no pharmacy, as
    before. A failed write puts the counts back, so nothing counted is lost.
    """
    with _pending_lock:
        bucket = _pending.pop(db, None)
    if not bucket:
        return 0
    orgs: dict[str, str | None] = {}
    rows: list[tuple[str, str, str, str, int]] = []
    for (ip, account, minute), count in bucket.items():
        if account not in orgs:
            orgs[account] = org_for(db, account)
        rows.append((orgs[account] or "", ip, account, minute, count))
    now = minute_now()
    try:
        with db.transaction():
            for org, ip, account, minute, count in rows:
                db.execute(
                    "INSERT INTO login_attempts (org_id, ip, account, minute, refused, failed)"
                    " VALUES (?, ?, ?, ?, ?, 0) "
                    "ON CONFLICT(org_id, ip, account, minute) DO UPDATE SET refused = refused + ?",
                    (org, ip, account, minute, count, count))
            db.execute("DELETE FROM login_attempts WHERE minute < ?", (cutoff(now),))
            db.execute("DELETE FROM login_attempts WHERE rowid IN ("
                       " SELECT rowid FROM login_attempts ORDER BY minute DESC LIMIT -1 OFFSET ?)", (MAX_ROWS,))
    except BaseException:
        with _pending_lock:                      # the counts go back and the next flush tries again
            again = _pending.setdefault(db, {})
            for (ip, account, minute), count in bucket.items():
                again[(ip, account, minute)] = again.get((ip, account, minute), 0) + count
        raise
    return len(rows)


class RefusalFlusher:
    """Writes the refusals held in memory every FLUSH_SECONDS, so a guessing run survives a restart even when
    nobody opened the audit screen. Started with the program's other background work; a failure is logged and the
    next tick tries again, because the counts are still in memory."""

    def __init__(self, db: Database, seconds: float = FLUSH_SECONDS):
        self.db, self.seconds = db, seconds
        self.stop_event, self.thread = threading.Event(), None

    def _loop(self) -> None:
        while not self.stop_event.wait(self.seconds):
            try:
                flush(self.db)
            except Exception:                    # a busy file must not end the loop: the counts are still held
                log.exception("the refused sign-in counts could not be written")

    def start(self) -> None:
        self.thread = threading.Thread(target=self._loop, name="login-refusals", daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()


def totals(db: Database, org_id: str | None, start: str, end: str) -> dict[tuple[str, str, str], dict]:
    """{ (ip, account, minute): {"failed": n, "refused": m} } for one pharmacy's window.

    A call without an org returns nothing: rows that belong to no pharmacy ('') belong to no screen.
    """
    out: dict[tuple[str, str, str], dict] = {}
    if not org_id:
        return out
    for r in db.all("SELECT ip, account, minute, failed, refused FROM login_attempts"
                    " WHERE org_id = ? AND minute >= ? AND minute < ?", (org_id, start, end)):
        out[(r["ip"], r["account"], r["minute"])] = {"failed": r["failed"] or 0, "refused": r["refused"] or 0}
    return out
