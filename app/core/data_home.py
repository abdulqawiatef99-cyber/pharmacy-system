"""«جهاز البيانات» (full review 15/12/2026, SA-01 phase 1): which PC holds the pharmacy's live data.

Every installed copy starts its own server on its own data folder, so a second PC (or an old copy, or a data
folder copied or restored onto another PC) can sell on data the main PC never sees. Phase 1 does not block a
sale; it makes the situation visible to everyone:

- The owner records this PC's Windows name as the pharmacy's data home, once, from this PC's own screen and
  with his password typed again (audited). It is stored in `org_settings` (key 'data_home'), so it travels
  with the data: the same database opened on another PC still names the main PC.
- A server whose own name differs shows a red line to every signed-in user, whatever their permissions.
- Nothing is recorded by itself: before the owner confirms, only `settings.manage` sees a line asking for it.

Phase 2 (refusing `sale.complete` on a server that is not the data home) is a separate item and ships locked.
"""
from __future__ import annotations

import json
import socket

from . import audit
from .errors import Forbidden, ValidationFailed
from .messages import msg
from .permissions import Context
from ..db import Database

KEY = "data_home"
MAX_NAME = 64


def this_pc() -> str:
    """This PC's name as Windows (or the OS) reports it. Compared without case: Windows names are not case
    sensitive and the same PC reports DESKTOP-X and desktop-x in different places."""
    try:
        return (socket.gethostname() or "").strip()[:MAX_NAME]
    except OSError:
        return ""


def get(db: Database, org_id: str) -> dict | None:
    r = db.one("SELECT value FROM org_settings WHERE org_id=? AND key=?", (org_id, KEY))
    if not r:
        return None
    try:
        v = json.loads(r["value"])
    except ValueError:
        return None
    if not isinstance(v, dict) or not str(v.get("name") or "").strip():
        return None
    return v


def same_pc(a: str, b: str) -> bool:
    return bool(a) and bool(b) and a.strip().casefold() == b.strip().casefold()


def status(db: Database, ctx: Context) -> dict:
    """What every screen needs to draw the line. Readable by any signed-in person (the PC names are not secret
    inside the pharmacy, and the cashier is the one who must see «this is not the main PC»)."""
    home = get(db, ctx.org_id)
    here = this_pc()
    out = {"home": home.get("name") if home else None, "this_pc": here,
           # a PC whose own name cannot be read is never called «another PC»: no false alarm on the main PC
           "other_pc": bool(home) and bool(here) and not same_pc(home.get("name", ""), here),
           "unset": home is None,
           "can_set": ctx.is_owner}
    return out


def confirm(db: Database, ctx: Context) -> dict:
    """The owner makes THIS PC the pharmacy's data home. The caller checks: password session, this PC's own
    screen, the password typed again. Changing it later (a new PC after a disk failure) is the same step, and
    the old name stays in the audit record."""
    if not ctx.is_owner:
        raise Forbidden(msg("data_home.owner_only"), code="data_home_owner_only")
    if ctx.auth_method != "password":
        raise Forbidden(msg("data_home.pin_session"), code="pin_session_limited")
    here = this_pc()
    if not here:
        raise ValidationFailed(msg("data_home.no_name"), code="data_home_no_name")
    before = get(db, ctx.org_id)
    value = {"name": here, "set_by": ctx.user_id, "set_at": audit_now()}
    with db.transaction():
        db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?,?,?) "
                   "ON CONFLICT(org_id, key) DO UPDATE SET value=excluded.value",
                   (ctx.org_id, KEY, json.dumps(value, ensure_ascii=False)))
        audit.record(db, ctx, "system.data_home", "org_settings", KEY,
                     before={"name": before.get("name")} if before else None, after={"name": here})
    return status(db, ctx)


OUTDATED_DAYS = 7
SEEN_FILE = "update_first_seen.json"


def outdated_days(data_dir, available: bool, now: float, *, known: bool = True) -> int:
    """How many whole days an update has been waiting on this PC without a break. The first time the channel
    has something this PC does not, the time is written next to the data (a small file, not the database: it
    describes this installation, not the pharmacy) and it is kept while updates keep waiting, however many
    newer releases come out meanwhile; it is cleared only when a check that really reached the channel says
    this PC is up to date (`known`), never because a check failed. A file that cannot be read
    or written counts as «seen now», so a read-only folder never shows a false «old»."""
    from pathlib import Path
    path = Path(data_dir) / SEEN_FILE
    try:
        seen = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        seen = None
    if not available:
        if not known:
            # the check itself failed (no internet, GitHub refused, no channel): nothing is learned, so the days
            # already counted stay as they are and the file is kept (review round 2)
            if isinstance(seen, dict) and isinstance(seen.get("at"), (int, float)) and seen["at"] <= now:
                return max(0, int((now - float(seen["at"])) // 86400))
            return 0
        try:
            path.unlink(missing_ok=True)      # a successful check says this PC is up to date
        except OSError:
            pass
        return 0
    if not isinstance(seen, dict) or not isinstance(seen.get("at"), (int, float)) or seen["at"] > now:
        try:
            path.write_text(json.dumps({"at": now}), encoding="utf-8")
        except OSError:
            pass
        return 0
    return max(0, int((now - float(seen["at"])) // 86400))


def audit_now() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
