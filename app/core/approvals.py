"""Short-lived authorization for a supervisor's on-screen approval.

A challenge comes from a permission refusal and identifies the exact request
(method, path, permission) the supervisor sees, for reads and writes alike: a
grant is only issued against one. A write grant may authorize that write once.
"""
from __future__ import annotations

import hashlib
import re
import secrets
import threading
import time
from dataclasses import dataclass, replace

from .errors import Forbidden, ValidationFailed
from .messages import msg
from .permissions import APPROVER_ROLES, OWNER_DECISION, PASSWORD_SESSION_PERMISSIONS, Context

TTL_SECONDS = 90
# An invoice someone else sold, opened by an approval, is read again while its return is made (its figures, the page drawn
# after the save). Reading one invoice that is on the screen already: the longer time opens nothing more.
INVOICE_TTL = 600
CHALLENGE_TTL = 300
MAX_GRANTS = 500
DISCOUNT = "discount"
CASH_REFUND = "sales.refund_other_method"
# SA-03: the courier-cash guard of the shift (close and open). The owner or a manager may pass it on his OWN shift
# with his own PIN typed fresh and a written reason, like the cash refund: alone at night there is nobody else.
COURIER_OVERRIDE = "cash.close"
COURIER_OVERRIDE_ACTIONS = frozenset({"POST /api/cash/close", "POST /api/cash/open"})
# The rights a return is saved with that are not asked for while its figures are only shown (nothing is written then)
SEEN_BEFORE_THE_SAVE = frozenset({"sales.return_late", "sales.return_restricted"})


@dataclass(frozen=True)
class Intent:
    operation: str
    fingerprint: str


@dataclass(frozen=True)
class Challenge:
    subject: tuple[str, str, str]
    action: str
    permission: str
    intent: Intent | None          # None for a read (GET): bound to its method, path and permission only
    until: float
    shown: tuple[str, int] | None = None      # the open invoice its box tells of, and its version then
    pin_confirmed: bool = False


@dataclass(frozen=True)
class Grant:
    subject: tuple[str, str, str]
    approver_id: str
    action: str
    perms: frozenset[str]
    until: float
    intent: Intent | None
    shown: tuple[str, int] | None = None
    used: bool = False


_lock = threading.Lock()
_grants: dict[str, Grant] = {}
_challenges: dict[str, Challenge] = {}


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _subject(ctx: Context, session: str) -> tuple[str, str, str]:
    return ctx.org_id, ctx.user_id, _digest(session)


def _store(entries: dict, value, now: float) -> str:
    for key in [k for k, entry in entries.items() if entry.until <= now]:
        del entries[key]
    if len(entries) >= MAX_GRANTS:
        del entries[min(entries, key=lambda key: entries[key].until)]
    token = secrets.token_urlsafe(32)
    entries[_digest(token)] = value
    return token


def clear() -> None:
    with _lock:
        _grants.clear()
        _challenges.clear()


def challenge(ctx: Context, session: str, action: str, permission: str, intent: Intent | None,
              shown: tuple[str, int] | None = None) -> str:
    now = time.monotonic()
    with _lock:
        return _store(_challenges, Challenge(_subject(ctx, session), action, permission, intent,
                                             now + CHALLENGE_TTL, shown), now)


def eligible(ctx: Context, perm: str) -> bool:
    """May the box lend this at all? Never one of the four rights only a password session holds, whoever types his
    PIN. The owner's own money decision is asked for on a password session only."""
    if perm == OWNER_DECISION:
        return ctx.auth_method != "pin"
    return perm not in PASSWORD_SESSION_PERMISSIONS


def holds(access: dict, perm: str, discount_bp: int = 0) -> bool:
    """Does this approver (his `effective_access`) really have what the box asks for? For a discount: a limit of his
    own that covers the rate."""
    if perm == DISCOUNT:
        return access["max_discount_bp"] >= discount_bp
    if perm == OWNER_DECISION:
        return access["role_code"] == "owner"
    return perm in access["permissions"]


def cash_refund_challenge_pending(ctx: Context, session: str) -> bool:
    subject, now = _subject(ctx, session), time.monotonic()
    with _lock:
        for entry in reversed(_challenges.values()):
            if entry.subject == subject and entry.until > now:
                return entry.permission == CASH_REFUND and not entry.pin_confirmed
    return False


