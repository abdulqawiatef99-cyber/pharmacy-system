"""Messages and tasks from one person of the pharmacy to another, inside the program.

The owner asked for it on 22/12/2026: a chat like the shortage book but from one person to another, so he can
give the assistant his tasks and know whether the message was seen.

- A message goes to one person. Only the two of them read it: every query below names the signed-in person as
  the sender or the receiver, and the owner is no exception (the screen says so).
- What was written never changes and is never deleted. Only three times are added afterwards: when the receiver
  first opened it, and, for a task, when he finished it or when its writer called it off.
- «Seen» is written by the receiver's own screen (`seen`), never by reading the list, so a refresh behind a
  hidden window cannot claim that somebody read it.
- The audit log holds who wrote to whom and how long the text was, never the text.

No stock, no money, and nothing leaves the pharmacy's own PC.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from ..core import audit
from ..core.clock import STAMP, local_today
from ..core.errors import Conflict, NotFound, ValidationFailed
from ..core.messages import msg
from ..core.permissions import Context
from ..db import Database, new_id

PERM = "staff.messages"
MAX_TEXT = 1000
REPLY_PREVIEW = 120
MAX_PAGE = 200
DUE_MAX_DAYS = 366          # a day further than a year from now is a typing mistake
CLOSED_DAYS = 7             # a task finished or called off stays on the tasks list this long
CLOSED_LIMIT = 50
STATES = ("open", "done", "cancelled")

_COLUMNS = ("SELECT m.id, m.from_user, m.to_user, m.kind, m.body, m.due_date, m.reply_to_id, m.seen_at, m.done_at,"
            " m.cancelled_at, m.created_at, f.full_name from_name, t.full_name to_name"
            " FROM staff_messages m JOIN users f ON f.id=m.from_user JOIN users t ON t.id=m.to_user")
_MINE = " m.org_id=? AND (m.from_user=? OR m.to_user=?)"
_PAIR = " m.org_id=? AND ((m.from_user=? AND m.to_user=?) OR (m.from_user=? AND m.to_user=?))"
_OPEN = " kind='task' AND done_at IS NULL AND cancelled_at IS NULL"


def _now() -> str:
    return datetime.now(timezone.utc).strftime(STAMP)


def _pair(ctx: Context, other: str) -> tuple:
    return ctx.org_id, ctx.user_id, other, other, ctx.user_id


def _state(m: dict) -> str | None:
    if m["kind"] != "task":
        return None
    return "done" if m["done_at"] else "cancelled" if m["cancelled_at"] else "open"


def _shape(db: Database, ctx: Context, rows) -> list[dict]:
    """What the screen draws: whose message it is, the state of a task, and the message it answers."""
    rows = [dict(r) for r in rows]
    ids = sorted({r["reply_to_id"] for r in rows if r["reply_to_id"]})
    quotes: dict[str, dict] = {}
    if ids:
        slots = ",".join("?" * len(ids))
        quotes = {q["id"]: {"id": q["id"], "by_name": q["from_name"], "preview": q["body"][:REPLY_PREVIEW]}
                  for q in db.all(_COLUMNS + f" WHERE{_MINE} AND m.id IN ({slots})",
                                  (ctx.org_id, ctx.user_id, ctx.user_id, *ids))}
    today = local_today().isoformat()
    for r in rows:
        r["own"] = r["from_user"] == ctx.user_id
        r["state"] = _state(r)
        r["overdue"] = bool(r["state"] == "open" and r["due_date"] and r["due_date"] < today)
        r["reply_to"] = quotes.get(r.pop("reply_to_id") or "")
    return rows


def _one(db: Database, ctx: Context, message_id: str) -> dict:
    r = db.one(_COLUMNS + f" WHERE{_MINE} AND m.id=?", (ctx.org_id, ctx.user_id, ctx.user_id, message_id))
    if r is None:
        raise NotFound(msg("staff_msg.missing"))
    return dict(r)


def _due(value) -> str | None:
    if value in (None, ""):
        return None
    try:
        day = date.fromisoformat(value)
    except (TypeError, ValueError):
        raise ValidationFailed(msg("staff_msg.due_invalid"), code="due_invalid")
    today = local_today()
    if day < today:
        raise ValidationFailed(msg("staff_msg.due_past"), code="due_past")
    if day > today + timedelta(days=DUE_MAX_DAYS):
        raise ValidationFailed(msg("staff_msg.due_far"), code="due_far")
    return day.isoformat()


def people(db: Database, ctx: Context) -> list[dict]:
    """Everybody the signed-in person can write to, and anybody he already has messages with (a person who left
    stays readable and cannot be written to). The newest conversation first, then by name."""
    ctx.require(PERM)
    rows = db.all(
        "SELECT u.id, u.full_name name, r.name role_name, (u.is_active AND mb.is_active) active,"
        " (SELECT count(*) FROM staff_messages x WHERE x.org_id=mb.org_id AND x.to_user=? AND x.from_user=u.id"
        "   AND x.seen_at IS NULL) unread,"
        " (SELECT max(x.rowid) FROM staff_messages x WHERE x.org_id=mb.org_id AND ((x.to_user=? AND x.from_user=u.id)"
        "   OR (x.from_user=? AND x.to_user=u.id))) last"
        " FROM memberships mb JOIN users u ON u.id=mb.user_id JOIN roles r ON r.id=mb.role_id"
        " WHERE mb.org_id=? AND u.id<>?", (ctx.user_id, ctx.user_id, ctx.user_id, ctx.org_id, ctx.user_id))
    out = [dict(r) for r in rows if r["active"] or r["last"]]
    out.sort(key=lambda r: (-(r["last"] or 0), r["name"]))
    for r in out:
        r["active"] = bool(r["active"])
        r.pop("last")
    return out


def summary(db: Database, ctx: Context) -> dict:
    """The counters on the bar: messages not opened yet, and the open tasks on this person."""
    ctx.require(PERM)
    r = db.one("SELECT coalesce(sum(seen_at IS NULL),0) unread,"
               f" coalesce(sum({_OPEN}),0) open_tasks,"
               f" coalesce(sum({_OPEN} AND due_date<?),0) overdue"
               " FROM staff_messages WHERE org_id=? AND to_user=?",
               (local_today().isoformat(), ctx.org_id, ctx.user_id))
    return {k: int(r[k]) for k in ("unread", "open_tasks", "overdue")}


def conversation(db: Database, ctx: Context, other: str, limit: int = 50, before: str | None = None) -> dict:
    """One page of the conversation with `other`, oldest first: the newest page, or the one just above `before`."""
    ctx.require(PERM)
    where, params = _PAIR, list(_pair(ctx, other))
    if before:
        at = db.one(f"SELECT m.rowid at FROM staff_messages m WHERE{_PAIR} AND m.id=?", (*params, before))
        if at is None:
            raise NotFound(msg("staff_msg.missing"))
        where += " AND m.rowid<?"
        params.append(at["at"])
    limit = max(1, min(int(limit), MAX_PAGE))
    rows = list(db.all(_COLUMNS + f" WHERE{where} ORDER BY m.rowid DESC LIMIT ?", (*params, limit + 1)))
    page = rows[:limit]
    # what he has not read above this page: his screen fetches it too, or «seen down to here» would cover what he never got
    above = db.one("SELECT count(*) n FROM staff_messages WHERE org_id=? AND to_user=? AND from_user=? AND seen_at IS NULL"
                   " AND rowid<(SELECT rowid FROM staff_messages WHERE id=?)",
                   (ctx.org_id, ctx.user_id, other, page[-1]["id"]))["n"] if len(rows) > limit else 0
    return {"items": _shape(db, ctx, reversed(page)), "more": len(rows) > limit, "unread_above": above}


def tasks(db: Database, ctx: Context) -> dict:
    """The tasks on this person and the tasks he gave: every open one (the nearest day first, a task with no day
    last), then the ones closed in the last seven days."""
    ctx.require(PERM)
    since = (datetime.now(timezone.utc) - timedelta(days=CLOSED_DAYS)).strftime(STAMP)
    out = {}
    for key, col in (("mine", "to_user"), ("given", "from_user")):
        base = f"{_COLUMNS} WHERE m.org_id=? AND m.{col}=? AND m.kind='task'"
        rows = list(db.all(base + " AND m.done_at IS NULL AND m.cancelled_at IS NULL"
                           " ORDER BY m.due_date IS NULL, m.due_date, m.rowid", (ctx.org_id, ctx.user_id)))
        rows += db.all(base + " AND coalesce(m.done_at, m.cancelled_at)>=?"
                       " ORDER BY coalesce(m.done_at, m.cancelled_at) DESC LIMIT ?",
                       (ctx.org_id, ctx.user_id, since, CLOSED_LIMIT))
        out[key] = _shape(db, ctx, rows)
    return out


def post(db: Database, ctx: Context, to_user, text, task=False, due=None, reply_to=None) -> dict:
    """One message, or one task with an optional day, to one active person of the same pharmacy."""
    ctx.require(PERM)
    if not isinstance(text, str) or not text.strip():
        raise ValidationFailed(msg("staff_msg.empty"), code="empty")
    body = text.strip()
    if len(body) > MAX_TEXT:
        raise ValidationFailed(msg("staff_msg.too_long", max=MAX_TEXT), code="too_long")
    if not isinstance(task, bool):
        raise ValidationFailed(msg("staff_msg.kind_invalid"), code="kind_invalid")
    if due not in (None, "") and not task:
        raise ValidationFailed(msg("staff_msg.due_needs_task"), code="due_needs_task")
    day = _due(due)
    if to_user == ctx.user_id:
        raise ValidationFailed(msg("staff_msg.to_self"), code="to_self")
    mid = new_id()
    with db.transaction():
        to = db.one("SELECT u.id FROM memberships mb JOIN users u ON u.id=mb.user_id"
                    " WHERE mb.org_id=? AND u.id=? AND mb.is_active=1 AND u.is_active=1", (ctx.org_id, str(to_user or "")))
        if to is None:
            raise NotFound(msg("staff_msg.person_missing"))
        if reply_to not in (None, "") and db.one(
                f"SELECT 1 FROM staff_messages m WHERE{_PAIR} AND m.id=?", (*_pair(ctx, to["id"]), str(reply_to))) is None:
            raise NotFound(msg("staff_msg.reply_missing"))
        db.execute("INSERT INTO staff_messages (id, org_id, from_user, to_user, kind, body, due_date, reply_to_id)"
                   " VALUES (?,?,?,?,?,?,?,?)", (mid, ctx.org_id, ctx.user_id, to["id"], "task" if task else "message",
                                                 body, day, str(reply_to) if reply_to else None))
        audit.record(db, ctx, "staff_msg.post", "staff_message", mid,
                     after={"to": to["id"], "kind": "task" if task else "message", "chars": len(body), "due": day})
    return _shape(db, ctx, [_one(db, ctx, mid)])[0]


def seen(db: Database, ctx: Context, message_id: str) -> dict:
    """The receiver's screen showed the conversation down to this message: everything that person sent up to it is
    seen, at the first time it was. Nothing in the conversation is marked for the writer himself."""
    ctx.require(PERM)
    with db.transaction():
        m = _one(db, ctx, message_id)
        other = m["from_user"] if m["to_user"] == ctx.user_id else m["to_user"]
        db.execute("UPDATE staff_messages SET seen_at=? WHERE org_id=? AND to_user=? AND from_user=? AND seen_at IS NULL"
                   " AND rowid<=(SELECT rowid FROM staff_messages WHERE id=?)",
                   (_now(), ctx.org_id, ctx.user_id, other, message_id))
    return summary(db, ctx)


def set_state(db: Database, ctx: Context, message_id: str, state) -> dict:
    """The person a task was given to finishes it, or opens it again if he pressed by mistake; its writer calls it
    off while it is open. A finished task is seen too: he cannot finish what he did not read."""
    ctx.require(PERM)
    if state not in STATES:
        raise ValidationFailed(msg("staff_msg.state_invalid"), code="state_invalid")
    with db.transaction():
        m = _one(db, ctx, message_id)
        now = _state(m)
        if now is None:
            raise ValidationFailed(msg("staff_msg.not_a_task"), code="not_a_task")
        receiver = m["to_user"] == ctx.user_id
        if receiver == (state == "cancelled"):
            raise Conflict(msg("staff_msg.cancel_writer_only" if receiver else "staff_msg.done_receiver_only"),
                           code="not_yours")
        if state != now:
            if now == "cancelled" or (now == "done" and state == "cancelled"):
                raise Conflict(msg("staff_msg.closed_already"), code="closed_already")
            at = _now()
            db.execute("UPDATE staff_messages SET done_at=?, cancelled_at=?, seen_at=CASE WHEN ? THEN"
                       " coalesce(seen_at, ?) ELSE seen_at END WHERE id=? AND org_id=?",
                       (at if state == "done" else None, at if state == "cancelled" else None,
                        int(receiver), at, message_id, ctx.org_id))
            audit.record(db, ctx, "staff_msg.state", "staff_message", message_id,
                         before={"state": now}, after={"state": state})
    return _shape(db, ctx, [_one(db, ctx, message_id)])[0]
