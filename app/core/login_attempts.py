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

from datetime import datetime, timedelta

from .accounts import iso, utcnow
from ..db import Database

RETENTION_MINUTES = 43200      # 30 days: the counter is what gives an old log row its meaning ("10 + 4 refused")
MAX_ROWS = 50000               # and the table is capped, so a guesser cannot grow the file without limit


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