def courier_override_challenge_pending(ctx: Context, session: str) -> bool:
    """The newest challenge of this session is the shift's courier-cash refusal, its PIN not yet typed."""
    subject, now = _subject(ctx, session), time.monotonic()
    with _lock:
        for entry in reversed(_challenges.values()):
            if entry.subject == subject and entry.until > now:
                return (entry.permission == COURIER_OVERRIDE and entry.action in COURIER_OVERRIDE_ACTIONS
                        and entry.intent is not None and not entry.pin_confirmed)
    return False


def issue(ctx: Context, session: str, approver_id: str, action: str, perm: str, *,
          challenge_token: str = "", previous: str | None = None) -> tuple[str, int]:
    now = time.monotonic()
    subject = _subject(ctx, session)
    perms = {perm}
    with _lock:
        # reads too (review d-security 2): a grant only for the refusal the server itself answered
        origin = _challenges.get(_digest(challenge_token))
        if origin is None:
            raise ValidationFailed(msg("approval.intent_required"), code="approval_intent_required")
        if origin.until <= now:
            # the manager typed the PIN after the cashier waited too long (review full-2026-12-04 M-067): say so
            raise ValidationFailed("انتهت مهلة طلب الموافقة (٥ دقائق)؛ افتح العملية وأعد الطلب",
                                   code="approval_challenge_expired")
        if ((origin.subject, origin.action, origin.permission) != (subject, action, perm)
                or (origin.intent is None) != action.startswith("GET ")):
            raise ValidationFailed(msg("approval.wrong_intent"),
                                   code="approval_challenge_mismatch")
        intent = origin.intent
        key = _digest(previous) if previous else None
        old = _grants.get(key)
        if (old and not old.used and old.until > now and (old.subject, old.approver_id, old.action, old.intent, old.shown)
                == (subject, approver_id, action, intent, origin.shown)):
            perms |= old.perms
            del _grants[key]
        ttl = INVOICE_TTL if intent is None and re.fullmatch(r"GET /api/sales/[^/]+", action) else TTL_SECONDS
        grant = Grant(subject, approver_id, action, frozenset(perms), now + ttl, intent, origin.shown)
        if intent is not None and (perm == CASH_REFUND
                                   or (perm == COURIER_OVERRIDE and action in COURIER_OVERRIDE_ACTIONS)):
            _challenges[_digest(challenge_token)] = replace(origin, pin_confirmed=True)
        return _store(_grants, grant, now), ttl


def apply(ctx: Context, session: str, token: str, action: str, access_of,
          *, intent: Intent | None = None) -> tuple[Context, bool]:
    """Validate and reserve the grant before the handler can start the write."""
    key = _digest(token)
    with _lock:
        grant = _grants.get(key)
        if grant is None or grant.until <= time.monotonic() or grant.subject != _subject(ctx, session):
            raise Forbidden("انتهت مدة الموافقة، اطلبها مرة أخرى", code="approval_expired")
        if grant.action != action or grant.intent != intent:
            raise Forbidden(msg("approval.mismatch"), code="approval_mismatch")
        access = access_of(grant.approver_id)
        if access["role_code"] not in APPROVER_ROLES:
            raise Forbidden("الموافقة من المالك أو المدير فقط", code="approver_invalid")
        perms = frozenset(p for p in grant.perms if p != DISCOUNT and eligible(ctx, p) and holds(access, p))
        if len(perms) + (DISCOUNT in grant.perms) != len(grant.perms):
            raise Forbidden(msg("approval.approver_invalid"), code="approver_invalid")
        if intent is not None and not grant.used:
            _grants[key] = replace(grant, used=True)
        authorized = replace(ctx, approver_id=grant.approver_id, approver_permissions=perms,
                             approver_discount_bp=access["max_discount_bp"] if DISCOUNT in grant.perms else 0, approved_on=grant.shown)
        return authorized, grant.used


def restore_for_next_permission(token: str) -> None:
    """The action refused another required permission before committing."""
    key = _digest(token)
    with _lock:
        grant = _grants.get(key)
        if grant and grant.used:
            _grants[key] = replace(grant, used=False)
