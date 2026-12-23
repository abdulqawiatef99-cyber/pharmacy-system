"""Organizations, users, memberships, sessions, entitlements."""
from __future__ import annotations

import ipaddress
import json
from datetime import datetime, timedelta, timezone

from ..db import Database, new_id
from . import audit, notify, security
from .messages import msg
from .errors import Conflict, Forbidden, NotFound, Unauthorized, ValidationFailed
from dataclasses import replace

from .permissions import APPROVER_ROLES, DEFAULT_ROLES, OWNER_DECISION, PERMISSIONS, ROLES_VERSION, PIN_LOGIN_ROLES, PIN_SESSION_PERMISSIONS, Context

SESSION_TTL = timedelta(hours=12)
SESSION_IDLE = timedelta(hours=2)
# Wrong passwords/PINs only WARN the owner and managers (this many within this window); they never lock an
# account (owner decision 02/12, docs/SECURITY.md). The users columns failed_logins, locked_until, pin_failed and
# pin_locked_until are left over from an early schema: no code reads or raises them, on purpose (review d-security 4;
# a password reset still zeroes the first two). Dropping them would need a new migration; they stay unused instead.
FAILED_SIGN_IN_WARN_AT = 5
FAILED_SIGN_IN_WARN_WINDOW = timedelta(minutes=15)

DEFAULT_FEATURES = ("catalog", "purchasing", "inventory", "sales", "counting", "procurement",
                    "recalls", "safety", "dataimport")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def parse_iso(s: str) -> datetime:
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)


# --------------------------------------------------------------------------
def create_organization(db: Database, *, name: str, org_type: str = "pharmacy",
                        branch_name: str = "الفرع الرئيسي", owner_username: str,
                        owner_full_name: str, owner_password: str) -> dict:
    """Bootstrap a tenant: org + main branch + default roles + owner user."""
    problems = security.check_password_policy(owner_password, owner_username)
    if problems:
        raise ValidationFailed("؛ ".join(problems))
    with db.transaction():
        org_id, branch_id = new_id(), new_id()
        db.execute("INSERT INTO organizations (id, org_type, name) VALUES (?,?,?)",
                   (org_id, org_type, name))
        db.execute("INSERT INTO branches (id, org_id, name) VALUES (?,?,?)",
                   (branch_id, org_id, branch_name))
        role_ids = {}
        for code, (role_name, perms, max_disc) in DEFAULT_ROLES.items():
            rid = new_id()
            role_ids[code] = rid
            db.execute("INSERT INTO roles (id, org_id, code, name, permissions, is_system, max_discount_bp)"
                       " VALUES (?,?,?,?,?,1,?)", (rid, org_id, code, role_name, json.dumps(perms), max_disc))
        db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?, 'roles_version', ?)",
                   (org_id, ROLES_VERSION))
        for feature in DEFAULT_FEATURES:
            db.execute("INSERT INTO org_entitlements (org_id, feature) VALUES (?,?)",
                       (org_id, feature))
        user_id = _insert_user(db, owner_username, owner_full_name, owner_password)
        db.execute("INSERT INTO memberships (id, user_id, org_id, role_id) VALUES (?,?,?,?)",
                   (new_id(), user_id, org_id, role_ids["owner"]))
        audit.record(db, None, "org.create", "organization", org_id,
                     after={"name": name, "type": org_type}, org_id=org_id, user_id=user_id)
    return {"org_id": org_id, "branch_id": branch_id, "owner_user_id": user_id,
            "role_ids": role_ids}


def _insert_user(db: Database, username: str, full_name: str, password: str) -> str:
    username = username.strip()
    if not username or len(username) < 3:
        raise ValidationFailed("اسم المستخدم قصير")
    if db.one("SELECT 1 FROM users WHERE username=?", (username,)):
        raise Conflict("اسم المستخدم مستخدم بالفعل")
    uid = new_id()
    db.execute("INSERT INTO users (id, username, full_name, password_hash) VALUES (?,?,?,?)",
               (uid, username, full_name.strip(), security.hash_password(password)))
    return uid


