"""Atomic replay protection for synchronous database-only operations.

Callers must authorize the current actor before invoking this helper. The action
and response serialization must be synchronous, with no await or external side
effects. Used by manual cash movements and customer collections.
"""
from __future__ import annotations

import threading
import time
from collections.abc import Callable

from .errors import Conflict, Forbidden, ValidationFailed
from .permissions import Context
from ..db import Database

TTL_DAYS = 7
# A money POST sent WITHOUT an Idempotency-Key (a client other than the program's screen) gets a key made from
# its own content: the same request from the same person within this many seconds is a double submit and is
# replayed instead of posted twice (the screen does the same with its 4-second key, app.js ONCE_MS). After the
# window an identical request is a new one (review a-money item 9).
AUTO_KEY_SECONDS = 10
# A key from a client is at most this long (longer ones are never stored). A server-made key is longer, so no
# client key can ever be taken for one, whatever it starts with (Codex P1 on #558).
MAX_CLIENT_KEY = 100
AUTO_PREFIX = "server-auto-key:"


def auto_key(request_hash: str) -> str:
    """Padded past the longest client key: never one a client could have sent."""
    return f"{AUTO_PREFIX}{request_hash}".ljust(MAX_CLIENT_KEY + 1, "~")


def is_auto(key: str) -> bool:
    return key.startswith(AUTO_PREFIX) and len(key) > MAX_CLIENT_KEY


def stale(hit, key: str) -> bool:
    """Is this a server-made key's STORED ANSWER, older than the window? The caller selects the row with
    `, created_at < strftime('%Y-%m-%dT%H:%M:%fZ','now', ?) AS stale` (bound to -AUTO_KEY_SECONDS). A
    reservation whose outcome is unknown (status 0: saved, but its answer was not stored) is not this case: it
    keeps its own refusal, so a retry is refused and never re-run (Codex P1 on #558)."""
    return bool(hit) and is_auto(key) and bool(hit["status"]) and bool(hit["stale"])


def refuse_duplicate(key: str) -> None:
    """A money POST that carries no key of its own is recognised by its content: the same content sent again is
    the same movement. Inside the window the first answer is replayed; after it the retry is refused here and
    nothing is posted (Codex C1: forgetting the record after ten seconds let a retried payout post twice)."""
    if is_auto(key):
        raise Conflict("الحركة دي اتسجلت قبل كده بنفس المبلغ والسبب ومش هتتسجل تاني"
                       " — لو دي حركة جديدة اكتب سبب مختلف", code="duplicate_request")


# Old replay records are removed at most this often per database (and once a day by retention.clean). The table
# has no index on created_at, so the clean-up reads every stored answer: on every fresh keyed POST that was a
# whole-table scan under the write lock to delete nothing (Codex audit M2-25, 19/11).
PRUNE_EVERY_SECONDS = 3600
_pruned_at: dict[str, float] = {}
_prune_lock = threading.Lock()


def prune(db: Database, ttl_days: int = TTL_DAYS, *, force: bool = False) -> int:
    """Delete the replay records older than `ttl_days`, of every pharmacy; returns how many. Call it inside the
    caller's write transaction. Unless forced it does nothing when this database was cleaned within the hour: a
    record then lives up to an hour longer than its days, which only lengthens the protection."""
    now = time.monotonic()
    with _prune_lock:
        last = _pruned_at.get(str(db.path))
        if not force and last is not None and now - last < PRUNE_EVERY_SECONDS:
            return 0
        _pruned_at[str(db.path)] = now
    return db.execute("DELETE FROM idempotency_keys WHERE created_at < datetime('now', ?)",
                      (f"-{ttl_days} days",)).rowcount


def run(db: Database, ctx: Context, *, key: str, method: str, path: str,
        request_hash: str, ttl_days: int,
        action: Callable[[], tuple[int, str]], replay_only: bool = False) -> tuple[int, str, bool]:
    """Return (status, JSON text, replayed); commit action + cache as one unit.

    BEGIN IMMEDIATE serializes the lookup and write across connections/processes,
    not just one Python lock. Empty/oversized keys preserve legacy no-cache
    behavior (an empty key never comes from the cash route: it sends an auto_key), but
    response-generation failure still rolls back the cash write.
    """
    use_key = bool(key) and (len(key) <= MAX_CLIENT_KEY or is_auto(key))
    with db.transaction():
        if use_key:
            hit = db.one("SELECT request_hash, status, response,"
                         " created_at < strftime('%Y-%m-%dT%H:%M:%fZ','now',?) AS stale FROM idempotency_keys"
                         " WHERE org_id=? AND user_id=? AND key=?",
                         (f"-{AUTO_KEY_SECONDS} seconds", ctx.org_id, ctx.user_id, key))
            if hit:
                if hit["request_hash"] != request_hash:
                    raise ValidationFailed("نفس مفتاح الطلب استُخدم لطلب مختلف",
                                           code="idempotency_mismatch")
                if stale(hit, key):
                    refuse_duplicate(key)
                return hit["status"], hit["response"], True
        if replay_only:
            raise Forbidden("الموافقة استُخدمت بالفعل", code="approval_used")
        status, response = action()
        if use_key:
            prune(db, ttl_days)
            db.execute("INSERT INTO idempotency_keys (org_id, user_id, key, method, path,"
                       " request_hash, status, response) VALUES (?,?,?,?,?,?,?,?)",
                       (ctx.org_id, ctx.user_id, key, method, path,
                        request_hash, status, response))
        return status, response, False
