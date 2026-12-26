"""The periodic count of the small change (owner, 22/12/2026: «نظام دوري لعد الفكه و التصرف فيها»).

The change is the notes of 100 pounds and less, and the coins: what the next customer is paid back with. Its count
is compared with the owner's own target for each note (`float_target`, the one the shift close already uses):

- the difference of a note is what is there less what he wants there, so the answer says which notes to bring and
  which to give away for them;
- the reminder comes every N days for each drawer, and is off until the owner or a manager chooses N;
- a count is a record and nothing else. It moves no money and never touches the drawer's expected cash: swapping a
  note for smaller ones leaves the total as it was. Money really added is a deposit, on the shift screen.

The program cannot know which notes a customer paid with, so there is no «expected» number of fives to compare
with, and the screen says that the difference is against the target.
"""
from __future__ import annotations

import json
from datetime import timedelta

from ..core import audit, notify
from ..core.clock import local_date_of, local_today
from ..core.errors import ValidationFailed
from ..core.messages import msg
from ..core.permissions import Context
from ..db import Database, new_id
from ..sales import registers
from ..sales.cash import count_total
from ..sales.shift_tools import COINS, NOTES as ALL_NOTES, get_target

KEY = "change_count"
DAYS_MAX = 30
NOTES = tuple(d for d in ALL_NOTES if d <= 10000)          # a 200 is not change
SMALL = tuple(str(d) for d in (*NOTES, *COINS))
HISTORY = 30


def every_days(db: Database, org_id: str) -> int:
    """How often the change is counted, in days; 0 (the start) = no reminder."""
    r = db.one("SELECT value FROM org_settings WHERE org_id=? AND key=?", (org_id, KEY))
    try:
        n = json.loads(r["value"])["every_days"] if r else 0
    except (ValueError, KeyError, TypeError):
        return 0
    return n if type(n) is int and 0 <= n <= DAYS_MAX else 0


def set_every_days(db: Database, ctx: Context, days) -> dict:
    ctx.require("cash.manage")
    if type(days) is not int or not 0 <= days <= DAYS_MAX:
        raise ValidationFailed(msg("change_count.days_invalid", max=DAYS_MAX), code="days_invalid")
    with db.transaction():
        before = every_days(db, ctx.org_id)
        db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?,?,?) ON CONFLICT(org_id, key)"
                   " DO UPDATE SET value=excluded.value", (ctx.org_id, KEY, json.dumps({"every_days": days})))
        audit.record(db, ctx, "cash.change_count_days", "organization", ctx.org_id,
                     before={"every_days": before}, after={"every_days": days})
    return {"every_days": days}


def compare(counted: dict, target: dict) -> list[dict]:
    """One row for each amount the owner set: there, wanted, and the difference in piasters (- short, + extra)."""
    rows = []
    for key in (*(str(d) for d in NOTES), "coins"):
        have = (sum(d * int(counted.get(str(d), 0)) for d in COINS) if key == "coins"
                else int(key) * int(counted.get(key, 0)))
        rows.append({"key": key, "have": have, "target": int(target.get(key, 0)), "diff": have - int(target.get(key, 0))})
    return rows


def _row(r) -> dict:
    d = dict(r)
    counted, target = json.loads(d.pop("counted_json")), json.loads(d.pop("target_json"))
    return {**d, "counted": counted, "rows": compare(counted, target)}


_SELECT = ("SELECT c.id, c.counted_json, c.target_json, c.total, c.short, c.extra, c.note, c.created_at,"
           " u.full_name by_name FROM change_counts c JOIN users u ON u.id=c.created_by"
           " WHERE c.org_id=? AND c.branch_id=? AND c.register_id=?")


def due(db: Database, ctx: Context) -> dict | None:
    """The reminder for this drawer, or None: off, not this person's work, a device with no drawer, or not yet."""
    days = every_days(db, ctx.org_id)
    register = registers.current(db, ctx) if days and ctx.can("cash.close") else None
    if register is None:
        return None
    last = db.one("SELECT max(created_at) at FROM change_counts WHERE org_id=? AND branch_id=? AND register_id=?",
                  (ctx.org_id, ctx.branch_id, register["id"]))["at"]
    if last is None:
        return {"last_at": None, "late_days": 0}
    late = (local_today() - local_date_of(last) - timedelta(days=days)).days
    return {"last_at": last, "late_days": late} if late >= 0 else None


def state(db: Database, ctx: Context) -> dict:
    """What the screen opens with: the target, the last counts of this drawer and the reminder."""
    ctx.require("cash.close")
    register = registers.require_current(db, ctx)
    return {"register_name": register["name"], "target": get_target(db, ctx.org_id),
            "every_days": every_days(db, ctx.org_id), "can_set": ctx.can("cash.manage"), "due": due(db, ctx),
            "history": [_row(r) for r in db.all(_SELECT + " ORDER BY c.rowid DESC LIMIT ?",
                                                (ctx.org_id, ctx.branch_id, register["id"], HISTORY))]}


def record(db: Database, ctx: Context, denominations, note=None) -> dict:
    """One count of this drawer's change against the target as it stands now."""
    ctx.require("cash.close")
    if denominations == {}:                  # nothing typed is not «nothing there»: an empty drawer is typed as 0
        raise ValidationFailed(msg("change_count.empty"), code="empty")
    total, counted = count_total(denominations)
    if set(counted) - set(SMALL):
        raise ValidationFailed(msg("change_count.big_note"), code="big_note")
    if note is not None and not isinstance(note, str):
        raise ValidationFailed(msg("change_count.note_invalid"), code="note_invalid")
    note = (note or "").strip()[:200] or None
    cid = new_id()
    with db.transaction():
        register = registers.require_current(db, ctx)
        target = get_target(db, ctx.org_id)
        rows = compare(counted, target)
        short = -sum(r["diff"] for r in rows if r["diff"] < 0)
        extra = sum(r["diff"] for r in rows if r["diff"] > 0)
        db.execute("INSERT INTO change_counts (id, org_id, branch_id, register_id, counted_json, target_json, total,"
                   " short, extra, note, created_by) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                   (cid, ctx.org_id, ctx.branch_id, register["id"], json.dumps(counted), json.dumps(target), total,
                    short, extra, note, ctx.user_id))
        audit.record(db, ctx, "cash.change_count", "change_count", cid,
                     after={"counted": counted, "total": total, "short": short, "extra": extra})
        if short:
            notify.emit(db, ctx, "change_count_short", "warning", f"الفكة ناقصة {short / 100:,.2f} ج عن المطلوب",
                        f"عدّ الفكة · الخزينة: {register['name']}" + (f" · {note}" if note else ""), "change_count", cid)
    return _row(db.one(_SELECT + " AND c.id=?", (ctx.org_id, ctx.branch_id, register["id"], cid)))