def add_user(db: Database, ctx: Context, *, username: str, full_name: str, password: str,
             role_code: str, branch_id: str | None = None) -> str:
    ctx.require("users.manage")
    problems = security.check_password_policy(password, username)
    if problems:
        raise ValidationFailed("؛ ".join(problems))
    with db.transaction():
        role = db.one("SELECT id FROM roles WHERE org_id=? AND code=?", (ctx.org_id, role_code))
        if not role:
            raise NotFound("الدور غير موجود")
        if branch_id and not db.one("SELECT 1 FROM branches WHERE id=? AND org_id=?",
                                    (branch_id, ctx.org_id)):
            raise NotFound("الفرع غير موجود")
        uid = _insert_user(db, username, full_name, password)
        db.execute("INSERT INTO memberships (id, user_id, org_id, role_id, branch_id)"
                   " VALUES (?,?,?,?,?)", (new_id(), uid, ctx.org_id, role["id"], branch_id))
        audit.record(db, ctx, "user.create", "user", uid,
                     after={"username": username, "role": role_code, "branch_id": branch_id})
    return uid


# --------------------------------------------------------------------------
def login(db: Database, username: str, password: str, *, org_id: str | None = None,
          ip: str | None = None, user_agent: str | None = None) -> dict:
    """Authenticate before applying any failed-attempt policy."""
    generic = Unauthorized(msg("auth.invalid_credentials"), code="invalid_credentials")
    user = db.one("SELECT * FROM users WHERE username=?", (username.strip(),))
    if user is None:
        security.dummy_verify(password)
        raise generic
    memberships = db.all(
        "SELECT m.org_id FROM memberships m JOIN organizations o ON o.id=m.org_id"
        " WHERE m.user_id=? AND m.is_active=1 AND o.status='active'", (user["id"],))
    orgs = [m["org_id"] for m in memberships]
    if not security.verify_password(password, user["password_hash"]):
        _failed_password(db, user, orgs, ip)
        raise generic
    if not user["is_active"]:
        raise generic
    if not orgs:
        raise Forbidden("المستخدم غير مرتبط بأي صيدلية فعالة")
    if org_id is None:
        if len(orgs) > 1:
            raise ValidationFailed("اختر الصيدلية", code="org_required", details={"orgs": orgs})
        org_id = orgs[0]
    elif org_id not in orgs:
        raise generic

    with db.transaction():
        new_hash = security.hash_password(password) if security.needs_rehash(user["password_hash"]) else None
        changed = db.execute("UPDATE users SET password_hash=coalesce(?, password_hash)"
                             " WHERE id=? AND password_hash=? AND is_active=1",
                             (new_hash, user["id"], user["password_hash"]))
        if not changed.rowcount or not db.one(
                "SELECT 1 FROM memberships m JOIN organizations o ON o.id=m.org_id"
                " WHERE m.user_id=? AND m.org_id=? AND m.is_active=1 AND o.status='active'",
                (user["id"], org_id)):
            raise generic
        return _new_session(db, user["id"], org_id, ip, user_agent, "auth.login")


def _failed_password(db: Database, user, orgs: list[str], ip: str | None) -> None:
    cutoff = iso(utcnow() - FAILED_SIGN_IN_WARN_WINDOW)
    with db.transaction():
        if not orgs:
            audit.record(db, None, "auth.login_failed", "user", user["id"], after={"ip": ip})
        for org_id in orgs:
            ctx = Context(user_id=None, org_id=org_id, branch_id=None, ip=ip)
            audit.record(db, ctx, "auth.login_failed", "user", user["id"])
            # counted per account from every source: 4 tries from each of several addresses never reached the
            # warning (review d-security 5). The account itself is never locked (owner 02/12)
            recent = db.all("SELECT 1 FROM audit_log WHERE org_id=? AND entity_type='user' AND entity_id=?"
                            " AND action='auth.login_failed' AND at>=? LIMIT ?",
                            (org_id, user["id"], cutoff, FAILED_SIGN_IN_WARN_AT))
            if len(recent) == FAILED_SIGN_IN_WARN_AT and not db.one(
                    "SELECT 1 FROM notifications WHERE org_id=? AND created_at>=?"
                    " AND kind='failed_sign_in' AND entity_id=?", (org_id, cutoff, user["id"])):
                notify.emit(db, ctx, "failed_sign_in", "warning", "محاولات دخول خاطئة متكررة",
                            user["username"], "user", user["id"])


def _new_session(db: Database, user_id: str, org_id: str, ip: str | None, user_agent: str | None,
                 action: str, *, auth_method: str = "password") -> dict:
    """Call inside a transaction."""
    now = utcnow()
    token = security.new_token()
    expires = now + SESSION_TTL
    db.execute("INSERT INTO sessions (id, token_hash, user_id, org_id, created_at, expires_at,"
               " last_seen_at, ip, user_agent, auth_method) VALUES (?,?,?,?,?,?,?,?,?,?)",
               (new_id(), security.token_hash(token), user_id, org_id, iso(now),
                iso(expires), iso(now), ip, (user_agent or "")[:200], auth_method))
    audit.record(db, None, action, "user", user_id, after={"ip": ip}, org_id=org_id, user_id=user_id)
    return {"token": token, "expires_at": iso(expires), "org_id": org_id}


