"""«الجديد في التحديث»: what each update brought, in the lines written for the owner.

The owner, 23/12/2026: «التحديث الجديد كنا عايزين ان هو يبقى دايما يقول ايه اللي تم». The lines were shown before an
update is pressed and never after it. Nothing new is recorded for them: the update log beside the releases says when each
release was selected and which start was undone, and every release folder keeps its own docs/CHANGES_AR.md, so the lines
of an update are the ones its release has and the release before it does not. The one thing stored is the newest release
whose card each person closed.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import release_bootstrap as releases

from ..db import Database
from . import smart_update
from .permissions import APPROVER_ROLES, Context

KEY = "whats_new_read"          # org_settings: {user id: release id}, no database change
LAST = 10                       # the updates kept on the program's own page
_RELEASE = re.compile(r"[0-9a-f]{64}")


def _selected(home: Path, active: str) -> list[tuple[str, str]]:
    """[(release, when)] in the order they were selected, the one running now last. A start that failed put the program
    back by itself and is no update he had, nor is one taken back by hand; whatever follows the running release was taken
    back by a program that did not write it in the log yet."""
    try:
        text = (home / "update-log.jsonl").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    chain: list[tuple[str, str]] = []
    for line in text.splitlines():
        try:
            event = json.loads(line)
            release, step = str(event.get("release") or ""), event.get("step")
        except (ValueError, AttributeError):
            continue
        if not event.get("ok") or not _RELEASE.fullmatch(release):
            continue
        if step == "select":
            chain.append((release, str(event.get("at") or "")))
        elif step == "rollback" and chain and chain[-1][0] == release:
            chain.pop()
    while chain and chain[-1][0] != active:
        chain.pop()
    return chain


def _notes(root: Path) -> list[str]:
    try:
        return smart_update.notes_of(root)
    except ValueError:                  # a damaged file: this page is also the one that installs the next update
        return []


def updates(data_dir: Path, running: Path) -> list[dict]:
    """The last updates of this PC, the newest first: [{release, at, lines}]. `running`: the program's own folder, whose
    installer is what the first update replaced. A list that cannot be read makes no line look new."""
    home = smart_update.home_of(data_dir)
    try:
        active = (releases.read_state(home).get("active") or {}).get("id")
        base = releases.installer_root(running)
    except releases.ReleaseError:
        return []
    chain = _selected(home, active or "")
    roots = [base, *(releases.release_path(home, release) for release, _ in chain)]
    out = []
    for i in range(len(chain) - 1, max(-1, len(chain) - 1 - LAST), -1):
        before = set(_notes(roots[i]))
        out.append({"release": chain[i][0], "at": chain[i][1],
                    "lines": [n for n in _notes(roots[i + 1]) if n not in before] if before else []})
    return out


def _require(ctx: Context) -> None:
    """The owner, his managers, and whoever he gave the update to: the lines are written for them."""
    if ctx.role_code not in APPROVER_ROLES:
        ctx.require("settings.manage")


def _read(db: Database, org_id: str) -> dict:
    r = db.one("SELECT value FROM org_settings WHERE org_id=? AND key=?", (org_id, KEY))
    try:
        value = json.loads(r["value"]) if r else {}
    except ValueError:
        value = {}
    return value if isinstance(value, dict) else {}


def card(db: Database, ctx: Context, data_dir: Path, running: Path) -> dict:
    """What this person has not read yet: every update since the last card he closed, or the newest one alone when he never
    closed one. {} when there is nothing to say."""
    _require(ctx)
    done = updates(data_dir, running)
    read = _read(db, ctx.org_id).get(ctx.user_id)
    upto = next((i for i, u in enumerate(done) if u["release"] == read), 1)
    lines = [line for u in reversed(done[:upto]) for line in u["lines"]]
    return {"release": done[0]["release"], "at": done[0]["at"], "lines": lines} if lines else {}


def close(db: Database, ctx: Context, data_dir: Path, running: Path, release: str) -> None:
    """He closed the card. The release comes from the card itself, so a page left open since the update before never marks
    the new lines as read; one this PC never ran marks nothing."""
    _require(ctx)
    if release not in {u["release"] for u in updates(data_dir, running)}:
        return
    with db.transaction():
        value = json.dumps({**_read(db, ctx.org_id), ctx.user_id: release})
        db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?,?,?) ON CONFLICT(org_id, key)"
                   " DO UPDATE SET value=excluded.value", (ctx.org_id, KEY, value))