def resolve_session(db: Database, token: str, ip: str | None = None) -> Context:
    if not token:
        raise Unauthorized(msg("auth.sign_in_first"))
    row = db.one(
        "SELECT s.*, u.is_active AS user_active, m.role_id, m.branch_id, m.is_active AS m_active,"
        " o.status AS org_status FROM sessions s"
        " JOIN users u ON u.id=s.user_id"
        " JOIN memberships m ON m.user_id=s.user_id AND m.org_id=s.org_id"
        " JOIN organizations o ON o.id=s.org_id"
        " WHERE s.token_hash=?", (security.token_hash(token),))
    now = utcnow()
    if (row is None or row["revoked_at"] or parse_iso(row["expires_at"]) <= now
            or parse_iso(row["last_seen_at"]) + SESSION_IDLE <= now
            or not row["user_active"] or not row["m_active"] or row["org_status"] != "active"):
        raise Unauthorized(msg("auth.session_expired"), code="session_expired")
    access = effective_access(db, row["org_id"], row["user_id"])
    if row["auth_method"] == "pin":
        if access["role_code"] not in PIN_LOGIN_ROLES:
            raise Unauthorized(msg("auth.password_sign_in"), code="session_expired")
        # what the PIN cut takes away from this person's own rights: a refusal on one of these is «sign in with
        # your password», not «ask the owner» (full review 15/12, UI P1-3)
        pin_cut = frozenset(access["permissions"] - PIN_SESSION_PERMISSIONS)
        access["permissions"] &= PIN_SESSION_PERMISSIONS
        access["max_discount_bp"] = 0
    else:
        pin_cut = frozenset()
    branch_id = row["branch_id"]
    if branch_id is None:
        b = db.one("SELECT id FROM branches WHERE org_id=? AND is_active=1 ORDER BY created_at LIMIT 1",
                   (row["org_id"],))
        branch_id = b["id"] if b else None
    # throttle last_seen writes to once a minute
    if parse_iso(row["last_seen_at"]) + timedelta(minutes=1) <= now:
        with db.transaction():
            db.execute("UPDATE sessions SET last_seen_at=? WHERE id=?", (iso(now), row["id"]))
    return Context(user_id=row["user_id"], org_id=row["org_id"], branch_id=branch_id,
                   permissions=access["permissions"], ip=ip, role_code=access["role_code"],
                   max_discount_bp=access["max_discount_bp"], auth_method=row["auth_method"], pin_cut=pin_cut)


def logout(db: Database, token: str) -> None:
    with db.transaction():
        row = db.one("SELECT user_id, org_id, ip FROM sessions WHERE token_hash=? AND revoked_at IS NULL",
                     (security.token_hash(token),))
        db.execute("UPDATE sessions SET revoked_at=? WHERE token_hash=? AND revoked_at IS NULL",
                   (iso(utcnow()), security.token_hash(token)))
        if row:   # when someone left the program, next to auth.login (review d-security 6: shift disputes)
            audit.record(db, None, "auth.logout", "user", row["user_id"], after={"ip": row["ip"]},
                         org_id=row["org_id"], user_id=row["user_id"])


def end_network_sessions(db: Database) -> int:
    """End every session that arrived from a network address; the sessions from loopback stay. Called inside the
    caller's transaction when the https switch of the shop network changes.

    What stays is decided by the address and nothing else: 127.0.0.1 and its ipv4-mapped form. A window opened on this
    PC through the shop network's own address is a network session like a phone's, and ends with the phones; a session
    with no address recorded is not a connection from the network and stays.

    A Secure cookie is neither sent nor replaceable over the plain address, so a phone keeps the session it had on
    https while someone else signs in on the plain address, and brings it back when https returns: the owner's
    rights in the cashier's hand, with no sign-in (Codex on 886). No cookie arrives to say which session that is, so
    the switch itself ends them all and each phone signs in once. The switch belongs to this PC, not to one
    pharmacy on it, so there is no org filter."""
    def from_the_network(ip: str | None) -> bool:
        try:
            address = ipaddress.ip_address(ip or "")
        except ValueError:
            return False                  # not an address: no connection from the network
        return not (getattr(address, "ipv4_mapped", None) or address).is_loopback
    ended = [r["id"] for r in db.all("SELECT id, ip FROM sessions WHERE revoked_at IS NULL")
             if from_the_network(r["ip"])]
    now = iso(utcnow())
    for sid in ended:
        db.execute("UPDATE sessions SET revoked_at=? WHERE id=?", (now, sid))
    return len(ended)


def change_password(db: Database, ctx: Context, old: str, new: str, *, keep_token: str | None = None) -> None:
    user = db.one("SELECT * FROM users WHERE id=?", (ctx.user_id,))
    if not security.verify_password(old, user["password_hash"]):
        raise ValidationFailed(msg("auth.current_password_wrong_full"))
    problems = security.check_password_policy(new, user["username"])
    if problems:
        raise ValidationFailed("؛ ".join(problems))
    with db.transaction():
        db.execute("UPDATE users SET password_hash=?, password_changed_at=? WHERE id=?",
                   (security.hash_password(new), iso(utcnow()), ctx.user_id))
        # revoke every other session of this user; the one that changed its own password stays (#M-066)
        if keep_token:
            db.execute("UPDATE sessions SET revoked_at=? WHERE user_id=? AND revoked_at IS NULL"
                       " AND token_hash<>?", (iso(utcnow()), ctx.user_id, security.token_hash(keep_token)))
        else:
            db.execute("UPDATE sessions SET revoked_at=? WHERE user_id=? AND revoked_at IS NULL",
                       (iso(utcnow()), ctx.user_id))
        audit.record(db, ctx, "user.password_change", "user", ctx.user_id)


def me(db: Database, ctx: Context) -> dict:
    u = db.one("SELECT id, username, full_name FROM users WHERE id=?", (ctx.user_id,))
    o = db.one("SELECT id, name, org_type FROM organizations WHERE id=?", (ctx.org_id,))
    from . import people
    r = db.one("SELECT name FROM roles WHERE org_id=? AND code=?", (ctx.org_id, ctx.role_code))
    has_pin = bool(db.one("SELECT pin_hash FROM users WHERE id=?", (ctx.user_id,))["pin_hash"])
    return {"user": dict(u), "organization": dict(o), "branch_id": ctx.branch_id,
            "permissions": sorted(ctx.permissions), "role": ctx.role_code,
            "role_name": r["name"] if r else None, "max_discount_bp": ctx.max_discount_bp,
            "has_pin": has_pin, "prefs": people.get_prefs(db, ctx.user_id)}


# --------------------------------------------------------------------------
def require_feature(db: Database, ctx: Context, feature: str) -> dict:
    row = db.one("SELECT * FROM org_entitlements WHERE org_id=? AND feature=?",
                 (ctx.org_id, feature))
    if not row or not row["enabled"] or (
            row["valid_until"] and row["valid_until"] < iso(utcnow())):
        raise Forbidden("هذه الأداة غير مفعّلة في اشتراكك", code="feature_disabled",
                        details={"feature": feature})
    return json.loads(row["limits_json"])


def check_usage(db: Database, ctx: Context, feature: str, amount: int = 1) -> None:
    """Raise if using `amount` more would exceed the monthly limit (no write)."""
    limits = require_feature(db, ctx, feature)
    monthly = limits.get("monthly")
    if monthly is None:
        return
    row = db.one("SELECT used FROM usage_counters WHERE org_id=? AND feature=? AND period=?",
                 (ctx.org_id, feature, utcnow().strftime("%Y-%m")))
    if (row["used"] if row else 0) + amount > monthly:
        raise Forbidden("وصلت للحد الشهري لهذه الخدمة", code="usage_limit",
                        details={"feature": feature, "limit": monthly})


def consume_usage(db: Database, ctx: Context, feature: str, amount: int = 1) -> int:
    """Atomically count usage of a metered feature (e.g. AI extractions)
    against its monthly limit. Raises Forbidden when the limit would be exceeded."""
    limits = require_feature(db, ctx, feature)
    period = utcnow().strftime("%Y-%m")
    with db.transaction():
        row = db.one("SELECT used FROM usage_counters WHERE org_id=? AND feature=? AND period=?",
                     (ctx.org_id, feature, period))
        used = (row["used"] if row else 0) + amount
        monthly = limits.get("monthly")
        if monthly is not None and used > monthly:
            raise Forbidden("وصلت للحد الشهري لهذه الخدمة", code="usage_limit",
                            details={"feature": feature, "limit": monthly})
        db.execute("INSERT INTO usage_counters (org_id, feature, period, used) VALUES (?,?,?,?)"
                   " ON CONFLICT(org_id, feature, period) DO UPDATE SET used=excluded.used",
                   (ctx.org_id, feature, period, used))
    return used


def set_entitlement(db: Database, org_id: str, feature: str, *, enabled: bool = True,
                    limits: dict | None = None, operator: str = "platform") -> None:
    """Platform-operator only (CLI / future admin console). Deliberately takes
    no tenant Context: a pharmacy owner must never be able to grant himself
    features or raise his own limits. Not exposed through the tenant API."""
    with db.transaction():
        db.execute("INSERT INTO org_entitlements (org_id, feature, enabled, limits_json)"
                   " VALUES (?,?,?,?) ON CONFLICT(org_id, feature) DO UPDATE SET"
                   " enabled=excluded.enabled, limits_json=excluded.limits_json",
                   (org_id, feature, int(enabled), json.dumps(limits or {})))
        audit.record(db, None, "entitlement.set", "entitlement", feature,
                     after={"enabled": enabled, "limits": limits, "operator": operator},
                     org_id=org_id)


# -------------------------------------------------------------------------- roles & access
def effective_access(db: Database, org_id: str, user_id: str) -> dict:
    """(role defaults ∪ grants) − denies. The owner always has everything."""
    m = db.one("SELECT m.perm_grants, m.perm_denies, m.max_discount_bp m_disc, r.code, r.permissions,"
               " r.max_discount_bp r_disc FROM memberships m JOIN roles r ON r.id=m.role_id"
               " WHERE m.org_id=? AND m.user_id=?", (org_id, user_id))
    if m is None:
        return {"permissions": frozenset(), "role_code": None, "max_discount_bp": 0}
    if m["code"] == "owner":
        return {"permissions": frozenset(PERMISSIONS), "role_code": "owner", "max_discount_bp": 10000}
    base = set(json.loads(m["permissions"]))
    perms = (base | set(json.loads(m["perm_grants"]))) - set(json.loads(m["perm_denies"]))
    disc = m["m_disc"] if m["m_disc"] is not None else m["r_disc"]
    return {"permissions": frozenset(p for p in perms if p in PERMISSIONS), "role_code": m["code"],
            "max_discount_bp": int(disc or 0)}


def sync_system_roles(db: Database) -> int:
    """Bring the built-in roles of every pharmacy to the current defaults, once per
    ROLES_VERSION. Per-person exceptions and changed discount limits are kept."""
    changed = 0
    for o in db.all("SELECT id FROM organizations"):
        v = db.one("SELECT value FROM org_settings WHERE org_id=? AND key='roles_version'", (o["id"],))
        if v and v["value"] == ROLES_VERSION:
            continue
        first = v is None
        with db.transaction():
            for code, (name, perms, disc) in DEFAULT_ROLES.items():
                r = db.one("SELECT id, is_system FROM roles WHERE org_id=? AND code=?", (o["id"], code))
                if r is None:
                    db.execute("INSERT INTO roles (id, org_id, code, name, permissions, is_system,"
                               " max_discount_bp) VALUES (?,?,?,?,?,1,?)",
                               (new_id(), o["id"], code, name, json.dumps(perms), disc))
                elif r["is_system"]:
                    db.execute("UPDATE roles SET name=?, permissions=? WHERE id=?",
                               (name, json.dumps(perms), r["id"]))
                    if first:
                        db.execute("UPDATE roles SET max_discount_bp=? WHERE id=?", (disc, r["id"]))
            db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?, 'roles_version', ?)"
                       " ON CONFLICT(org_id, key) DO UPDATE SET value=excluded.value", (o["id"], ROLES_VERSION))
            audit.record(db, None, "roles.sync", "organization", o["id"],
                         after={"version": ROLES_VERSION}, org_id=o["id"])
        changed += 1
    return changed


def with_approval(db: Database, ctx: Context, approver_id: str, pin: str, *, allow_self: bool = False) -> Context:
    """The owner or a manager typed his PIN on this screen: the request may use his
    permissions. Visibility (ctx.can) stays the actor's own."""
    from . import people
    if approver_id == ctx.user_id and not allow_self:
        raise ValidationFailed("يجب أن تكون الموافقة من شخص آخر")
    access = effective_access(db, ctx.org_id, approver_id)
    if access["role_code"] not in APPROVER_ROLES:
        raise Forbidden("الموافقة من المالك أو المدير فقط", code="approver_invalid")
    people.verify_approval_pin(db, ctx, approver_id, pin)
    lent = access["permissions"] | ({OWNER_DECISION} if access["role_code"] == "owner" else set())
    return replace(ctx, approver_id=approver_id, approver_permissions=lent,
                   approver_discount_bp=access["max_discount_bp"])
