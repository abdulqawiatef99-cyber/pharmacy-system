"""HTTP API (Starlette) + static PWA hosting.

Auth: opaque session token, sent either as an HttpOnly SameSite=Strict cookie
(browser/PWA) or as `Authorization: Bearer <token>` (future mobile app /
integrations). Cookie-authenticated state-changing requests must carry the
`X-Requested-With: pharm` header (CSRF defence; cross-site forms cannot set it).
All business rules and permission checks live in the service layer; routes
only translate HTTP <-> service calls.
"""
from __future__ import annotations

import asyncio
import base64
import functools
import hashlib
import json
import logging
import os
import re
import tempfile
import threading
import time
from collections import OrderedDict, defaultdict, deque
from collections.abc import Hashable
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from anyio import CapacityLimiter, to_thread
from starlette.applications import Starlette
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from .. import config as config_mod
from ..catalog import service as catalog
from ..catalog.normalize import pack_question
from ..catalog.last_price import add_last_prices
from ..core import accounts, login_attempts, approval_words, approvals, audit, idempotency, notify, people, uploads
from ..core.days import read_day_required
from ..core.errors import Conflict, DomainError, Forbidden, NotFound, Unauthorized, ValidationFailed
from ..core.expiry_rules import LAST_DAY
from ..core.messages import msg, translate
from .hostcheck import LOOPBACK, normalise_address     # one address form, so ::ffff:127.0.0.1 and 127.0.0.1 compare the same
from ..core.numbers import MAX_SAFE, whole_number
from ..core.permissions import PASSWORD_SESSION_PERMISSIONS, password_only
from ..finance import money, reconcile
from ..db import Database, new_id
from ..inventory import service as inventory
from ..purchasing import entry_settings
from ..purchasing.model import parse_expiry
from ..purchasing.service import Purchasing
from ..dataimport.estock_move import EstockMove
from ..dataimport.service import DataImport, template_xlsx
from ..safety.engine import SafetyEngine
from ..recalls.service import Recalls, extract_batches, held_back
from ..inventory.counting import Counting
from ..procurement.service import Procurement, import_consumption
from ..procurement import deadstock
from ..sales import registers
from ..sales.service import Sales
from ..sales.cash import CashDrawer, redact_summary
from ..printing import documents as print_docs
from ..printing import service as printing
from .hostcheck import address_kind, split_host, url_host
import html as _html

log = logging.getLogger("pharm.api")
WEB_DIR = Path(__file__).resolve().parent.parent / "web"


@functools.lru_cache(maxsize=256)
def _content_hash(path: Path, mtime_ns: int, size: int) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:10]


def _static_v(name: str) -> str:
    """/static/<name>?v=<content hash>, so a browser never keeps an old copy after an update.
    Keyed by mtime and size: a file replaced by an update gets a new hash without a restart (#85)."""
    path = WEB_DIR / name
    st = path.stat()
    return f"/static/{name}?v={_content_hash(path, st.st_mtime_ns, st.st_size)}"


# Shell assets referenced by index.html; each gets its content hash in the URL (#85).
SHELL_ASSETS = ("app.css", "app.js", "scan.js", "barcode-engine.js", "i18n-en.js", "manifest.json", "icon.svg")


def _web_build() -> str:
    """One id for the whole screen shell (index.html and its assets). An open tab compares the id it was loaded
    with against /api/health and asks for a reload when an update replaced the files (#153)."""
    parts = [_static_v(name) for name in SHELL_ASSETS]
    st = (WEB_DIR / "index.html").stat()
    parts.append(_content_hash(WEB_DIR / "index.html", st.st_mtime_ns, st.st_size))
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:12]


def _lan_addresses() -> list[str]:
    """The PC's own addresses on the shop's network, for the phone URL on the register screen.
    Only the ranges the Host check serves (#140 item 4): a VPN adapter (Radmin, 26.x) or a public address
    is never a phone URL, and printing one would hand the owner a URL the same build refuses."""
    import socket
    ips = set()
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sk:
            sk.connect(("10.255.255.255", 1))          # no packet is sent; picks the LAN interface
            ips.add(sk.getsockname()[0])
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    return sorted(ip for ip in ips if address_kind(ip) == "lan")


def _index_html() -> str:
    page = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    for name in SHELL_ASSETS:
        page = page.replace(f'"/static/{name}"', f'"{_static_v(name)}"')
    return page.replace("</head>", f'  <meta name="pharm-build" content="{_web_build()}">\n</head>', 1)
COOKIE = "pharm_sid"
# A phone that signed in over https keeps a Secure cookie, and a browser refuses to let a plain http response
# replace a Secure cookie of the same name (cookie integrity protection). So the two connections use two names:
# switching https off (or on) gives a clean sign-in instead of one that looks accepted and answers 401 after
# (Codex on 886). Logout clears both.
SECURE_COOKIE_SUFFIX = "_s"


def cookie_name(req: Request, base: str = COOKIE) -> str:
    """The name this connection writes."""
    return base + SECURE_COOKIE_SUFFIX if req.url.scheme == "https" else base


def cookie_read(req: Request, base: str = COOKIE) -> str | None:
    """The token this connection sent: its own name first, then the plain one (a phone that came from http)."""
    names = (base + SECURE_COOKIE_SUFFIX, base) if req.url.scheme == "https" else (base,)
    for n in names:
        v = req.cookies.get(n)
        if v:
            return v
    return None


def cookie_set(req: Request, resp, token: str, *, base: str = COOKIE, max_age: int, secure: bool) -> None:
    """Write this connection's name, and clear the other one in the same response.

    Without the clear a phone carries the session it had on the other connection: sign in over http, switch https
    on, sign in as someone else, switch it off, and the plain cookie from the first sign-in comes back — the old
    session, with no sign-in (review 886). A secure response can always delete a plain cookie; the other way round
    the browser may ignore it, and it does no harm there because a Secure cookie is never sent over http."""
    resp.set_cookie(cookie_name(req, base), token, httponly=True, samesite="strict", secure=secure,
                    max_age=max_age, path="/")
    other = base if req.url.scheme == "https" else base + SECURE_COOKIE_SUFFIX
    resp.delete_cookie(other, path="/")


def cookie_clear(resp) -> None:
    """Both names of the person's session, whichever connection this is: the phone never keeps a session it cannot
    use. Never the drawer's cookie: that one says which device this is, not who is signed in, and the owner binds a
    device and then signs out so that the cashier can sign in (Codex on 886)."""
    for n in (COOKIE, COOKIE + SECURE_COOKIE_SUFFIX):
        resp.delete_cookie(n, path="/")


MAX_JSON = 256 * 1024
# text or nothing, wherever they stand in a request. Not «phone» nor «notes»: the label's switches and the dispensing notes
# send other things under those names (independent review of 922)
TEXT_FIELDS = frozenset(("note", "reason", "batch_id", "item_id", "customer_id", "supplier_id", "category_id", "channel_id",
                         "invoice_no", "ref", "month", "shortage_reason", "zero_reason"))
MAX_UPLOAD_FILES = 3          # the most files one upload route takes (dead-stock report)
# A screen's table sent back for an Excel file (reports/export.py, up to MAX_ROWS rows): the range
# invoice list alone can hold 5,000 invoices, about 0.6 MB, so the general JSON limit is too small here.
MAX_EXPORT_JSON = 8 * 1024 * 1024
JSON_LIMITS = {"/api/export/xlsx": MAX_EXPORT_JSON}

# URL prefix -> entitlement. A tool switched off for a pharmacy answers 403
# without affecting the others.
FEATURE_PREFIXES = (("/api/sales", "sales"), ("/api/customers", "sales"), ("/receipt", "sales"),
                    ("/api/estock/sales", "sales"),       # returns against old E-Stock invoices (#358 Codex P2)
                    ("/api/cash", "sales"), ("/api/print", "sales"),
                    ("/api/purchases", "purchasing"), ("/api/imports", "dataimport"),
                    ("/api/counts", "counting"), ("/api/procurement", "procurement"),
                    ("/api/recalls", "recalls"), ("/api/safety", "safety"))
IDEMPOTENCY_TTL_DAYS = 7
# Money writes protected from a double submit even when the client sends no Idempotency-Key (review a-money
# item 9). The cash movements route (payouts) does the same inside its own handler.
AUTO_ONCE_PATHS = ("/api/supplier-returns", "/api/money/transfer", "/api/money/owner",
                   "/api/stock/expired-bulk-zero")      # one adjustment for many expired lots: never posted twice
# the account count under /api/money/accounts/{id}/count; a supplier payment (Codex P2, 10/12: its route carries the
# supplier's id, so it is matched by its two ends; without it a payment sent twice took the money twice); and a hand
# stock adjustment (Codex audit 10/12/2026 S2)
AUTO_ONCE_SUFFIXES = (("/api/money/accounts/", "/count"), ("/api/suppliers/", "/pay"), ("/api/items/", "/adjust"))


def auto_once(path: str) -> bool:
    """A money POST that is protected from a double submit even when the client sends no key (#M-058): two
    identical requests (a double click, a retrying non-browser client) must not move the money twice."""
    return path in AUTO_ONCE_PATHS or any(path.startswith(a) and path.endswith(b)
                                          for a, b in AUTO_ONCE_SUFFIXES)

# 'wasm-unsafe-eval' lets the browser compile the WebAssembly the bundled barcode reader is made of
# (app/web/vendor/zxing-wasm). It is narrower than 'unsafe-eval': it allows WebAssembly compilation and nothing
# else, so no string is ever run as JavaScript. Everything the reader loads is this program's own /static files.
CSP = ("default-src 'self'; img-src 'self' blob: data:; style-src 'self'; script-src 'self' 'wasm-unsafe-eval';"
       " object-src 'none'; frame-src 'self' blob:; base-uri 'none'; frame-ancestors 'none';"
       " form-action 'self'")
# Printable pages may be framed by the app itself: the cashier prints them from a hidden frame,
# which no pop-up blocker stops. Everything else stays unframeable.
PRINT_PAGES = ("/receipt/", "/return-receipt/", "/shift-report/", "/shift-slip/", "/supplier-return/", "/expired-request/", "/expired-register", "/early-request", "/labels")
CSP_PRINT = CSP.replace("frame-ancestors 'none'", "frame-ancestors 'self'")


def shift_slip_rows(counted: int | None, left: int | None) -> str:
    """The figures of the cashier's hand-over slip, in integer piasters. A shift closed before the float was
    recorded (float_left NULL) shows no float and no hand-over line, never a made-up 0.00 — the same condition the
    full report uses; an open shift says so instead of printing figures."""
    from ..sales.cash import _pounds
    if counted is None:
        return '<tr><td colspan="2">الشيفت ما زال مفتوحًا: اطبع الإيصال بعد إغلاقه</td></tr>'
    rows = f'<tr class="t"><td>ما عُدّ في الخزينة</td><td>{_pounds(counted)}</td></tr>'
    if left is not None:
        rows += (f'<tr><td>الفكة المتروكة للشيفت التالي</td><td>{_pounds(left)}</td></tr>'
                 f'<tr class="t"><td>المبلغ المسلَّم</td><td>{_pounds(counted - left)}</td></tr>')
    return rows


def _json_default(o):
    if isinstance(o, Decimal):
        return str(o)
    if hasattr(o, "__dict__"):
        return o.__dict__
    raise TypeError(type(o))


class J(JSONResponse):
    def render(self, content) -> bytes:
        return json.dumps(content, ensure_ascii=False, default=_json_default).encode("utf-8")


SHOWN_TYPES = frozenset(("application/pdf", "image/png", "image/jpeg", "image/webp"))
SHEET_ENDINGS = {"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx", "text/csv": ".csv"}


def _kept_file(data: bytes, mime: str) -> Response:
    """An uploaded file handed back: a picture or a PDF is shown, anything else is a download whatever type is stored
    beside it, named by that type and never by the name it was sent with."""
    if mime in SHOWN_TYPES:
        return Response(data, media_type=mime, headers={"Content-Disposition": "inline", "Cache-Control": "private, max-age=3600"})
    return Response(data, media_type="application/octet-stream",
                    headers={"Content-Disposition": f"attachment; filename=source{SHEET_ENDINGS.get(mime, '')}"})


SLOW_MS = 800                      # U2-10: a request slower than this is written to the server log
SLOW_LOG: deque = deque(maxlen=200)   # and kept here (newest last) for the «البرنامج» screen
_slow_logger = logging.getLogger("pharmacy.slow")


class SecurityHeaders(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        t0 = time.monotonic()
        resp = await call_next(request)
        ms = int((time.monotonic() - t0) * 1000)
        if ms > SLOW_MS:                 # the path only, never the query (a customer search carries a phone, #140)
            org = (request.scope.get("state") or {}).get("org_id")
            SLOW_LOG.append({"at": time.time(), "method": request.method, "path": request.url.path, "ms": ms,
                             "status": resp.status_code, "org_id": org})
            _slow_logger.warning("slow request %s %s %d ms", request.method, request.url.path, ms)
        printable = request.url.path.startswith(PRINT_PAGES)
        resp.headers.setdefault("Content-Security-Policy", CSP_PRINT if printable else CSP)
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["X-Frame-Options"] = "SAMEORIGIN" if printable else "DENY"
        resp.headers["Permissions-Policy"] = "camera=(self), microphone=(), geolocation=()"
        if request.url.path.startswith("/api/"):
            resp.headers["Cache-Control"] = "no-store"
        elif printable:
            # a receipt or a shift report carries the customer's name, phone and items: it is never left in the
            # browser's cache or its back/forward history on a shared counter PC
            resp.headers["Cache-Control"] = "no-store"
        elif request.url.path.startswith("/static/"):
            # Revalidate with the ETag on every load: no heuristic caching of an old app.js after an update (#85).
            resp.headers.setdefault("Cache-Control", "no-cache")
        return resp


class MobileHttpsRedirect:
    """A phone that opens the old plain address is sent to the same address on the https port (owner 21/12).

    Runs after the Host check, so the name it redirects to is one the program already answers, and before every
    route, so no screen, cookie or password is ever served in plain to the shop network. The device itself
    (loopback) is never touched: its port stays exactly as it is.

    One small page is served to the shop network in plain, on purpose: `/phone`, what the square code on the PC's
    screen opens. A phone that has not got the pharmacy's certificate yet can open nothing else, and there is no
    sign-in, no cookie and nothing of the pharmacy on it (app/core/phone_link.py)."""

    def __init__(self, app, mobile, link=None):
        self.app, self.mobile, self.link = app, mobile, link

    async def __call__(self, scope, receive, send):
        server = scope.get("server") or (None, None)
        lan = scope.get("type") == "http" and address_kind(server[0] if server else None) == "lan"
        if lan and self.link is not None:
            client = (scope.get("client") or ("",))[0]
            if client and client != server[0]:          # another device, not a window of this PC on its own address
                agent = next((v.decode("latin-1") for k, v in scope.get("headers") or () if k == b"user-agent"), "")
                self.link.note(client, agent)
        path = scope.get("path") or ""
        if lan and getattr(self.mobile, "active", False) and scope.get("scheme") != "https" \
                and path != "/phone" and not path.startswith("/phone/"):
            name = ""
            for k, v in scope.get("headers") or ():
                if k == b"host":
                    name = v.decode("latin-1")
                    break
            parsed = split_host(name)
            if parsed:
                target = f"https://{url_host(parsed[0])}:{self.mobile.port}{scope.get('path') or '/'}"
                query = scope.get("query_string") or b""
                if query:
                    target += "?" + query.decode("latin-1")
                code = 301 if scope.get("method") in ("GET", "HEAD") else 308
                body = f'<a href="{target}">{target}</a>'.encode("utf-8")
                await send({"type": "http.response.start", "status": code,
                            "headers": [(b"location", target.encode("latin-1")),
                                        (b"content-type", b"text/html; charset=utf-8"),
                                        (b"content-length", str(len(body)).encode()),
                                        (b"cache-control", b"no-store")]})
                await send({"type": "http.response.body", "body": body})
                return
        await self.app(scope, receive, send)


class RateLimiter:
    def __init__(self, limit: int, window_s: int, message: str = "محاولات كثيرة، انتظر دقيقة",
                 store: Path | None = None):
        self.limit, self.window, self.message = limit, window_s, message
        self.hits: dict[Hashable, deque[float]] = defaultdict(deque)
        self.lock = threading.Condition()   # a lock that can also wake a waiter (SD-04b: reserve below)
        self.waiting: dict[Hashable, int] = {}   # callers asleep on a full budget, per key (in memory only)
        self.failed: dict[Hashable, deque[float]] = {}   # attempts that were wrong, per key: they never free a slot
        # a login or PIN budget that forgets itself when the program restarts is not a budget: with a store the
        # attempts are kept in a small file under the data folder (track 10, security finding 2)
        self.store = Path(store) if store is not None else None
        self._load()

    def check(self, key: Hashable) -> None:
        if self.record(key):
            raise DomainError(self.message, code="rate_limited")

    MAX_KEYS = 4096
    MAX_WAITERS = 12     # how many callers may hold a thread waiting for a slot on one key

    def reserve(self, key: Hashable, wait_s: float = 0.0) -> bool:
        """Take one attempt from this key's budget in a single step under the lock (SD-04b). Two callers cannot
        both see the same free attempt, so a burst of parallel tries stops at the limit: asking with `blocked`
        and recording after the password was hashed let twelve parallel tries all reach the hash.
        `wait_s` lets a caller that finds the budget full wait for a slot that a right password frees."""
        deadline = time.monotonic() + wait_s
        with self.lock:
            while True:
                now = self._now()
                q = self.hits.get(key)
                if q is None:
                    if len(self.hits) >= self.MAX_KEYS:
                        self._drop_expired(now)
                        if len(self.hits) >= self.MAX_KEYS:
                            return False
                    q = self.hits[key] = deque()
                while q and now - q[0] > self.window:
                    q.popleft()
                if len(q) < self.limit:
                    q.append(now)
                    self._save()
                    return True
                wrong = self.failed.get(key)
                if wrong is not None:
                    while wrong and now - wrong[0] > self.window:
                        wrong.popleft()
                left = deadline - time.monotonic()
                if wrong or left <= 0 or self.waiting.get(key, 0) >= self.MAX_WAITERS:
                    return False
                self.waiting[key] = self.waiting.get(key, 0) + 1
                try:
                    self.lock.wait(min(left, 0.05))
                finally:
                    left_waiting = self.waiting.get(key, 1) - 1
                    if left_waiting > 0:
                        self.waiting[key] = left_waiting
                    else:
                        self.waiting.pop(key, None)

    def mark_failed(self, key: Hashable) -> None:
        """Remember that this key's last attempt was wrong. A budget full of wrong attempts is not going to free a
        slot, so `reserve` refuses at once instead of waiting: the ceiling is the protection, not the delay, and
        making a refused attempt wait turns a cheap attack into server work."""
        with self.lock:
            now = self._now()
            q = self.failed.get(key)
            if q is None:
                if len(self.failed) >= self.MAX_KEYS:
                    self._drop_expired_failed(now)
                    if len(self.failed) >= self.MAX_KEYS:
                        # this map only decides whether a refusal is instant or waits out the short deadline; the
                        # budget itself is `hits`, which is where the ceiling lives. At capacity the new key is not
                        # remembered, and no live key is dropped (M-121: dropping one hands a flooder a way to clear
                        # the marker it is aiming at).
                        self.lock.notify_all()
                        return
                q = self.failed[key] = deque()
            while q and now - q[0] > self.window:
                q.popleft()
            q.append(now)
            self._save()
            self.lock.notify_all()

    def has_failures(self, key: Hashable) -> bool:
        """Did this key already get an attempt wrong inside the window? Then its budget is full of wrong tries and
        a caller waiting for a slot is waiting for nothing: the ceiling is the protection, not the delay."""
        with self.lock:
            q = self.failed.get(key)
            if not q:
                return False
            now = self._now()
            while q and now - q[0] > self.window:
                q.popleft()
            return bool(q)

    def refund(self, key: Hashable) -> None:
        """Give back one attempt that was taken and never used: a right password, a crash, a cancelled request.
        A wrong password is NOT a refund - its attempt stays counted, which is what fills the budget."""
        with self.lock:
            q = self.hits.get(key)
            if q:
                q.pop()
                if not q:
                    self.hits.pop(key, None)
                self._save()
            self.lock.notify_all()

    def blocked(self, key: Hashable) -> bool:
        """At the limit right now? A read: it never counts as an attempt itself (SD-04 needs the check before
        the password is hashed, and hashing is what the attempt is counted for)."""
        with self.lock:
            q = self.hits.get(key)
            if not q:
                return False
            now = self._now()
            while q and now - q[0] > self.window:
                q.popleft()
            return len(q) >= self.limit

    def record(self, key: Hashable) -> bool:
        with self.lock:
            now = self._now()
            q = self.hits.get(key)
            if q is None:
                if len(self.hits) >= self.MAX_KEYS:
                    self._drop_expired(now)
                    if len(self.hits) >= self.MAX_KEYS:
                        # every slot holds a live counter: refuse the new key instead of forgetting an old one,
                        # which would hand a flooder a way to reset the counter it is aiming at (M-121)
                        return True
                q = self.hits[key] = deque()
            while q and now - q[0] > self.window:
                q.popleft()
            if len(q) >= self.limit:
                return True
            q.append(now)
            self._save()
            return False

    def _drop_expired(self, now: float) -> None:
        for k in [k for k, v in self.hits.items() if not v or now - v[-1] > self.window]:
            del self.hits[k]

    def _drop_expired_failed(self, now: float) -> None:
        for k in [k for k, v in self.failed.items() if not v or now - v[-1] > self.window]:
            del self.failed[k]

    def _now(self) -> float:
        # a kept budget counts in wall-clock seconds: time.monotonic() starts again at every restart
        return time.time() if self.store is not None else time.monotonic()

    def _load(self) -> None:
        if self.store is None or not self.store.exists():
            return
        try:
            data = json.loads(self.store.read_text("utf-8"))
        except (OSError, ValueError):
            return                       # unreadable: a fresh budget, never a lockout
        if isinstance(data, dict):
            rows = data.get("hits") or []
            wrong = data.get("failed") or []
        elif isinstance(data, list):
            rows, wrong = data, []       # a file written before the wrong-attempt markers were kept: counters only
        else:
            return                       # not rows: a fresh budget, never a crash on the way in
        now = self._now()
        for table, batch in ((self.hits, rows), (self.failed, wrong)):
            for row in batch:
                try:
                    ts, key = row
                    if isinstance(ts, bool) or not isinstance(ts, (int, float)):
                        continue
                    if isinstance(key, list):
                        key = tuple(key)
                    hash(key)            # an unhashable key is a damaged row, not a reason to refuse to start
                except (TypeError, ValueError):
                    continue             # one bad row must not throw away the good rows beside it
                if ts > now:
                    ts = now             # a row dated ahead (a clock set back) must not hold the budget open
                if now - float(ts) <= self.window:
                    table.setdefault(key, deque()).append(float(ts))
        self.hits = defaultdict(deque, {k: v for k, v in self.hits.items() if v})
        self.failed = {k: v for k, v in self.failed.items() if v}
        self._trim()                     # MAX_KEYS holds for what is loaded too, not only for what is saved

    def _trim(self) -> None:
        """A file edited to hold thousands of counters cannot grow the table without bound. The counters closest
        to expiring go first; the in-memory rule (M-121: at capacity a new key is refused, never an old one
        dropped) is unchanged for the running program."""
        for table in (self.hits, self.failed):
            if len(table) <= self.MAX_KEYS:
                continue
            order = sorted(table, key=lambda k: table[k][-1] if table[k] else 0.0)
            for k in order[:len(table) - self.MAX_KEYS]:
                del table[k]

    def _save(self) -> None:
        """One small file, replaced in one step: a power cut leaves the old one, never half of a new one."""
        if self.store is None:
            return
        try:
            self.store.parent.mkdir(parents=True, exist_ok=True)
            os.chmod(self.store.parent, 0o700)
            payload = {"hits": [[ts, list(k) if isinstance(k, tuple) else k]
                                for k, v in self.hits.items() for ts in v],
                       "failed": [[ts, list(k) if isinstance(k, tuple) else k]
                                  for k, v in self.failed.items() for ts in v]}
            side = self.store.with_name(self.store.name + ".tmp")
            side.write_text(json.dumps(payload), "utf-8")
            os.chmod(side, 0o600)        # the rows carry a username and an address: the owner's eyes only
            os.replace(side, self.store)
        except OSError:
            pass                         # a full disk must not lock a cashier out of the counter: memory still holds


def create_app(db: Database | None = None, settings: config_mod.Settings | None = None,
               purchasing: Purchasing | None = None, *, auto_backup: bool = False,
               mobile_https=None) -> Starlette:
    """`mobile_https` is the shop-network TLS listener (app.core.tls.MobileHttps): when it is there the phones are
    redirected to it, the cookie is Secure on it under its own name, and the network screen prints its address.
    Without it the program behaves exactly as before (the device, and a plain LAN when the owner turned that on)."""
    s = settings or config_mod.load()
    from ..core import backup as _backup
    # a file the backup screen read and the owner did not restore is a whole copy of the pharmacy database: it
    # goes at every start (review note 1)
    _backup.clear_restore_candidates(Path(s.data_dir))
    if db is None:
        s.data_dir.mkdir(parents=True, exist_ok=True)
        _backup.finish_interrupted_restore(Path(s.db_path))   # a restore cut by a power loss: one whole set
        db = Database(s.db_path)
        db.migrate()
    from ..core import phone_link
    phone = phone_link.PhoneLink()                # the square code that opens the program on a phone
    accounts.sync_system_roles(db)
    from ..catalog.search import backfill_search_keys, search as item_search
    backfill_search_keys(db)
    from ..dataimport import estock_party_fix      # update 1: customers / suppliers the move hid, once
    estock_party_fix.run(db)
    from ..catalog import alternatives as alts
    alts.backfill_ingredient_keys(db)
    from ..catalog import card as item_card
    item_card.ensure_default_categories(db)
    from ..sales import channels as pay_channels
    from ..sales.named import Typed
    pay_channels.ensure_defaults(db)
    from ..finance import expenses as fin
    fin.ensure_defaults(db)
    from ..core.autobackup import AutoBackup
    # the backups folder is read on every use: a folder chosen on the backup screen applies with no restart
    autob = AutoBackup(db, s.upload_dir, lambda: s.backup_path, s.data_dir, env_dir=s.backup_dir)
    purch = purchasing or Purchasing(db, s)
    dimp = DataImport(db)
    estock_move = EstockMove(db, s.data_dir)
    safety = SafetyEngine(db)
    recalls = Recalls(db)
    counting = Counting(db)
    password_workers = CapacityLimiter(2)
    security_dir = s.data_dir / "security"          # the attempt budgets outlive a restart (track 10, security 2)
    # SD-04a: the guessing budgets, and the account itself is never locked (owner decision 09/12 16:24). A wrong
    # password counts against the address it came from. Over the network the answer is a 429 at 5 on one
    # (address, account) and at 50 on the address alone. This PC itself is never locked out, but it is not left
    # without a ceiling either: 200 wrong passwords a minute, then a 429 that lifts by itself when the minute is
    # over - a brake, not a lock - so the person at the counter waits out a minute at worst. Without that ceiling
    # a local forwarder that adds no proxy header (`ssh -L`, `netsh interface portproxy`) is this PC and could
    # guess as fast as the disk allows.
    ip_password_failures = RateLimiter(50, 60, "محاولات دخول كثيرة من الشبكة دي، انتظر دقيقة",
                                       store=security_dir / "password_ip.json")
    loopback_failures = RateLimiter(200, 60, "محاولات كثيرة من الجهاز ده، انتظر دقيقة",
                                    store=security_dir / "password_loopback.json")
    # SD-04: the address alone punished the wrong person. Every cashier behind one router shared a single
    # budget, so a colleague's typos slowed the next cashier down. The budget is now per (address, account),
    # with the address kept as a ceiling above it: the pair budget stops a run on one account without
    # touching a colleague, and the ceiling stops a run that walks through the account list instead.
    password_pair_failures = RateLimiter(5, 60, "محاولات كثيرة على الحساب ده من الجهاز ده، انتظر دقيقة",
                                         store=security_dir / "password_pair.json")
    pin_limiter = RateLimiter(10, 60, store=security_dir / "pin.json")
    setup_limiter = RateLimiter(10, 60)
    approver_limiter = RateLimiter(20, 60, store=security_dir / "approver.json")
    # the current password typed in an open session (#134): 5 tries in 5 minutes per user, so an open
    # session cannot be used to guess the password at full speed
    reauth_limiter = RateLimiter(5, 300, "محاولات كثيرة لكلمة المرور، انتظر 5 دقائق")

    def _qlimit(req: Request, default: int, most: int) -> int:
        """?limit= as a whole number from 1 to `most`: "abc" is a 422, not a server error, and -1 is not
        SQLite's "no limit" (every row of the table)."""
        raw = req.query_params.get("limit") or default
        try:
            n = whole_number(raw)
        except (TypeError, ValueError):
            raise ValidationFailed(msg("api.limit_invalid"))
        return max(1, min(n, most))

    def client_ip(req: Request) -> str:
        return req.client.host if req.client else "?"

    def cookie_secure(req: Request, s) -> bool:
        """The Secure flag follows the connection: only an https one gets it.

        PHARM_COOKIE_SECURE is kept for an emergency but no longer forces the flag on a plain connection: a Secure
        cookie written over http is one no browser sends back, so the sign-in would look accepted and answer 401 —
        the same defect through another door (review 886). manage.py says at start-up when the override is set and
        cannot apply."""
        return req.url.scheme == "https"

    def direct_peer(req: Request) -> bool:
        """Nothing in front of us rewrote the address, so the peer is the real client and not a local proxy."""
        return not any(h in ("forwarded", "via", "x-real-ip") or h.startswith("x-forwarded-")
                       for h in req.headers)

    def own_pc(req: Request) -> bool:
        """This PC itself: a loopback peer with nothing in front of it. The guessing lock is on the network side
        (owner decision 09/12 16:24): over the network the answer is a 429 at 10 on one (address, account) and at
        50 on the address, and the account is never locked. The person standing at this machine is never locked
        out of his own program either, but his machine has a ceiling of 200 wrong passwords a minute, a brake
        that lifts by itself after a minute. A loopback peer that arrived behind a proxy header is a remote
        client and is refused like one; the test client stands in for this PC (as it already does in health)."""
        peer = normalise_address(client_ip(req))
        return (peer in LOOPBACK or peer == "testclient") and direct_peer(req)

    def approver_access(org_id: str, who: str) -> dict:
        """The approver's permissions now; nothing once he is disabled (#137: a token never outlives that)."""
        if not db.one("SELECT 1 FROM users u JOIN memberships m ON m.user_id=u.id AND m.org_id=?"
                      " WHERE u.id=? AND u.is_active=1 AND m.is_active=1", (org_id, who)):
            return {"permissions": frozenset(), "role_code": None, "max_discount_bp": 0}
        return accounts.effective_access(db, org_id, who)

    def ctx_of(req: Request):
        cached = getattr(req.state, "authorization_context", None)
        if cached is not None:
            return cached
        token = None
        auth = req.headers.get("authorization", "")
        if auth.lower().startswith("bearer "):
            token = auth[7:].strip()
        else:
            token = cookie_read(req)
            if token and req.method not in ("GET", "HEAD") and \
                    req.headers.get("x-requested-with") != "pharm":
                raise Unauthorized("طلب غير موثّق", code="csrf")
        if not token:
            raise Unauthorized(msg("auth.sign_in_first"))
        ctx = accounts.resolve_session(db, token, ip=client_ip(req))
        peer = client_ip(req)
        # A local reverse proxy can present a remote browser over a loopback connection.
        local = peer in ("127.0.0.1", "::1") and direct_peer(req)
        ctx = registers.for_request(db, ctx, cookie_read(req, registers.COOKIE), local=local)
        req.state.session_token = token
        req.scope.setdefault("state", {})["org_id"] = ctx.org_id    # the slow-request log keeps each pharmacy apart
        for prefix, feature in FEATURE_PREFIXES:
            if req.url.path.startswith(prefix):
                accounts.require_feature(db, ctx, feature)
                break
        req.state.authorization_context = ctx
        return ctx

    def _length_guard(req: Request, limit: int, *, required: bool = False) -> None:
        """Refuse an oversized request from its Content-Length, before reading it (#140)."""
        cl = req.headers.get("content-length")
        if required and req.headers.get("transfer-encoding"):
            # the HTTP parser streams a chunked body whatever Content-Length says, so a declared size is only
            # true without it; an upload is spooled before its real size is checked (#324 X18)
            raise ValidationFailed(msg("api.length_unknown"), code="length_required")
        if cl is None:
            if required:
                raise ValidationFailed(msg("api.length_unknown"), code="length_required")
            return
        if not cl.isdigit():
            raise ValidationFailed(msg("api.body_invalid"))
        if int(cl) > limit:
            raise ValidationFailed(msg("api.file_too_big") if limit > MAX_JSON else msg("api.request_too_large"),
                                   code="too_large")

    def _body_limit(req: Request) -> int:
        if "multipart/form-data" in req.headers.get("content-type", ""):
            return MAX_UPLOAD_FILES * s.max_upload_bytes + 64 * 1024
        return JSON_LIMITS.get(req.url.path, MAX_JSON)

    async def _read_body(req: Request) -> bytes:
        """req.body() that stops at the limit instead of reading everything first (#140).
        The bytes are cached on the request, so req.body() and req.form() reuse them."""
        if hasattr(req, "_body"):
            return req._body
        limit = _body_limit(req)
        _length_guard(req, limit)
        chunks, n = [], 0
        async for chunk in req.stream():
            n += len(chunk)
            if n > limit:
                raise ValidationFailed(msg("api.request_too_large"), code="too_large")
            chunks.append(chunk)
        req._body = b"".join(chunks)
        return req._body

    def _no_number(name: str):
        raise ValueError(name)                     # NaN and Infinity: Python reads them, no amount or count is one

    async def body(req: Request) -> dict:
        raw = await _read_body(req)
        if len(raw) > JSON_LIMITS.get(req.url.path, MAX_JSON):
            raise ValidationFailed(msg("api.request_too_large"), code="too_large")
        if not raw:
            return {}
        try:
            data = json.loads(raw, parse_constant=_no_number)
            if not isinstance(data, dict):
                raise ValidationFailed(msg("api.body_invalid"))
            if req.url.path not in JSON_LIMITS:          # a table on its way to a file is cells, thousands of them
                _check_shape(data)
        except (ValueError, RecursionError):       # not JSON, not UTF-8, or a number of thousands of digits
            raise ValidationFailed(msg("api.body_invalid"))
        return data

    def _check_shape(v) -> None:
        """What every screen sends as text is text, and every number fits: a list where a note belongs, or a number the
        database cannot hold, answered 500 in thirteen places (full review, area 1, finding 4). No screen sends them."""
        if isinstance(v, dict):
            for name, x in v.items():
                if name in TEXT_FIELDS and not (x is None or isinstance(x, str)):
                    raise ValidationFailed(msg("api.body_invalid"), code="wrong_shape", details={"field": name})
                _check_shape(x)
        elif isinstance(v, list):
            for x in v:
                _check_shape(x)
        elif isinstance(v, int) and abs(v) > MAX_SAFE:
            raise ValidationFailed(msg("api.number_too_big"), code="wrong_shape")
        elif isinstance(v, str) and not v.isascii() and any("\ud800" <= c <= "\udfff" for c in v):
            raise ValidationFailed(msg("api.body_invalid"), code="wrong_shape")          # half of a character: nothing can store it

    def _plain(b: dict, *names: str) -> None:
        """No list and no object under a name that other screens use for one, so it cannot stand in TEXT_FIELDS."""
        for name in names:
            if isinstance(b.get(name), (list, dict)):
                raise ValidationFailed(msg("api.body_invalid"), code="wrong_shape", details={"field": name})

    def _part(b: dict, name: str) -> dict:
        """The part of a request that is an object of its own; anything else there is refused in words."""
        part = b.get(name) or {}
        if not isinstance(part, dict):
            raise ValidationFailed(msg("api.body_invalid"), code="wrong_shape", details={"field": name})
        return part

    def _shaped(b: dict, *text: str, texts: tuple = (), parts: tuple = ()) -> dict:
        """What the route reads as text is text, as a list of ids is texts, as lines is objects: anything else is refused
        in words here, before a query or a `.strip()` meets it. What is not there is the route's own to judge."""
        for name in (*text, *texts, *parts):
            v = b.get(name)
            if v is None or (isinstance(v, str) if name in text else
                             isinstance(v, list) and all(isinstance(x, str if name in texts else dict) for x in v)):
                continue
            raise ValidationFailed(msg("api.body_invalid"), code="wrong_shape", details={"field": name})
        return b

    def _decisions(b: dict) -> dict[int, str]:
        try:
            return {int(k): str(v) for k, v in _part(b, "safety_decisions").items()}
        except ValueError:
            raise ValidationFailed(msg("api.body_invalid"), code="wrong_shape", details={"field": "safety_decisions"})

    def _unreadable(qp) -> bool:
        """Does the address of a read hold a day that is no day (or one far off the calendar), or a number too long?"""
        for name, v in qp.multi_items():
            if name in ("from", "to", "day", "date"):
                try:
                    if not 1900 <= (datetime.fromisoformat(v) if len(v) > 10 else date.fromisoformat(v)).year <= 2200:
                        return True
                except ValueError:
                    return True
            elif len(v) > 15 and v.lstrip("-").isdigit():
                return True
        return False

    def _query_part(req: Request) -> bytes:
        """The query string is part of the request (?month= names the month an advance goes to, M2-22). Added only
        when there is one, so the fingerprint of every other request stays what it was before."""
        return b"?" + req.url.query.encode() if req.url.query else b""

    def _same_form(req: Request, raw: bytes) -> bytes:
        """A file upload sent again carries a new multipart boundary around the same fields and file: the
        fingerprint is taken without it, so a retry replays instead of being called a different request
        (#324 M2-23). Any other body is fingerprinted as it is."""
        m = re.search(r'boundary="?([^";]+)"?', req.headers.get("content-type", ""))
        if not m or not req.headers.get("content-type", "").lower().startswith("multipart/form-data"):
            return raw
        return raw.replace(b"--" + m.group(1).encode("latin-1"), b"--\x00boundary")

    async def _approval_intent(req: Request) -> approvals.Intent | None:
        key = req.headers.get("idempotency-key", "").strip()
        if req.method in ("GET", "HEAD") or not key or len(key) > 100:
            return None
        raw = await _read_body(req)
        media = req.headers.get("content-type", "")
        media = media.partition(";")[0].strip().lower() if media.lower().startswith("multipart/form-data") else media
        fingerprint = hashlib.sha256(req.method.encode() + b" " + req.url.path.encode() + _query_part(req)
                                     + b"\0" + media.encode() + b"\0" + _same_form(req, raw)
                                     + registers.replay_scope(ctx_of(req))).hexdigest()
        return approvals.Intent(key, fingerprint)

    async def _reads_invoice(req: Request) -> str | None:
        """The address of the invoice a request only looks at. The figures of a return (`preview`) come by a POST that is
        run and rolled back: they are a read of that invoice, so the approval that opened it covers them and no other
        one is asked for. The save is never one: it takes a PIN of its own, bound to its exact bytes."""
        m = re.fullmatch(r"(/api/sales/[^/]+)/(?:return|exchange)", req.url.path) if req.method == "POST" else None
        if not m:
            return None
        try:
            sent = json.loads(await _read_body(req))
        except (ValueError, UnicodeError, RecursionError):
            return None
        return m[1] if isinstance(sent, dict) and sent.get("preview") is True else None

    def _shown(req: Request, ctx) -> tuple[str, int] | None:
        """The sale or the purchase this write is about, and its version now. Read before the words of the box: the approval holds
        for that one, and an invoice changed since is asked about again (`Context.still_as_shown`)."""
        table = next((t for start, t in (("/api/sales/", "sales"), ("/api/purchases/", "purchase_invoices"))
                      if req.url.path.startswith(start)), None)
        ref = req.path_params.get("id")
        r = db.one(f"SELECT version FROM {table} WHERE id=? AND org_id=?", (ref, ctx.org_id)) if table and ref else None
        return (ref, r["version"]) if r else None

    async def _approval_summary(req: Request, refusal: dict, reads: str | None = None) -> dict:
        """What the box shows and what the PIN opens: `method` and `target` are the action the grant will be bound to."""
        summary = {"method": "GET" if reads else req.method, "target": reads or req.url.path}
        try:
            payload = None if reads else await body(req)          # read as the action itself reads it, whatever it is called
        except DomainError:                                       # a file, or no request at all
            payload = None
        if isinstance(payload, dict):
            for field in ("amount", "public_price", "qty", "version"):
                if type(payload.get(field)) is int:
                    summary[field] = payload[field]
            lines = payload.get("lines")
            if isinstance(lines, dict) and lines and all(type(qty) is int for qty in lines.values()):
                summary["qty"] = sum(lines.values())
        try:
            english = req.headers.get("x-ui-lang", "")[:2].lower() == "en"
            summary.update(await run_in_threadpool(approval_words.describe, db, ctx_of(req), summary["method"],
                                                   summary["target"], payload, refusal, english=english))
        except DomainError:
            pass                        # he may not see what it is about: the box names the right alone, as before
        except Exception:               # a line of words never costs the approval itself
            log.exception("no words for the approval of %s %s", summary["method"], summary["target"])
        return summary

    def _may_approve(e, permission) -> bool:
        """The refusals that may hand an approval challenge to the screen. A permission refusal is the program's own
        shape. The close refused over the courier's cash (owner 10/12) is the other one, because the exception for it
        IS an approval — the owner's or the manager's PIN and a written reason — and the screen can only ask for it
        with a challenge. That refusal keeps its code, its 409 and its sentence: only a challenge is added, and only
        when it names cash.close, so every other refusal hands nothing, exactly as before."""
        if e.code in ("approval_required", "pin_session_limited"):    # the PIN cut still offers the approval
            return True
        # the open over a delivery nobody checked is the same exception as the close (owner 10/12): without a
        # challenge the screen could never ask for the PIN, and a guard with no way out shuts the shop
        return e.code in ("deliveries_unsettled", "deliveries_unchecked_open") and permission == "cash.close"

    async def _idempotent(req: Request, fn):
        """Replay the stored response for a repeated POST with the same
        Idempotency-Key (client retry after a network drop / double click)."""
        if req.url.path == "/api/settings/registers/bind":
            return await fn(req)  # binding returns a fresh HttpOnly cookie instead of a cacheable result
        if req.method == "POST" and req.url.path.endswith("/return"):
            # the confirmation screen's preview writes nothing, so it is neither replayed nor recorded
            try:
                if isinstance(json.loads(await _read_body(req)), dict) and \
                        json.loads(await _read_body(req)).get("preview") is True:
                    return await fn(req)
            except (ValueError, UnicodeError):
                pass
        # This database-only route commits its action and replay record together.
        if req.method == "POST" and (req.url.path in ("/api/cash/movements", "/api/estock/move") or
                (req.url.path.startswith("/api/customers/") and req.url.path.endswith("/payments"))):
            return await fn(req)
        key = req.headers.get("idempotency-key", "").strip()
        # no key from the client on a money form: one made from the request itself (review a-money item 9)
        auto = not key and req.method == "POST" and auto_once(req.url.path)
        if ((req.method != "POST" and not getattr(req.state, "reserved_approval", False))
                or (not key and not auto) or len(key) > idempotency.MAX_CLIENT_KEY
                or req.url.path.startswith("/api/auth/")):
            return await fn(req)
        ctx = await run_in_threadpool(ctx_of, req)
        raw = await _read_body(req)
        rhash = hashlib.sha256(req.method.encode() + req.url.path.encode() + _query_part(req)
                               + _same_form(req, raw) + registers.replay_scope(ctx)).hexdigest()
        if auto:
            key = idempotency.auto_key(rhash)
        ident = (ctx.org_id, ctx.user_id, key)
        current_permissions = ctx.permissions | ctx.approver_permissions
        # Reserve the key (status 0) before running, in one write transaction: a retry that
        # arrives while the first attempt runs, or after it committed but could not store its
        # response, finds the reservation and is refused instead of posting a second time.
        replay_only = getattr(req.state, "approval_replay_only", False)

        def reserve():
            with db.transaction():
                hit = db.one("SELECT *, created_at < strftime('%Y-%m-%dT%H:%M:%fZ','now',?) AS stale"
                             " FROM idempotency_keys WHERE org_id=? AND user_id=? AND key=?",
                             (f"-{idempotency.AUTO_KEY_SECONDS} seconds", *ident))
                if hit and idempotency.stale(hit, key):
                    idempotency.refuse_duplicate(key)
                if not hit:
                    if replay_only:
                        raise Forbidden("الموافقة استُخدمت بالفعل", code="approval_used")
                    idempotency.prune(db, IDEMPOTENCY_TTL_DAYS)
                    db.execute("INSERT INTO idempotency_keys (org_id, user_id, key, method, path,"
                               " request_hash, status, response) VALUES (?,?,?,?,?,?,0,'')",
                               (*ident, req.method, req.url.path, rhash + "|" + ",".join(sorted(current_permissions))))
            return hit

        hit = await run_in_threadpool(reserve)
        if hit:
            stored, _, held = hit["request_hash"].partition("|")
            if stored != rhash:
                raise ValidationFailed(msg("api.idempotency_mismatch"), code="idempotency_mismatch")
            if hit["status"] == 0:
                raise Conflict("هذه العملية أُرسلت من قبل ولم تتأكد نتيجتها بعد. راجعها (الفواتير/الخزينة/الحساب)"
                               " قبل إعادتها", code="idempotency_unconfirmed")
            if req.url.path == "/api/cash/close":
                # rebuilt under the permissions held now, not the report stored at the close (#324 M4)
                resp = J(await run_in_threadpool(CashDrawer(db).close_result, ctx, json.loads(hit["response"])["id"]),
                         status_code=hit["status"])
            else:
                # the stored answer was built under the permissions held then: after one of them was taken away
                # it is not handed out again (a payroll answer after payroll.manage was revoked, #324 X7)
                if held and not set(held.split(",")) <= current_permissions:
                    raise Forbidden(msg("api.perms_changed"),
                                    code="permissions_changed")
                resp = Response(hit["response"], status_code=hit["status"], media_type="application/json")
            resp.headers["Idempotent-Replay"] = "true"
            return resp

        def release():
            with db.transaction():
                db.execute("DELETE FROM idempotency_keys WHERE org_id=? AND user_id=? AND key=? AND status=0",
                           ident)

        # every write is saved together with its audit row: a rule error raised AFTER one (a 403 while
        # building the answer) must keep the key, or the retry posts a second time (#324 S6, as #331)
        audit_mark = await run_in_threadpool(_audit_mark, ctx)
        req.state.action_audit_mark = audit_mark
        try:
            resp = await fn(req)
        except DomainError:
            if not await run_in_threadpool(_committed_since, audit_mark, ctx):
                await run_in_threadpool(release)        # refused by a rule before any write: the same key may run again
            raise
        # Any other exception keeps the reservation: it may have come after a commit, so a retry
        # with this key is refused rather than risk a second posting (a new click uses a new key).
        if 200 <= resp.status_code < 300 and resp.media_type == "application/json":
            # If this write fails, the reservation stays and a retry is refused (never re-run).
            def store_response():
                with db.transaction():
                    db.execute("UPDATE idempotency_keys SET status=?, response=? WHERE org_id=? AND user_id=? AND key=?",
                               (resp.status_code, resp.body.decode("utf-8"), *ident))

            await run_in_threadpool(store_response)
        else:
            await run_in_threadpool(release)  # only successful JSON answers are replayed
        return resp

    def _audit_mark(ctx) -> int:
        """The newest audit row of this pharmacy. `+org_id` keeps SQLite on the rowid order (read backwards,
        stopped at the first match) instead of the org index, which reads every row of the pharmacy."""
        r = db.one("SELECT rowid n FROM audit_log WHERE +org_id=? ORDER BY rowid DESC LIMIT 1", (ctx.org_id,))
        return r["n"] if r else 0

    def _committed_since(mark: int, ctx) -> bool:
        """Did this person save anything (an audit row) since `mark`? A concurrent write by the same
        person also counts: the key is then kept, the safe side (the retry is refused, never re-run).
        A rowid range (`+` keeps SQLite off the org index): only the rows written since the mark are read."""
        return db.one("SELECT 1 FROM audit_log WHERE rowid>? AND +org_id=? AND +user_id=? LIMIT 1",
                      (mark, ctx.org_id, ctx.user_id)) is not None

    def handler(fn):
        async def wrapped(req: Request):
            token = req.headers.get("x-approval", "")[:128]
            action = f"{req.method} {req.url.path}"
            before = reads = None
            try:
                reads = await _reads_invoice(req)
                if reads:
                    action = f"GET {reads}"
                if token and req.url.path != "/api/approvals/check":
                    ctx = await run_in_threadpool(ctx_of, req)
                    intent = None if reads else await _approval_intent(req)
                    if not reads and req.method not in ("GET", "HEAD") and intent is None:
                        raise ValidationFailed(msg("api.approval_intent_required"), code="approval_intent_required")
                    if intent is not None:
                        before = await run_in_threadpool(_audit_mark, ctx)
                    authorized, replay_only = await run_in_threadpool(
                        approvals.apply, ctx, req.state.session_token, token, action,
                        lambda who: approver_access(ctx.org_id, who), intent=intent)
                    req.state.authorization_context = authorized
                    req.state.reserved_approval = intent is not None
                    req.state.approval_replay_only = replay_only
                    if replay_only:
                        before = None
                try:
                    return await _idempotent(req, fn)
                except (ValueError, OverflowError) as bad:
                    # seven reads answered 500 to such an address (security review 22/12/2026, A3); any other failure
                    # of a read is a fault of the program, and stays one
                    if req.method != "GET" or not _unreadable(req.query_params):
                        raise
                    raise ValidationFailed(msg("api.address_unreadable"), code="address_unreadable") from bad
            except DomainError as e:
                details = e.details
                ctx = getattr(req.state, "authorization_context", None)
                permission = details.get("permission") if isinstance(details, dict) else None
                original_mark = getattr(req.state, "action_audit_mark", before)
                if (ctx is not None and isinstance(permission, str) and _may_approve(e, permission)
                        and (reads or req.method == "GET") and approvals.eligible(ctx, permission)):
                    # a read is bound too: the grant is for this method, path and permission only
                    challenge = await run_in_threadpool(
                        approvals.challenge, ctx, req.state.session_token, action, permission, None)
                    details = {**details, "summary": await _approval_summary(req, details, reads), "challenge": challenge}
                elif (ctx is not None and isinstance(permission, str) and _may_approve(e, permission)
                        and req.method not in ("GET", "HEAD") and approvals.eligible(ctx, permission)
                        and req.url.path != "/api/approvals/check"):
                    intent = await _approval_intent(req)
                    if intent is not None and (original_mark is None or not await run_in_threadpool(_committed_since, original_mark, ctx)):
                        if before is not None:
                            await run_in_threadpool(approvals.restore_for_next_permission, token)
                        challenge = await run_in_threadpool(
                            approvals.challenge, ctx, req.state.session_token, action, permission, intent,
                            await run_in_threadpool(_shown, req, ctx))
                        details = {**details, "summary": await _approval_summary(req, details), "challenge": challenge}
                status = 429 if e.code == "rate_limited" else e.status
                message = e.message
                if req.headers.get("x-ui-lang", "")[:2].lower() == "en":     # D6: English screen, English refusal
                    try:
                        message = translate(e.message) or message
                        if isinstance(details, dict) and details.get("left_out"):      # and the reason of each item of a label job
                            details = {**details, "left_out": [{**x, "why": translate(x["why"]) or x["why"]} for x in details["left_out"]]}
                    except Exception:              # a translation must never replace the refusal with a 500
                        pass
                return J({"error": {"code": e.code, "message": message, "details": details}},
                         status_code=status)
            except Exception:   # never leak internals
                log.exception("unhandled error on %s %s", req.method, req.url.path)
                internal = msg("api.internal")          # daily review 21/12 part C: the English screen's own words
                if req.headers.get("x-ui-lang", "")[:2].lower() == "en":
                    internal = translate(internal) or internal
                return J({"error": {"code": "internal", "message": internal}},
                         status_code=500, background=getattr(req.state, "checkout_task", None))
        return wrapped

    def device_words(req, result):
        """#D6: the checkout's device feedback rides a 200 body, so the refusal hook never sees it.
        An English screen must not read the Arabic sentence at the till, so it is translated here."""
        if not isinstance(result, dict) or not result.get("message"):
            return result
        if req.headers.get("x-ui-lang", "")[:2].lower() != "en":
            return result
        try:
            english = translate(result["message"])
        except Exception:               # a translation must never take down a saved sale's feedback
            return result
        return {**result, "message": english} if english else result

    async def off_loop(fn, *args, **kwargs):
        """#249: a report reads in a worker thread, on that thread's own connection and inside one
        read snapshot, so a long report never stops the cashier screen or /api/health."""
        def run():
            with db.read_snapshot():
                return fn(*args, **kwargs)
        return await run_in_threadpool(run)

    def _sheet(build):
        """A builder of an Excel file, with core/xlsx_safe loaded before it fills a cell. The Excel library is loaded by the
        first file and not at the start of the program, and it refuses a whole file for one stray mark in one name."""
        def run(*args, **kwargs):
            from ..core import xlsx_safe  # noqa: F401
            return build(*args, **kwargs)
        return run

    # ------------------------------------------------------------- auth
    def _auth_screen(req: Request, *, screen_only: bool = False) -> None:
        origin = req.headers.get("origin")
        site = req.headers.get("sec-fetch-site")
        media = req.headers.get("content-type", "").partition(";")[0].strip().lower()
        marker = req.headers.get("x-requested-with") == "pharm"
        if (origin is not None and origin != f"{req.url.scheme}://{req.url.netloc}"
                or site not in (None, "none", "same-origin")
                or site == "same-origin" and origin is None
                or media != "application/json"
                or (screen_only or origin is not None) and not marker):
            raise Unauthorized("طلب غير موثّق", code="csrf")

    PASSWORD_WAIT_S = 0.5        # how long a sign-in waits for a slot before it is refused (SD-04b)

    async def _reserve_login(limiter, key) -> bool:
        """Take one attempt, and if the budget is full wait for a slot that a right password frees. The wait is a
        sleep, never a blocked thread: `reserve` is synchronous, so waiting inside it would stop the event loop
        for every other request (measured: a 40-request burst took 15.1 s that way and 0.07 s without)."""
        deadline = limiter._now() + PASSWORD_WAIT_S
        while True:
            if limiter.reserve(key):
                return True
            if limiter.has_failures(key) or limiter._now() >= deadline:
                return False
            await asyncio.sleep(0.02)

    async def _count_login_attempt(ip: str, account: str, kind: str) -> None:
        # the count is one pharmacy's business (SD-04b): the attempt is filed under the pharmacy the account
        # belongs to, and under none when the name belongs to no pharmacy or to more than one
        if kind == "refused":
            # Codex audit 4, P1 7: a refused sign-in writes nothing. It is counted in memory and written in one
            # go later (login_attempts.flush), so a stream of guesses never touches the till's write lock - and the
            # owner's screen still shows the tries the ceiling refused (it flushes before it reads).
            login_attempts.note_refusal(db, ip, account)
            return
        org_id = await run_in_threadpool(login_attempts.org_for, db, account)
        await run_in_threadpool(login_attempts.bump, db, ip, account, org_id, kind)

    @handler
    async def login(req):
        _auth_screen(req)
        b = await body(req)
        username = str(b.get("username", "")).strip()
        peer = client_ip(req)
        # SD-04a: the budget is answered before the password is hashed, so a guess costs the PC no scrypt work
        # at all. The pair budget (5 a minute) is the network's only: this PC is never refused for guessing at
        # one account. Its own ceiling is the address budget below - 200 a minute for loopback, a brake that
        # lifts by itself after a minute (owner decision 09/12 16:24).
        peer = normalise_address(peer)
        pair = (peer, username.strip().lower())     # username is UNIQUE COLLATE NOCASE: Owner and owner are one account
        local = own_pc(req)
        address_failures = loopback_failures if local else ip_password_failures
        # SD-04b: the attempt is taken in the same step that counts it, BEFORE the request queues on
        # password_workers and before the password is hashed. Asking (`blocked`) and recording after the hash let
        # a parallel burst through: every request in the burst saw the same free attempt.
        account = username.strip().lower()
        if not local and not await _reserve_login(password_pair_failures, pair):
            await _count_login_attempt(peer, account, "refused")
            raise DomainError(password_pair_failures.message, code="rate_limited")
        if not await _reserve_login(address_failures, peer):
            if not local:
                password_pair_failures.refund(pair)      # this request never ran: the pair slot goes back
            await _count_login_attempt(peer, account, "refused")
            raise DomainError(address_failures.message, code="rate_limited")
        try:
            res = await to_thread.run_sync(functools.partial(
                accounts.login, db, username, str(b.get("password", "")), org_id=b.get("org_id"),
                ip=peer, user_agent=req.headers.get("user-agent")), limiter=password_workers)
        except Unauthorized:
            # No delay on a failed sign-in. `await asyncio.sleep` does give the loop back and this one sat
            # outside to_thread, so it held no worker either - the honest reason it is gone is that it kept the
            # request and its socket open for a second on every wrong password and bought nothing. The 429
            # above does the work: over the network ten tries a minute on one account and the eleventh is
            # refused at once, and this PC's own 200 a minute is the only brake on it.
            await _count_login_attempt(peer, account, "failed")
            if not local:
                password_pair_failures.mark_failed(pair)     # a full budget of wrong tries never frees a slot
            address_failures.mark_failed(peer)
            raise                       # a wrong password keeps both attempts: that is what fills the budgets
        except BaseException:
            # a crash or a cancelled request is not a guess: give the attempts back
            if not local:
                password_pair_failures.refund(pair)
            address_failures.refund(peer)
            raise
        if not local:
            password_pair_failures.refund(pair)      # a right password is not a guess
        address_failures.refund(peer)
        ctx = accounts.resolve_session(db, res["token"])
        out = {"me": accounts.me(db, ctx), "expires_at": res["expires_at"]}
        if b.get("token_in_body"):        # mobile/integration clients
            out["token"] = res["token"]
        resp = J(out)
        end_other_session(req)
        cookie_set(req, resp, res["token"], secure=cookie_secure(req, s),
                   max_age=int(accounts.SESSION_TTL.total_seconds()))
        return resp

    # ------------------------------------------------------------- first run
    setup_lock = threading.Lock()

    def _setup_needed() -> bool:
        return db.one("SELECT count(*) n FROM organizations")["n"] == 0

    def _own_screen_only(req) -> None:
        """Setup runs before any session exists, so nothing else stops a web page open in the browser on
        this PC from posting here (a form or text/plain POST needs no CORS permission). The program's
        own screens send this header; a cross-site page cannot (same rule as ctx_of for sessions)."""
        if req.headers.get("x-requested-with") != "pharm":
            raise Forbidden("طلب غير موثّق", code="csrf")

    def restore_report() -> dict | None:
        """What the last restore did: written by `manage.py restore` after it reopened the restored database and
        counted its rows, so the owner reads on the home screen what he actually got back, not a claim."""
        from ..core import backup as backup_mod
        try:
            r = json.loads((s.data_dir / backup_mod.RESTORE_RESULT).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return r if isinstance(r, dict) else None

    def restore_failure() -> dict | None:
        """A restore the launcher refused (or could not run), with its reason in Arabic: the backup screen shows
        it after the restart, so a refused restore is not silent."""
        from ..core import backup as backup_mod
        try:
            payload = json.loads((s.data_dir / "restore_failed.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(payload, dict):
            return None
        payload["reason_ar"] = backup_mod.restore_reason_ar(payload.get("reason"), payload.get("code"))
        return payload

    def _restore_file(which: str) -> str | None:
        """The file behind a dismiss command: the result of the last restore, or the reason it was refused."""
        from ..core import backup as backup_mod
        return {backup_mod.RESTORE_RESULT: backup_mod.RESTORE_RESULT,
                "result": backup_mod.RESTORE_RESULT, "failure": "restore_failed.json"}.get(which)

    @handler
    async def setup_status(req):
        needed = _setup_needed()
        out = {"needed": needed}
        failed = s.data_dir / "restore_failed.json"       # written by the launcher (review e-backup 2)
        if needed and failed.exists():
            try:
                from ..core import backup as backup_mod
                payload = json.loads(failed.read_text(encoding="utf-8"))
                # the launcher keeps the raw English line for the log; the screen reads Arabic (M-064)
                payload["reason_ar"] = backup_mod.restore_reason_ar(payload.get("reason"), payload.get("code"))
                out["restore_failed"] = payload
            except (OSError, ValueError):
                out["restore_failed"] = {"reason": "", "reason_ar": "شوف ملف logs/restore.log"}
        return J(out)

    @handler
    async def setup_create(req):
        """First run only: creates the pharmacy and its owner, then logs in. Refused once any
        pharmacy exists, and (unless PHARM_ALLOW_REMOTE_SETUP=1) from any machine but this PC."""
        import os as _os
        _own_screen_only(req)
        _auth_screen(req, screen_only=True)
        if client_ip(req) not in ("127.0.0.1", "::1", "localhost", "testclient") and \
                _os.environ.get("PHARM_ALLOW_REMOTE_SETUP") != "1":
            raise Forbidden("الإعداد الأول يتم من جهاز الصيدلية نفسه فقط")
        setup_limiter.check(client_ip(req))
        if not _setup_needed():
            raise Conflict("البرنامج مُعَدّ بالفعل؛ سجّل الدخول", code="already_setup")
        b = await body(req)
        name, user, pw = (str(b.get(k, "")).strip() for k in ("pharmacy", "username", "password"))
        if len(name) < 2 or len(user) < 3:
            raise ValidationFailed("اكتب اسم الصيدلية واسم المستخدم (3 حروف على الأقل)")
        if str(b.get("rounding") if b.get("rounding") is not None else "").strip() not in ("", "0", "25", "50", "100"):
            raise ValidationFailed(msg("api.rounding_mode_required"))
        with setup_lock:
            if not _setup_needed():
                raise Conflict("البرنامج مُعَدّ بالفعل؛ سجّل الدخول", code="already_setup")
            accounts.create_organization(db, name=name, owner_username=user,
                                         owner_full_name=str(b.get("full_name") or user).strip(),
                                         owner_password=pw)
            item_card.ensure_default_categories(db)
            pay_channels.ensure_defaults(db)
            fin.ensure_defaults(db)
        res = accounts.login(db, user, pw, ip=client_ip(req), user_agent=req.headers.get("user-agent"))
        carried = None
        try:                                     # U4-0: a clean start keeps the device and printing settings
            from ..core import device_settings as dvs
            _c = accounts.resolve_session(db, res["token"])
            carried = dvs.carry_in(db, s.data_dir, _c.org_id, _c.user_id)
        except Exception:                        # never blocks the setup; the restore screen is still there
            log.exception("device settings carry-over failed")
        if b.get("rounding") is not None and str(b["rounding"]).strip() != "":   # U2-14: asked at setup
            from ..sales import rounding as _rnd
            _rnd.set_step(db, accounts.resolve_session(db, res["token"]), b.get("rounding"))
        ctx = accounts.resolve_session(db, res["token"])
        resp = J({"me": accounts.me(db, ctx), "carried": carried}, status_code=201)
        end_other_session(req)
        cookie_set(req, resp, res["token"], secure=cookie_secure(req, s),
                   max_age=int(accounts.SESSION_TTL.total_seconds()))
        return resp

    # ------------------------------------------------------------- program update (owner)
    upd_cache: dict = {}

    def _update_status() -> dict:
        from ..core import updater
        from ..version import __version__
        now = time.time()
        offline = os.environ.get("PHARM_TEST_OFFLINE_UPDATE") == "1"
        if upd_cache.get("offline") == offline and upd_cache.get("at", 0) > now - 600:
            return upd_cache["v"]
        info = updater.installed(s.data_dir)
        cur = info.get("sha")
        token = None if offline else updater.read_token()
        # Review installs follow main only after their commit reaches it.
        chan = updater.channel(info) if offline else updater.follow(info, updater.code_repo(), token)
        out = {"version": __version__, "installed": cur, "latest": None, "available": False, "channel": chan,
               "restarts_itself": os.environ.get("PHARM_LAUNCHER") == "1", "smart": _smart_status(None if offline else chan, info)}
        if offline:
            upd_cache.update(at=now, v=out, offline=True)
            return out
        if chan is None:
            out["candidate"] = info.get("ref")
        out.update(latest=out["smart"].get("sha"), available=out["smart"].get("available", False))
        upd_cache.update(at=now, v=out, offline=False)
        return out

    upd_root = Path(__file__).resolve().parents[2]

    def _smart_status(chan, info) -> dict:
        """docs/SMART_UPDATE.md: signed bundles (migrations and packages too) once this PC trusts a key."""
        from ..core import smart_update as su, update_sign, updater
        import release_bootstrap as releases
        out = {"enabled": False, "prepared": su.prepared(s.data_dir) or None,
               "request": su.pending_request(s.data_dir) or None, "result": su.last_result(s.data_dir) or None,
               "refused": su.last_refusal(s.data_dir) or None}
        try:
            home = su.home_of(s.data_dir)
            legacy = releases.installer_root(upd_root)
            keys = update_sign.trusted_keys(legacy)
        except (OSError, releases.ReleaseError, update_sign.SignatureError):
            keys = []
        if not keys or chan is None or su.bootstrap_level(home) < releases.BOOTSTRAP:
            return out
        token = updater.read_token()
        try:
            m = su.read_manifest(su.GitHubSource(updater.update_repo(), chan, token), keys)   # M-063
            if m["channel"] != chan:
                raise updater.UpdateError("حزمة التحديث لقناة تانية")
            forward = su.meets_version_floor(home, m, info, updater.code_repo(), token)   # never an older bundle
        except (releases.ReleaseError, updater.UpdateError) as e:
            out["error"] = str(e)
            return out
        out.update(enabled=True, sha=m["sha"], available=forward, needs_installer=m["python"] != su.python_tag(),
                   notes=[n for n in m.get("notes", []) if n not in set(su.notes_of(upd_root))][:60],
                   database=bool(set(m["migrations"]) - {f.stem for f in (upd_root / "app" / "migrations").glob("*.sql")}))
        if out["request"]:
            out["waiting"] = su.busy_reason(db, out["request"].get("when", "now"))
        return out

    def _manage(*args, timeout=1800):
        import subprocess
        import sys as _sys
        return subprocess.run([_sys.executable, str(upd_root / "manage.py"), "update", *args], cwd=os.getcwd(),
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                              env={**os.environ, "PYTHONUTF8": "1"})

    def _smart_loop():
        from ..core import smart_update as su
        try:
            su.import_log(db, s.data_dir)
        except Exception:                             # the audit copy is retried on the next start
            logging.getLogger(__name__).exception("update log import failed")
        while True:
            time.sleep(30)
            try:
                if os.environ.get("PHARM_LAUNCHER") == "1":
                    su.trigger(s, db)
            except Exception:
                logging.getLogger(__name__).exception("smart update check failed")

    if auto_backup and os.environ.get("PHARM_LAUNCHER") == "1":
        threading.Thread(target=_smart_loop, daemon=True, name="smart-update").start()

    @handler
    async def system_update_status(req):
        ctx = ctx_of(req)
        ctx.require("settings.manage")
        st = await run_in_threadpool(_update_status)
        from ..core import whats_new
        from ..dataimport import estock_party_fix                  # update 1: what the one-time repair brought back
        return J({**st, "parties_reactivated": estock_party_fix.result(db, ctx.org_id),
                  "history": await run_in_threadpool(whats_new.updates, s.data_dir, upd_root)})

    @handler
    async def whats_new_card(req):
        """«الجديد في التحديث»: GET = the lines this person has not read; POST = he closed the card."""
        from ..core import whats_new
        ctx = await run_in_threadpool(ctx_of, req)
        if req.method == "POST":
            release = str((await body(req)).get("release") or "")
            await run_in_threadpool(whats_new.close, db, ctx, s.data_dir, upd_root, release)
        return J(await run_in_threadpool(whats_new.card, db, ctx, s.data_dir, upd_root))

    upd_refresh = {"running": False}
    upd_refresh_lock = threading.Lock()

    def _cached_update_status() -> dict | None:
        """What the owner's update check last learned, without a network call (device alert, every user every 5
        minutes). A stale or empty cache starts ONE refresh in the background; nobody's request waits on it."""
        v = upd_cache.get("v")
        stale = upd_cache.get("at", 0) < time.time() - 600
        with upd_refresh_lock:
            start = (stale or v is None) and not upd_refresh["running"]
            if start:
                upd_refresh["running"] = True
        if start:

            def refresh():
                try:
                    _update_status()
                except Exception:              # offline or no channel: the next check tries again
                    pass
                finally:
                    upd_refresh["running"] = False
            threading.Thread(target=refresh, name="device-alert-update-check", daemon=True).start()
        return v

    @handler
    async def device_alert(req):
        """SA-01 phase 1 (full review 15/12): the red line for every signed-in person — this server is not the
        pharmacy's data PC, or this PC's program has had an update waiting for a week. No permission beyond a
        session: the cashier is the one who must see it. Only the PC names and «old» leave. Never waits on the
        network (see _cached_update_status)."""
        from ..core import data_home
        ctx = await run_in_threadpool(ctx_of, req)
        out = await run_in_threadpool(data_home.status, db, ctx)
        st = _cached_update_status()
        known = False
        if st is None:
            days = 0                           # not known yet: never a false «old»
        else:
            smart = st.get("smart") or {}
            # «up to date» counts only from a check that reached the channel; a failed one teaches nothing
            known = bool(st.get("available")) or (bool(st.get("latest")) and bool(smart.get("enabled"))
                                                  and not smart.get("error"))
            days = await run_in_threadpool(lambda: data_home.outdated_days(
                s.data_dir, bool(st.get("available")), time.time(), known=known))
        out["outdated_days"] = days
        out["outdated"] = days >= data_home.OUTDATED_DAYS
        # «تحديث» beside «المزيد», for whoever presses it: null = no check has reached the channel. Someone whose quick PIN
        # sign-in does not carry that right is told to come back with his password; the session itself gains nothing.
        cut = "settings.manage" in ctx.pin_cut
        if cut or ctx.can("settings.manage"):
            out.update(update=bool(st["available"]) if known else None, update_by_password=cut)
        return J(out)

    @handler
    async def data_home_confirm(req):
        """The owner records THIS PC as the pharmacy's data PC: his password typed again, from this PC's own
        screen only (the name recorded is the server's own, so from another PC it would name the wrong one)."""
        from ..core import data_home, security as _sec
        ctx = ctx_of(req)
        _own_screen_only(req)
        if not own_pc(req):
            raise Forbidden(msg("data_home.local_only"), code="data_home_local_only")
        if not ctx.is_owner:
            raise Forbidden(msg("data_home.owner_only"), code="data_home_owner_only")
        b = await body(req)
        reauth_limiter.check(ctx.user_id)
        u = db.one("SELECT password_hash FROM users WHERE id=?", (ctx.user_id,))
        if not u or not _sec.verify_password(str((b or {}).get("password", "")), u["password_hash"]):
            raise ValidationFailed(msg("data_home.wrong_password"), code="current_password_required")
        return J(await run_in_threadpool(data_home.confirm, db, ctx))

    @handler
    async def system_update_run(req):
        ctx = ctx_of(req)
        ctx.require("settings.manage")
        b = await body(req)
        action = b.get("action")
        if not action or action == "classic":
            raise ValidationFailed("التحديث يتطلب حزمة إصدار موقّعة", code="signed_update_required")
        return J(await _smart_action(ctx, action, b))

    async def _smart_action(ctx, action: str, b: dict) -> dict:
        """prepare (download, verify, rehearse) / schedule (now | after_close) / cancel; each one audited."""
        from ..core import smart_update as su, updater
        if action == "prepare":
            proc = await run_in_threadpool(_manage, "--prepare")
            ok = proc.returncode == 0
            text = (proc.stdout or "") + (proc.stderr or "")
            with db.transaction():
                audit.record(db, ctx, "system.update.prepare", "system", None, after={"ok": ok, "tail": text[-500:]})
            upd_cache.clear()
            if not ok:
                raise ValidationFailed(text.strip().splitlines()[-1] if text.strip() else "التجهيز فشل", code="update_failed")
            return {"ok": True, "prepared": su.prepared(s.data_dir) or None}
        if action == "schedule":
            when = b.get("when")
            try:
                # off the event loop: the space check reads the whole E-Stock archive (its sha256)
                value = await run_in_threadpool(su.request, s.data_dir, when, ctx.user_id, settings=s)
            except updater.UpdateError as e:
                raise ValidationFailed(str(e), code="update_failed") from e
            with db.transaction():
                audit.record(db, ctx, "system.update.schedule", "system", None, after=value)
            upd_cache.clear()
            return {"ok": True, "request": value, "waiting": su.busy_reason(db, when)}
        if action == "cancel":
            su.cancel(s.data_dir)
            with db.transaction():
                audit.record(db, ctx, "system.update.cancel", "system", None)
            upd_cache.clear()
            return {"ok": True}
        raise ValidationFailed("أمر تحديث غير معروف", code="bad_action")

    @handler
    async def setup_restore(req):
        """First run only: bring an existing pharmacy over from a backup .zip (moving to a new PC
        or to the installed version). The file is verified now and applied by the launcher on
        restart, when no database connection is open."""
        from ..core import backup as backup_mod
        _own_screen_only(req)
        if client_ip(req) not in ("127.0.0.1", "::1", "localhost", "testclient"):
            raise Forbidden(msg("backup.restore_local_only"))
        if not _setup_needed():
            raise Conflict("البرنامج به بيانات بالفعل؛ الاسترجاع صار من «البرنامج والنسخ الاحتياطي»، وهذه الشاشة لأول تشغيل فقط",
                           code="already_setup")
        if os.environ.get("PHARM_LAUNCHER") != "1":
            raise ValidationFailed(msg("backup.restore_install_only"))
        # a backup of a real pharmacy is far above the normal upload limit: stream it to disk
        if "multipart/form-data" not in req.headers.get("content-type", ""):
            raise ValidationFailed(msg("backup.choose_file"))
        # the form is spooled whole before the 4 GiB check below: refuse a bigger or unsized body first (#324 X18)
        _length_guard(req, 4 * 1024 ** 3 + 1024 * 1024, required=True)
        # the file is spooled in TEMP, then written as pending_restore.zip: refuse before either when a disk has
        # no room for it (review e9). The restore itself checks again for what it unpacks.
        n = int(req.headers["content-length"])
        short = backup_mod.space_shortfall([(Path(tempfile.gettempdir()), n), (s.data_dir, n)])
        if short:
            raise ValidationFailed(msg("backup.no_space").format(detail=short), code="no_space")
        form = await req.form(max_files=1, max_fields=3)
        up = form.get("file")
        accepted = str(form.get("accept_warnings") or "").strip().lower() in ("1", "true", "yes", "on")
        if up is None or not hasattr(up, "read"):
            raise ValidationFailed(msg("backup.choose_file"))
        s.data_dir.mkdir(parents=True, exist_ok=True)
        pending = s.data_dir / "pending_restore.zip"
        size, limit = 0, 4 * 1024 ** 3
        try:
            with open(pending, "wb") as out:
                while chunk := await up.read(1024 * 1024):
                    size += len(chunk)
                    if size > limit:
                        raise ValidationFailed(msg("backup.file_too_large"))
                    out.write(chunk)
        except ValidationFailed:
            pending.unlink(missing_ok=True)
            raise
        finally:
            await up.close()
        try:
            info = await run_in_threadpool(backup_mod.verify_archive, pending)
        except Exception as e:  # noqa: BLE001 - not a zip / unreadable
            info = {"problems": [f"الملف ليس نسخة احتياطية ({type(e).__name__})"]}
        # A backup written while a stock difference (or a broken audit row) exists is a real backup: since #522
        # the program keeps backing up with that warning instead of failing every 6 hours. Refusing it here
        # left the pharmacy with no way back on a new PC exactly when it needed one (independent review 03/12,
        # #522). So it is restored, but only after the owner read the warnings and confirmed. A damaged file,
        # a bad checksum or a missing attachment is still refused before anything is written.
        hard, warned = backup_mod.blocking(info), backup_mod.warnings_of(info)
        if hard or (warned and not accepted):
            pending.unlink(missing_ok=True)
            if warned and not hard:
                raise Conflict(msg("backup.restore_warnings"),
                               code="restore_warnings", details={"warnings": backup_mod.warnings_ar(warned[:5])})
            raise ValidationFailed("ملف النسخة الاحتياطية غير سليم: " + "؛ ".join(backup_mod.problems_ar(info["problems"][:3])))
        # The upload itself is the owner's go-ahead for THIS file, so the sha-bound marker is written for every
        # accepted upload, warned or clean. A clean backup is still restored without a question (nothing is asked);
        # the marker is what lets the launcher run this file again if an earlier copy of the same bytes was
        # refused and could not be moved away (it never runs a handled file twice on its own).
        try:
            (s.data_dir / backup_mod.RESTORE_ACCEPTED).write_text(
                json.dumps({"sha256": backup_mod.archive_sha256(pending), "warnings": warned}, ensure_ascii=False),
                encoding="utf-8")
        except OSError:
            # without the marker the launcher still restores a file it has never handled; only a re-run of an
            # already handled file loses its go-ahead. That must not leave the owner with an error and no restart.
            log.exception("restore confirmation marker could not be written; restarting anyway")
        threading.Timer(1.0, lambda: os._exit(75)).start()
        return J({"ok": True, "restarting": True, "warnings": backup_mod.warnings_ar(warned)})

    def end_other_session(req) -> None:
        """A sign-in ends the session this phone still carries under the other connection's name.

        The new cookie replaces it, so nothing would ever read that token again — and a token nobody reads is a
        token nobody ends: it stays live until it expires and answers 200 if it is presented (review 886)."""
        other = COOKIE + SECURE_COOKIE_SUFFIX if req.url.scheme != "https" else COOKIE
        token = req.cookies.get(other)
        if token:
            accounts.logout(db, token)

    @handler
    async def logout(req):
        # both names, not only the one this connection read: a token from an older sign-in on the other connection
        # is still live, and signing out has to end it too (review 886)
        carried = {req.cookies.get(COOKIE), req.cookies.get(COOKIE + SECURE_COOKIE_SUFFIX)} - {None, ""}
        tokens = set(carried)
        auth = req.headers.get("authorization", "")
        if auth.lower().startswith("bearer "):
            tokens.add(auth[7:].strip())
        # the CSRF header guards the cookie path only: a browser attaches the cookie by itself, so the header is what
        # proves the request came from our page. A bearer token is put there on purpose by whoever calls, which a
        # browser cannot forge, and the old logout asked for no header on that path either (review 886).
        if carried and req.headers.get("x-requested-with") != "pharm":
            raise Unauthorized("طلب غير موثّق", code="csrf")
        for token in tokens:
            accounts.logout(db, token)
        resp = J({"ok": True})
        cookie_clear(resp)          # both names: whichever connection the phone comes back on
        return resp

    @handler
    async def me(req):
        ctx = ctx_of(req)
        from ..core import ui_settings
        from ..inventory import integrity
        from ..printing import settings as rs
        return J({**accounts.me(db, ctx), "notifications_unread": notify.unread_count(db, ctx),
                  "ui": ui_settings.get(db, ctx.org_id), "stock_alert": integrity.banner(db, ctx),
                  "time_format": rs.get(db, ctx.org_id)["time_format"]})   # #206: every screen shows times this way

    @handler
    async def stock_alert_api(req):
        """#202: the red banner, refreshed by the screens on their own (login answers do not carry it)."""
        from ..inventory import integrity
        ctx = await run_in_threadpool(ctx_of, req)
        ctx.require("audit.read")
        return J({"alert": await run_in_threadpool(integrity.banner, db, ctx)})

    @handler
    async def stock_check_report(req):
        """#202 «مطابقة الأرصدة»: POST runs the stock integrity check now and returns the report."""
        from ..inventory import integrity
        return J(await run_in_threadpool(integrity.report, db, ctx_of(req)))

    @handler
    async def stock_check_ack(req):
        """#202: the owner marks one sale-vs-invoice difference as reviewed (audited), then the report again."""
        from ..inventory import integrity
        ctx = ctx_of(req)
        b = await body(req)
        # in a worker thread: it may wait for a running check's lock and re-runs the check (Codex P2)
        await run_in_threadpool(lambda: integrity.acknowledge(
            db, ctx, str(b.get("sale_id") or ""), str(b.get("item_id") or ""), b.get("note"),
            moved=b.get("moved"), expected=b.get("expected")))
        return J(await run_in_threadpool(integrity.report, db, ctx))

    @handler
    async def staff_ui_api(req):
        from ..core import staff_ui
        ctx = ctx_of(req)
        if req.method == "PUT":
            return J(staff_ui.save(db, ctx, await body(req)))
        if req.query_params.get("all"):
            ctx.require("users.manage")
            return J(staff_ui.get(db, ctx.org_id))
        return J(staff_ui.mine(db, ctx))

    @handler
    async def rounding_api(req):
        from ..sales import rounding as rnd
        ctx = ctx_of(req)
        if req.method == "PUT":
            ctx.require("settings.manage")
            b = await body(req)
            ml = b.get("manual_limit")
            if "manual_limit" in b and (isinstance(ml, bool) or not isinstance(ml, int) or not 0 <= ml <= rnd.MANUAL_MAX):
                raise ValidationFailed(msg("rounding.limit_invalid"))      # nothing saved
            if "step" in b:
                rnd.set_step(db, ctx, b["step"] if len(str(b["step"])) <= 20 else -1)      # no step is that long: refused, never cut
            if "manual_limit" in b:
                rnd.set_manual_limit(db, ctx, b.get("manual_limit"))
            return J({"step": rnd.step(db, ctx.org_id), "manual_limit": rnd.manual_limit(db, ctx.org_id)})
        ctx.require("sales.read")
        return J({"step": rnd.step(db, ctx.org_id), "manual_limit": rnd.manual_limit(db, ctx.org_id)})

    @handler
    async def ui_settings_api(req):
        from ..core import ui_settings
        ctx = ctx_of(req)
        if req.method == "PUT":
            b = _shaped(await body(req), "topbar", texts=("nav_main", "home"))
            for name in ("shortcuts", "pos_keys"):
                _shaped(_part(b, name), *_part(b, name))
            return J(ui_settings.save(db, ctx, b))
        return J(ui_settings.get(db, ctx.org_id))

    @handler
    async def dispensing_notes_api(req):
        from ..safety import dispensing
        ctx = ctx_of(req)
        if req.method == "PUT":
            return J(dispensing.save(db, ctx, (await body(req)).get("notes")))
        ctx.require("items.read")
        return J(dispensing.get(db, ctx.org_id))

    # ------------------------------------------------------------- people: PIN, approval, users
    def _local_only(req):
        if client_ip(req) not in ("127.0.0.1", "::1", "localhost", "testclient") and \
                os.environ.get("PHARM_ALLOW_REMOTE_QUICK") != "1":
            raise Forbidden("الدخول السريع من جهاز الصيدلية فقط", code="local_only")

    @handler
    async def quick_users(req):
        _local_only(req)
        return J({"users": people.quick_users(db)})

    @handler
    async def pin_login(req):
        _local_only(req)
        _auth_screen(req, screen_only=True)
        b = await body(req)
        users = {u["id"]: u for u in people.quick_users(db)}
        u = users.get(str(b.get("user_id", "")))
        if not u:
            raise Unauthorized(msg("auth.invalid_pin"), code="invalid_pin")
        pin_limiter.check((client_ip(req), u["id"]))
        res = people.pin_login(db, u["org_id"], u["id"], str(b.get("pin", "")), ip=client_ip(req),
                               user_agent=req.headers.get("user-agent"))
        ctx = accounts.resolve_session(db, res["token"])
        resp = J({"me": accounts.me(db, ctx), "expires_at": res["expires_at"]})
        end_other_session(req)
        cookie_set(req, resp, res["token"], secure=cookie_secure(req, s),
                   max_age=int(accounts.SESSION_TTL.total_seconds()))
        return resp

    @handler
    async def my_pin(req):
        ctx = ctx_of(req)
        b = await body(req)
        u = db.one("SELECT password_hash FROM users WHERE id=?", (ctx.user_id,))
        from ..core import security as _sec
        reauth_limiter.check(ctx.user_id)
        if not _sec.verify_password(str(b.get("password", "")), u["password_hash"]):
            raise ValidationFailed(msg("auth.current_password_wrong"))
        people.set_pin(db, ctx, ctx.user_id, str(b.get("pin", "")))
        return J({"ok": True})

    @handler
    async def my_password(req):
        # d-security 3: anyone signed in changes their own password here (the users screen needs users.manage).
        # Same guard as the own PIN: current password re-asked, 5 tries in 5 minutes; this device stays signed in
        ctx = ctx_of(req)
        b = await body(req)
        reauth_limiter.check(ctx.user_id)
        accounts.change_password(db, ctx, str(b.get("current_password", "")), str(b.get("password", "")),
                                 keep_token=req.state.session_token)
        return J({"ok": True})

    @handler
    async def my_prefs(req):
        ctx = ctx_of(req)
        return J(people.set_prefs(db, ctx, await body(req)))

    @handler
    async def item_merge(req):
        """Two cards of one item: GET names the likely ones, or puts two beside each other (?with=); POST makes them one, .../undo takes it back."""
        from ..catalog import merge_items
        ctx = await run_in_threadpool(ctx_of, req)
        merge_items.allowed(ctx)                           # before a word of what he sent is read
        if run := req.path_params.get("run"):
            return J(await run_in_threadpool(merge_items.bring if req.url.path.endswith("/bring") else merge_items.undo, db, ctx, run))
        if req.method == "GET":
            other = req.query_params.get("with")
            return J(await run_in_threadpool(merge_items.look, db, ctx, req.path_params["id"], other) if other else
                     await run_in_threadpool(merge_items.likely, db, ctx, req.path_params["id"]))
        b = await body(req)
        if not isinstance(b, dict):
            raise ValidationFailed(msg("api.body_invalid"))
        return J(await run_in_threadpool(merge_items.merge, db, ctx, req.path_params["id"], b.get("gone"), b.get("units")))

    @handler
    async def item_merge_setting(req):
        # moving stock from one card to another is stock, so it ships off and the owner opens it after trying it
        from ..catalog import merge_items
        ctx = ctx_of(req)
        ctx.require("settings.manage")
        if req.method == "PUT":
            return J(merge_items.set_on(db, ctx, await body(req)))
        return J({"on": merge_items.on(db, ctx.org_id)})

    @handler
    async def item_fix(req):
        """One ready correction of «فحص بيانات الأصناف», taken as the screen showed it; or taken back."""
        from ..catalog import item_fixes
        ctx = await run_in_threadpool(ctx_of, req)
        if fix := req.path_params.get("fix"):
            return J(await run_in_threadpool(item_fixes.undo, db, ctx, fix))
        b = await body(req)
        if not isinstance(b, dict):
            raise ValidationFailed(msg("api.body_invalid"))
        if "left" in b:
            return J(await run_in_threadpool(item_fixes.leave, db, ctx, req.path_params["id"], b.get("key"), b.get("text"), b["left"]))
        return J(await run_in_threadpool(item_fixes.accept, db, ctx, req.path_params["id"], b.get("key"), b.get("changes"), b.get("stock_price")))

    @handler
    async def item_names_spaced(req):
        """The spaces of the names, all together: {count} as the screen showed, or {undo: the press's number}."""
        from ..catalog import item_fixes
        ctx = await run_in_threadpool(ctx_of, req)
        b = await body(req)
        if not isinstance(b, dict):
            raise ValidationFailed(msg("api.body_invalid"))
        if b.get("undo"):
            return J(await run_in_threadpool(item_fixes.undo_spaces, db, ctx, b["undo"]))
        return J(await run_in_threadpool(item_fixes.tidy_spaces, db, ctx, b.get("count")))

    @handler
    async def item_health_api(req):
        from ..reports.item_health import item_health
        return J(await off_loop(item_health, db, ctx_of(req), key=req.query_params.get("key") or None,
                                limit=_qlimit(req, 200, 1_000_000)))

    @handler
    async def distribution_report(req):
        from ..reports import distribution as dist
        return J(await off_loop(dist.distribution, db, ctx_of(req)))

    @handler
    async def distribution_xlsx(req):
        """«جدول التوزيع» as an Excel file, built on the server from the same permission as the screen: the items
        sheet of a 30,000-item catalogue is too big to send to the screen and back (QA-29).

        The language is the person's own screen language when the link does not say one: a screen switched to
        English after it was drawn still hands over an English file, so the link is never the only word on it
        (the CI run that turned red on d97aaa0 caught exactly that race)."""
        from urllib.parse import quote
        from ..core import people
        from ..reports import distribution as dist
        ctx = ctx_of(req)
        lang = req.query_params.get("lang") or people.get_prefs(db, ctx.user_id).get("lang") or "ar"
        data = await off_loop(_sheet(dist.workbook), db, ctx, lang)
        name = "distribution-table.xlsx" if lang == "en" else "جدول التوزيع.xlsx"
        return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f"attachment; filename=distribution.xlsx; filename*=UTF-8''{quote(name)}",
                                 "Cache-Control": "no-store"})

    @handler
    async def item_pack_preview(req):
        from ..catalog import repack
        return J(repack.preview(db, ctx_of(req), req.path_params["id"],
                              int(p) if (p := req.query_params.get("pack") or "").isdigit() else -1))

    @handler
    async def item_pack_correct(req):
        from ..catalog import repack
        b = await body(req)
        return J(repack.correct_pack(db, ctx_of(req), req.path_params["id"], b.get("pack_size"), b.get("reason") or "",
                                     expected_pack=b.get("expected_pack"), base_unit_name=b.get("base_unit_name")))

    @handler
    async def move_pack_review(req):
        from ..dataimport import migration_review as review
        return J({"items": await off_loop(review.pack_rows, db, ctx_of(req))})

    @handler
    async def move_apply_pack_review(req):
        from ..dataimport import migration_review as review
        data = await body(req)
        return J(await run_in_threadpool(review.review_pack, db, ctx_of(req), req.path_params["id"],
                                         data.get("pack_size"), data.get("reason"), data.get("base_unit_name")))

    @handler
    async def move_customer_name_review(req):
        from ..dataimport import migration_review as review
        return J({"customers": await off_loop(review.customer_rows, db, ctx_of(req))})

    @handler
    async def move_apply_customer_name(req):
        from ..dataimport import migration_review as review
        data = await body(req)
        return J(await run_in_threadpool(review.apply_customer_name, db, ctx_of(req), req.path_params["id"],
                                data.get("name"), data.get("current_name")))

    @handler
    async def item_card_get(req):
        ctx = ctx_of(req)
        if invoice_id := req.query_params.get("purchase"):
            ctx = purch.receiving_context(ctx, invoice_id)
        return J(item_card.card(db, ctx, req.path_params["id"],
                                recent_purchases=req.query_params.get("recent_purchases") == "1"))

    @handler
    async def sections_suggest(req):
        from ..catalog import suggest_sections
        return J(await run_in_threadpool(suggest_sections.suggest, db, ctx_of(req)))

    @handler
    async def sections_apply(req):
        """Every item the program is sure of, filed together: only what the screen showed (section id: count)."""
        from ..catalog import suggest_sections
        b = _shaped(await body(req), texts=("off",))
        return J(await run_in_threadpool(suggest_sections.apply_sure, db, ctx_of(req), b.get("shown"), b.get("off") or []))

    @handler
    async def sections_undo(req):
        from ..catalog import suggest_sections
        b = _shaped(await body(req))
        return J(await run_in_threadpool(suggest_sections.undo, db, ctx_of(req), b.get("run")))

    @handler
    async def sections_by_form(req):
        from ..catalog import suggest_sections
        return J({"added": await run_in_threadpool(suggest_sections.add_form_sections, db, ctx_of(req))})

    @handler
    async def shelf_guide_view(req):
        from ..catalog import suggest_sections
        return J(await off_loop(suggest_sections.shelf_guide, db, ctx_of(req)))

    @handler
    async def contracts_api(req):
        from ..sales import contracts as k
        ctx = ctx_of(req)
        if req.method == "GET":
            return J({"contracts": k.listing(db, ctx)})
        return J({"contracts": k.save(db, ctx, await body(req), req.path_params.get("id"))})

    @handler
    async def contract_report(req):
        from ..sales import contracts as k
        qp = req.query_params
        return J(await off_loop(k.report, db, ctx_of(req), req.path_params["id"], qp.get("from", ""), qp.get("to", "")))

    @handler
    async def customer_contract(req):
        from ..sales import contracts as k
        from ..sales import customers as cu
        ctx = ctx_of(req)
        b = await body(req)
        k.link_customer(db, ctx, req.path_params["id"], b.get("contract_id") or None)
        return J(cu.profile(db, ctx, req.path_params["id"]))

    @handler
    async def audit_list(req):
        qp = req.query_params
        ctx = ctx_of(req)
        # the refusals counted since the last flush are written before the read snapshot opens (a write inside one
        # is refused): the screen the owner reads must show the tries that really happened (SD-04b)
        await run_in_threadpool(login_attempts.flush, db)
        return J(await off_loop(audit.listing, db, ctx, qp.get("from", ""), qp.get("to", ""),
                                qp.get("user") or None, qp.get("group") or None))

    @handler
    async def item_flags(req):
        """Mark many items at once: prescription only / often misused (items.write)."""
        ctx = ctx_of(req)
        ctx.require("items.write")
        b = await body(req)
        ids = b.get("item_ids")
        if not isinstance(ids, list) or not ids or len(ids) > 500 or not all(isinstance(i, str) for i in ids):
            raise ValidationFailed("اختر الأصناف (حتى 500 مرة واحدة)")
        ch = {k: int(bool(b[k])) for k in ("rx_required", "misuse_risk", "quick_pin") if k in b}
        if not ch:
            raise ValidationFailed("اختر العلامة")
        marks = ",".join("?" * len(ids))
        with db.transaction():
            n = db.execute(f"UPDATE items SET {', '.join(f'{k}=?' for k in ch)} WHERE org_id=? AND id IN ({marks})",
                           (*ch.values(), ctx.org_id, *ids)).rowcount
            audit.record(db, ctx, "item.flags", "item", None, after={**ch, "items": n})
        return J({"updated": n})

    @handler
    async def item_alternatives(req):
        return J(alts.for_item(db, ctx_of(req), req.path_params["id"]))

    @handler
    async def ingredients_list(req):
        return J(alts.ingredients(db, ctx_of(req)))

    @handler
    async def groups_api(req):
        ctx, gid = ctx_of(req), req.path_params.get("id")
        if req.method == "GET":
            return J({"groups": alts.list_groups(db, ctx)})
        if req.method == "DELETE":
            return J({"groups": alts.delete_group(db, ctx, gid)})
        return J({"groups": alts.save_group(db, ctx, _shaped(await body(req), "name", parts=("members",)), gid)})

    @handler
    async def pos_quick(req):
        return J(alts.quick_items(db, ctx_of(req)))

    @handler
    async def invoices_report(req):
        from ..reports import invoices
        qp = req.query_params
        offset = qp.get("offset") or "0"
        if not (offset.isascii() and offset.isdigit()) or len(offset) > 9:
            raise ValidationFailed(msg("reports.page_invalid"))
        return J(await off_loop(invoices.report, db, ctx_of(req), date_from=qp.get("from", ""), date_to=qp.get("to", ""),
                                 types=[t for t in qp.get("types", "").split(",") if t], q=qp.get("q"),
                                 item_id=qp.get("item") or None, user_id=qp.get("user") or None, with_lines=qp.get("lines") == "1",
                                 offset=int(offset), totals=qp.get("totals") != "0",
                                 after=qp.get("after") or None, until=qp.get("until") or None))

    @handler
    async def owner_report(req):
        from ..reports import owner
        fn = owner.REPORTS.get(req.path_params["kind"])
        if not fn:
            raise NotFound("التقرير غير موجود")
        qp = req.query_params
        return J(await off_loop(fn, db, ctx_of(req), qp.get("from", ""), qp.get("to", "")))

    @handler
    async def warnings_rep(req):
        from ..sales.service import warnings_report
        qp = req.query_params
        return J(await off_loop(warnings_report, db, ctx_of(req), qp.get("from", ""), qp.get("to", "")))

    @handler
    async def stock_reasons(req):
        from ..inventory import adjust
        from ..procurement import returns
        ctx_of(req)
        return J({"adjust": adjust.REASONS, "supplier_return": returns.REASONS, "up": list(adjust.UP_OK)})

    @handler
    async def item_adjust(req):
        from ..inventory import adjust
        b = await body(req)
        qd, st = b.get("qty_delta"), b.get("set_to")
        return J(adjust.adjust(db, ctx_of(req), req.path_params["id"], qty_delta=_int(qd, "qty") if qd not in (None, "") else None,
                               set_to=_int(st, "qty") if st not in (None, "") else None, batch_id=b.get("batch_id") or None,
                               reason=str(b.get("reason") or ""), note=b.get("note"),
                               new_batch=b.get("new_batch") if isinstance(b.get("new_batch"), dict) else None))

    @handler
    async def expired_bulk_api(req):
        """Owner 15/12/2026: every expired lot with a balance on one screen (GET), zeroed as ONE adjustment (POST)."""
        from ..inventory import expired_bulk as eb
        ctx = await run_in_threadpool(ctx_of, req)
        if req.method == "GET":
            return J(await off_loop(eb.candidates, db, ctx))
        b = await body(req)
        if not isinstance(b, dict):
            raise ValidationFailed(msg("api.body_invalid"))
        return J(await run_in_threadpool(eb.execute, db, ctx, b.get("lines"), b.get("reason"), b.get("value_cost")))

    @handler
    async def expired_bulk_preview_api(req):
        """What the zeroing would post (lots, items, units, value at cost); writes nothing."""
        from ..inventory import expired_bulk as eb
        ctx = await run_in_threadpool(ctx_of, req)
        b = await body(req)
        if not isinstance(b, dict):
            raise ValidationFailed(msg("api.body_invalid"))
        return J(await run_in_threadpool(eb.preview, db, ctx, b.get("lines"), b.get("reason")))

    @handler
    async def expired_bulk_settings_api(req):
        from ..inventory import expired_bulk as eb
        ctx = await run_in_threadpool(ctx_of, req)
        if req.method == "PUT":
            b = await body(req)
            if not isinstance(b, dict):
                raise ValidationFailed(msg("api.body_invalid"))
            return J(await run_in_threadpool(eb.set_enabled, db, ctx, b.get("enabled")))
        ctx.require(eb.PERMISSION)
        return J({"enabled": eb.enabled(db, ctx.org_id)})

    @handler
    async def expired_returns_api(req):
        """Decision 715 of 2026: the expired go back to the supplier. The whole screen (GET), what is put apart (POST), the switch (PUT)."""
        from ..procurement import expired_returns as er
        ctx = await run_in_threadpool(ctx_of, req)
        if req.method == "GET":
            return J({"early": await off_loop(er.early, db, ctx)} if req.query_params.get("early") == "1" else await off_loop(er.board, db, ctx))
        b = await body(req)
        if not isinstance(b, dict):
            raise ValidationFailed(msg("api.body_invalid"))
        if req.method == "PUT":
            return J(await run_in_threadpool(er.set_enabled, db, ctx, b.get("enabled")))
        return J(await run_in_threadpool(er.set_aside, db, ctx, b.get("lines")))

    @handler
    async def expired_returns_undo(req):
        from ..procurement import expired_returns as er
        return J(await run_in_threadpool(er.undo, db, await run_in_threadpool(ctx_of, req), req.path_params["id"]))

    @handler
    async def expired_request_api(req):
        """One request to one supplier: made, cancelled, or closed by his receipt."""
        from ..procurement import expired_returns as er
        ctx = await run_in_threadpool(ctx_of, req)
        b = await body(req)
        if not isinstance(b, dict):
            raise ValidationFailed(msg("api.body_invalid"))
        rid, action = req.path_params.get("id"), req.path_params.get("action")
        if not rid:
            return J(await run_in_threadpool(er.ask, db, ctx, b.get("supplier_id"), b.get("rows"), b.get("requested_on")))
        if action == "cancel":
            return J(await run_in_threadpool(er.cancel, db, ctx, rid))
        if action == "received":
            return J(await run_in_threadpool(er.received, db, ctx, rid, b.get("received_on"), b.get("receipt_no"), b.get("lines")))
        raise NotFound(msg("backup.bad_action"))

    @handler
    async def expired_request_page(req):
        """A4: the request to the supplier, and the notice to the Authority's branch on a sheet of its own; or the letter to a supplier
        whose days have passed (?late=1)."""
        from ..core.clock import local_today
        from ..procurement import expired_papers, expired_returns as er
        ctx = ctx_of(req)
        org, q = expired_papers.pharmacy(db, ctx.org_id), er.paper(db, ctx, req.path_params["id"])
        late = req.query_params.get("late") == "1" and q["days_left"] < 0 and not q["closed"]
        page = expired_papers.reminder_page(org, q, local_today().isoformat()) if late else expired_papers.request_page(org, q)
        return Response(page, media_type="text/html; charset=utf-8")

    @handler
    async def early_request_page(req):
        """A4: what will not sell before its date, asked of the supplier it came from while it is still good."""
        from ..core.clock import local_today
        from ..procurement import expired_papers, expired_returns as er
        ctx = await run_in_threadpool(ctx_of, req)
        rows = await off_loop(er.early_of, db, ctx, req.query_params.get("supplier", ""))
        page = expired_papers.early_page(expired_papers.pharmacy(db, ctx.org_id), rows[0]["supplier"], rows, local_today().isoformat())
        return Response(page, media_type="text/html; charset=utf-8")

    @handler
    async def expired_register_page(req):
        from ..procurement import expired_papers, expired_returns as er
        ctx, qp = ctx_of(req), req.query_params
        a, b = qp.get("from", ""), qp.get("to", "")
        return Response(expired_papers.register_page(expired_papers.pharmacy(db, ctx.org_id), er.register(db, ctx, a, b), a, b), media_type="text/html; charset=utf-8")

    @handler
    async def batch_expiry_correct(req):
        """Review 14/12/2026 F7: correct a wrong expiry date on an existing lot (reason, audit row, notice)."""
        from ..inventory import adjust
        b = await body(req)
        if not isinstance(b, dict):
            raise ValidationFailed("البيانات غير صحيحة")
        ctx = await run_in_threadpool(ctx_of, req)
        return J(await run_in_threadpool(lambda: adjust.correct_expiry(
            db, ctx, req.path_params["id"], req.path_params["batch_id"],
            expiry=b.get("expiry"), reason=str(b.get("reason") or ""))))

    @handler
    async def losses_report(req):
        from ..inventory import adjust
        qp = req.query_params
        return J(await off_loop(adjust.loss_report, db, ctx_of(req), qp.get("from", ""), qp.get("to", "")))

    @handler
    async def supplier_returns_api(req):
        from ..procurement import returns
        ctx = ctx_of(req)
        rid = req.path_params.get("id")
        if req.method == "GET":
            qp = req.query_params
            if rid == "suggest":
                return J({"unit_value": returns.suggest_value(db, ctx, qp.get("item", ""), qp.get("batch") or None,
                                                              qp.get("supplier") or None)})
            if rid == "invoice":        # part 3 item 6b: load an approved purchase invoice to return from
                return J(returns.from_invoice(db, ctx, qp.get("supplier", ""), qp.get("no", ""), qp.get("id") or None))
            if rid == "invoices":       # review h7: pick the invoice from the supplier's list
                return J(returns.invoices_for(db, ctx, qp.get("supplier", ""), qp.get("item") or None))
            if rid == "cap":            # owner 05/12: how many of this supplier's boxes are still returnable
                return J(returns.cap_for(db, ctx, qp.get("supplier", ""), qp.get("item", ""), qp.get("batch") or None))
            if rid:
                return J(returns.get(db, ctx, rid))
            return J(returns.listing(db, ctx, qp.get("from", ""), qp.get("to", ""), qp.get("supplier") or None))
        b = await body(req)
        if b.get("invoice_id"):
            return J(returns.create_from_invoice(db, ctx, str(b.get("supplier_id") or ""), str(b["invoice_id"]),
                                                 b.get("lines") or [], credit_note_no=b.get("credit_note_no"),
                                                 note=b.get("note"), partial_bonus_reason=b.get("partial_bonus_reason")))
        return J(returns.create(db, ctx, str(b.get("supplier_id") or ""), b.get("lines") or [], b.get("note"),
                                explicit_unit_values=True))

    @handler
    async def supplier_return_page(req):
        """Printable return slip (A4) for the supplier's representative to sign."""
        from ..procurement import returns
        ctx = ctx_of(req)
        r = returns.get(db, ctx, req.path_params["id"], on_paper=True)
        org = db.one("SELECT name FROM organizations WHERE id=?", (ctx.org_id,))["name"]
        e = _html.escape
        m = lambda p: f"{(p or 0) / 100:,.2f}"  # noqa: E731
        show = "total" in r
        taxed = show and bool(r.get("tax_total"))       # part 3 item 6b: the tax credited back, on its own column
        from ..printing import settings as rs
        when = rs.fmt_when(accounts.parse_iso(r["created_at"]).astimezone(), rs.get(db, ctx.org_id)["time_format"])  # #206
        # owner 15/12/2026: the slip counts the supplier's boxes, one row a line (its piaster pieces put back together)
        rows = "".join(
            f"<tr><td>{i}</td><td>{e(l['name'])}</td><td>{e(l['batch_no'] or '')}</td>"
            f"<td class='n'><bdi dir='ltr'>{e(rs.fmt_month(l['expiry_date']))}</bdi></td><td>{e(l['qty_text'])}{' (بونص)' if l['is_bonus'] else ''}</td><td>{e(l['reason_label'])}</td>"
            + (f"<td>{m(l['box_price'])}{'' if l['price_per'] == 'علبة' else ' للوحدة'}</td>" + (f"<td>{m(l['tax'])}</td>" if taxed else "")
               + f"<td>{m(l['value'])}</td>" if show else "") + "</tr>"
            for i, l in enumerate(returns.slip_lines(r["lines"]), 1))
        page = f"""<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>مرتجع للمورد {r['return_no']}</title>
<link rel="stylesheet" href="/static/doc.css"></head><body><main class="doc">
<header><h1>{e(org)}</h1><h2>إذن مرتجع للمورد رقم {r['return_no']}</h2>
<p>المورد: <b>{e(r['supplier'])}</b> · التاريخ: <bdi dir="ltr">{when}</bdi> · سجّله: {e(r['by_name'] or '')}{f" · إشعار المورد: {e(r['credit_note_no'])}" if r.get('credit_note_no') else ''}</p></header>
<table><thead><tr><th>#</th><th>الصنف</th><th>التشغيلة</th><th>الصلاحية</th><th>الكمية (علبة)</th><th>السبب</th>
{'<th>سعر العلبة</th>' + ('<th>الضريبة</th>' if taxed else '') + '<th>القيمة</th>' if show else ''}</tr></thead><tbody>{rows}</tbody>
{f'<tfoot><tr><th colspan="{8 if taxed else 7}">الإجمالي</th><th>{m(r["total"])}</th></tr></tfoot>' if show else ''}</table>
{f'<p>ملاحظة: {e(r["note"])}</p>' if r.get('note') else ''}
<div class="sign"><p>توقيع الصيدلية: ................</p><p>توقيع مندوب المورد: ................</p></div>
</main><script src="/static/print.js"></script></body></html>"""
        return Response(page, media_type="text/html; charset=utf-8")

    @handler
    async def item_moves(req):
        qp = req.query_params
        return J(item_card.movements(db, ctx_of(req), req.path_params["id"], qp.get("from", ""), qp.get("to", ""),
                                     qp.get("type"), scope=qp.get("scope") or "all"))

    @handler
    async def item_action(req):
        ctx = ctx_of(req)
        iid, action = req.path_params["id"], req.path_params["action"]
        b = await body(req)
        if action == "shortage":
            item_card.set_shortage(db, ctx, iid, bool(b.get("on")))
        elif action == "shortage-note":
            from ..procurement import suppliers as sup
            return J({"note": sup.set_shortage_note(db, ctx, iid, b.get("note"), b.get("qty"))})
        elif action == "price-revert":
            return J(await run_in_threadpool(catalog.revert_stock_reprice, db, ctx, iid, str(b.get("reprice_id") or "")))
        elif action == "category":
            item_card.set_category(db, ctx, [iid], b.get("category_id") or None)
        elif action == "barcode":
            if b.get("remove"):
                item_card.remove_barcode(db, ctx, iid, str(b.get("barcode", "")))
            else:
                catalog.add_barcode(db, ctx, iid, str(b.get("barcode", "")))
        else:
            raise ValidationFailed("عملية غير معروفة")
        return J(item_card.card(db, ctx, iid))

    @handler
    async def categories_list(req):
        return J({"categories": item_card.list_categories(db, ctx_of(req))})

    @handler
    async def categories_save(req):
        ctx = ctx_of(req)
        b = await body(req)
        return J(item_card.save_category(db, ctx, b, req.path_params.get("id")))

    @handler
    async def categories_assign(req):
        ctx = ctx_of(req)
        b = _shaped(await body(req), texts=("item_ids",))
        if b.get("sitting") is True:           # a press in the list of the doubtful: taken back with the sitting
            from ..catalog import suggest_sections
            return J({"updated": await run_in_threadpool(suggest_sections.file_one, db, ctx, b.get("item_ids") or [], b.get("category_id") or None, b.get("hand") is True)})
        n = item_card.set_category(db, ctx, b.get("item_ids") or [], b.get("category_id") or None)
        return J({"updated": n})

    @handler
    async def suppliers_all(req):
        from ..procurement import suppliers as sup
        return J({"suppliers": sup.listing(db, ctx_of(req))})

    @handler
    async def supplier_account(req):
        from ..procurement import suppliers as sup
        ctx = ctx_of(req)
        if req.method == "PATCH":
            return J(sup.update(db, ctx, req.path_params["id"], await body(req)))
        return J(sup.account(db, ctx, req.path_params["id"]))

    @handler
    async def supplier_pay(req):
        from ..procurement import suppliers as sup
        ctx = ctx_of(req)
        b = await body(req)
        sid = req.path_params["id"]
        method = str(b.get("method", ""))
        source = b.get("source")
        if source is not None and not isinstance(source, str):
            raise ValidationFailed(msg("api.body_invalid"), code="wrong_shape", details={"field": "source"})
        second = {k: b[k] for k in ("second_of", "second_why") if b.get(k)}        # his answer when the same sum was paid within a day
        disc = b.get("discount")
        disc_bp = b.get("discount_bp")
        if source in (None, "") and disc in (None, "", 0) and disc_bp in (None, ""):
            # an older screen: the drawer, or (owner only) outside the program's accounts
            if method not in ("drawer", ""):
                money.check_source(db, ctx, money.OUTSIDE)
            return J(sup.pay(db, ctx, sid, _int(b.get("amount"), "amount"), method, b.get("note"), b.get("ref"), **second))
        if disc_bp not in (None, ""):
            paid, discount = reconcile.split_payment(settle=_int(b.get("settle"), "settle"),
                                                     percent_bp=_int(disc_bp, "discount_bp"))
        else:
            paid, discount = reconcile.split_payment(paid=_int(b.get("amount"), "amount"),
                                                     discount=_int(disc or 0, "discount"))
        with db.transaction():
            lid = sup.pay_from(db, ctx, sid, paid, source, method=method, note=b.get("note"), ref=b.get("ref"), **second)
            if discount:
                reconcile.supplier_discount(db, ctx, sid, discount, payment_id=lid, note=b.get("discount_note"))
        out = sup.account(db, ctx, sid) if ctx.can("suppliers.read") else {"id": sid}
        return J({**out, "paid": paid, "discount": discount, "payment_id": lid})

    @handler
    async def export_xlsx(req):
        from urllib.parse import quote
        from ..reports.export import xlsx
        ctx_of(req)                                   # signed in; the content is what the screen already shows
        b = _shaped(await body(req), "filename", parts=("sheets",))
        _check_shape({"filename": b.get("filename")})          # not looked at with the body: a table's cells are thousands
        for sheet in b.get("sheets") or []:
            if not isinstance(_shaped(sheet, parts=("columns",)).get("rows") or [], list):
                raise ValidationFailed(msg("api.body_invalid"), code="wrong_shape", details={"field": "rows"})
        data = await run_in_threadpool(_sheet(xlsx), b)
        name = re.sub(r'[\\/:*?"<>|]', " ", str(b.get("filename") or "report"))[:80].strip() or "report"
        return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f"attachment; filename=report.xlsx; filename*=UTF-8''{quote(name)}.xlsx",
                                 "Cache-Control": "no-store"})

    @handler
    async def sale_attach(req):
        from ..sales import attachments as att
        ctx = ctx_of(req)
        data, name, fields = await _upload(req)
        return J(await run_in_threadpool(att.attach, db, s.upload_dir, ctx, req.path_params["id"], data, name, fields.get("note")))

    @handler
    async def attachment_get(req):
        from ..sales import attachments as att
        return _kept_file(*att.file(db, s.upload_dir, ctx_of(req), req.path_params["id"]))

    @handler
    async def attachment_review(req):
        from ..sales import attachments as att
        b = await body(req)
        amount = b.get("amount")
        if amount is not None:                      # part of the transfer arrived (#324 M2-01)
            amount = _int(amount, "amount")
        return J(att.review(db, ctx_of(req), req.path_params["id"], bool(b.get("ok")), b.get("note"), amount=amount))

    # ------------------------------------------------------------- E-Stock history (read only) and old-invoice returns
    def estock_move_context(req):
        ctx = ctx_of(req)
        if client_ip(req) not in ("127.0.0.1", "::1", "localhost", "testclient"):
            raise Forbidden(msg("api.estock_local_only"), code="local_only")
        return ctx

    @handler
    async def estock_move_status(req):
        return J(await run_in_threadpool(estock_move.status, estock_move_context(req)))

    @handler
    async def estock_move_start(req):
        ctx = estock_move_context(req)
        b = await body(req)
        await run_in_threadpool(estock_move.start, ctx, replace_id=b.get("replace_id"), database=b.get("database"))
        return J({}, status_code=202)

    @handler
    async def estock_available(req):
        from ..dataimport import estock_history as eh
        ctx = ctx_of(req)
        if not any(ctx.allowed(p) for p in ("sales.read", "items.read", "purchases.read", "suppliers.read")):
            ctx.require("sales.read")             # only someone who may open one of the history screens asks
        return J({"available": eh.available(db)})

    @handler
    async def estock_invoices(req):
        from ..dataimport import estock_history as eh
        qp = req.query_params
        return J({"invoices": await off_loop(eh.invoices, db, ctx_of(req), qp.get("kind") or "sale",
                                             q=qp.get("q") or None, date_from=qp.get("from") or None,
                                             date_to=qp.get("to") or None, party_id=qp.get("party") or None,
                                             item_id=qp.get("item") or None, ticket=qp.get("ticket") or None,
                                             limit=_int(qp.get("limit") or 200, "limit"))})

    @handler
    async def estock_period(req):
        """E-Stock's own totals per day or month (read-only, tagged), with the period's total added from the exact
        values and rounded once: the history side of a report that crosses the move. Never added into the
        program's own figures."""
        from ..dataimport import estock_history as eh
        qp = req.query_params
        rows, tot = await off_loop(eh.period_with_total, db, ctx_of(req), qp.get("from") or None, qp.get("to") or None,
                                   by=qp.get("by") or "month", supplier_id=qp.get("supplier") or None)
        return J({"source": eh.SOURCE, "rows": rows, "total": tot or {"source": eh.SOURCE}})

    @handler
    async def estock_invoice(req):
        from ..dataimport import estock_history as eh
        return J(await off_loop(eh.invoice, db, ctx_of(req), req.path_params["kind"], req.path_params["id"]))

    @handler
    async def estock_customer_items(req):
        from ..dataimport import estock_history as eh
        return J({"items": await off_loop(eh.customer_items, db, ctx_of(req), req.path_params["id"])})

    @handler
    async def estock_item_history(req):
        from ..dataimport import estock_history as eh
        qp = req.query_params   # the period and the kind are the archive's, so they filter before the newest 500
        return J({"history": await off_loop(eh.item_history, db, ctx_of(req), req.path_params["id"],
                                            kind=qp.get("kind") or None, date_from=qp.get("from") or None,
                                            date_to=qp.get("to") or None)})

    @handler
    async def estock_statement(req):
        from ..dataimport import estock_history as eh
        return J(await off_loop(eh.statement_with_opening, db, ctx_of(req), req.path_params["kind"],
                                req.path_params["id"]))

    @handler
    async def estock_return_lines(req):
        from ..sales import estock_returns as er
        return J({"lines": await off_loop(er.invoice_lines, db, ctx_of(req), req.path_params["id"])})

    @handler
    async def estock_return(req):
        """A return against an old E-Stock sale (#346): money back only the way it was received, never more."""
        from ..sales import estock_returns as er
        ctx = await run_in_threadpool(ctx_of, req)
        b = await body(req)
        raw = b.get("lines")
        if not isinstance(raw, dict) or not raw:
            raise ValidationFailed(msg("sale.return_items"), code="empty_return")
        lines = {str(k): _int(v, "qty") for k, v in raw.items()}
        key = req.headers.get("idempotency-key", "").strip()
        return J(await run_in_threadpool(er.return_items, db, ctx, req.path_params["id"], lines,
                                         reason=str(b.get("reason") or ""), key=key),
                 status_code=201)

    @handler
    async def transfers_report(req):
        from ..sales import attachments as att
        qp = req.query_params
        return J(await off_loop(att.transfers, db, ctx_of(req), qp.get("from", ""), qp.get("to", "")))

    @handler
    async def exp_sched(req):
        from ..finance import schedules
        ctx = ctx_of(req)
        sid = req.path_params.get("id")
        if req.method == "GET":
            return J({"schedules": schedules.listing(db, ctx)})
        b = await body(req)
        if sid and b.get("action") == "pay":
            amt = b.get("amount")
            exp = b.get("expected_amount")
            return J(schedules.pay(db, ctx, sid, _int(amt, "amount") if amt not in (None, "") else None,
                                   b.get("paid_from") or None, b.get("note"),
                                   period=b["period"] if b.get("period") not in (None, "") else None,
                                   expected_amount=_int(exp, "amount") if exp not in (None, "") else None))
        if sid and b.get("action") == "skip":
            return J({"schedules": schedules.skip(db, ctx, sid, str(b.get("period", "")))})
        if "amount" in b and b["amount"] not in (None, ""):
            b["amount"] = _int(b["amount"], "amount")
        return J(schedules.save(db, ctx, b, sid))

    @handler
    async def supplier_statement(req):
        from ..procurement import suppliers as sup
        qp = req.query_params
        return J(sup.statement(db, ctx_of(req), req.path_params["id"], qp.get("from", ""), qp.get("to", "")))

    @handler
    async def supplier_statements(req):
        from ..procurement import suppliers as sup
        qp = req.query_params
        return J(sup.statements(db, ctx_of(req), qp.get("from", ""), qp.get("to", ""), qp.get("type") or None))

    @handler
    async def shortages_list(req):
        from ..procurement import suppliers as sup
        return J({"items": sup.shortages(db, ctx_of(req))})

    # ------------------------------------------------------------- كشكول النواقص (the shortage book)
    # The staff write from their own accounts; each message keeps its author and its time. Nothing leaves
    # the device: the pictures are files under this pharmacy's own upload folder.
    async def _book_upload(req) -> tuple[dict, list[tuple[bytes, str]]]:
        from ..procurement import shortage_book as book
        ctype = req.headers.get("content-type", "").lower()
        if "json" in ctype:                    # a client with no picture: the text alone as JSON
            b = await body(req)
            if b.get("images"):
                raise ValidationFailed("الصور تُرفع كـ multipart/form-data")
            return {"text": str(b.get("text") or ""), "reply_to": b.get("reply_to") or None}, []
        if "multipart/form-data" not in ctype and "application/x-www-form-urlencoded" not in ctype:
            raise ValidationFailed("ارفع الصور كـ multipart/form-data")
        # the book's own ceiling, not the generic upload one: a bigger request is refused from its Content-Length
        # before a single byte is read (review 14/12, P2)
        _length_guard(req, book.MAX_IMAGES * book.MAX_IMAGE_BYTES + 64 * 1024, required=True)
        # one more than the book takes, so the fifth picture is refused by the service with its Arabic message
        form = await req.form(max_files=book.MAX_IMAGES + 1, max_fields=4)
        ups = form.getlist("image") if hasattr(form, "getlist") else []
        images = []
        for up in ups:
            if not hasattr(up, "read"):
                continue
            try:
                data = await up.read(s.max_upload_bytes + 1)
            finally:
                await up.close()
            if len(data) > s.max_upload_bytes:
                raise ValidationFailed(msg("api.file_too_big"))
            await run_in_threadpool(uploads.check, data)
            images.append((data, up.filename or ""))
        return {"text": str(form.get("text") or ""), "reply_to": form.get("reply_to") or None}, images

    @handler
    async def shortage_book_view(req):
        from ..procurement import shortage_book as book
        ctx = ctx_of(req)
        if req.method == "POST":
            sent, images = await _book_upload(req)
            return J(await run_in_threadpool(book.post, db, s.upload_dir, ctx, sent["text"], images,
                                             sent["reply_to"]))
        qp = req.query_params
        # الشكل الجديد مغلق: نفس الرد الذي تعرفه الشاشة القديمة، بلا أي حقل من المحادثة
        chat = book.chat_enabled(db, ctx.org_id)
        ids = [i for i in (qp.get("ids") or "").split(",") if i][:100]
        return J({"items": await off_loop(book.listing, db, ctx, _qlimit(req, 200, 500),
                                          qp.get("after") or None, chat, qp.get("before") or None),
                  "chat": chat,
                  "states": await off_loop(book.states, db, ctx, ids) if chat and ids else []})

    @handler
    async def shortage_book_settings(req):
        from ..procurement import shortage_book as book
        return J(await off_loop(book.chat_state, db, ctx_of(req)))

    @handler
    async def shortage_book_switch(req):
        from ..procurement import shortage_book as book
        b = await body(req)
        return J(await run_in_threadpool(book.set_chat_enabled, db, ctx_of(req), b.get("on")))

    @handler
    async def shortage_book_seen(req):
        from ..procurement import shortage_book as book
        b = await body(req)
        return J(await run_in_threadpool(book.seen, db, ctx_of(req), str(b.get("id") or "")))

    @handler
    async def shortage_book_check(req):
        from ..procurement import shortage_book as book
        b = await body(req)
        return J(await off_loop(book.convert_check, db, ctx_of(req), req.path_params["id"],
                                str(b.get("item_id") or "")))

    @handler
    async def shortage_book_convert(req):
        from ..procurement import shortage_book as book
        b = await body(req)
        return J(await run_in_threadpool(book.convert, db, ctx_of(req), req.path_params["id"],
                                         str(b.get("item_id") or ""), b.get("qty")))

    @handler
    async def shortage_book_mark(req):
        from ..procurement import shortage_book as book
        b = await body(req)
        return J(await run_in_threadpool(book.mark, db, ctx_of(req), req.path_params["id"],
                                         req.path_params["cid"], b.get("status")))

    @handler
    async def shortage_book_image(req):
        from ..procurement import shortage_book as book
        return _kept_file(*await run_in_threadpool(book.image, db, s.upload_dir, ctx_of(req), req.path_params["id"]))

    # ------------------------------------------------------------- رسائل ومهام بين الموظفين (app/staff/messages.py)
    @handler
    async def staff_messages_view(req):
        from ..staff import messages as sm
        ctx = ctx_of(req)
        if req.method == "POST":
            b = await body(req)
            return J(await run_in_threadpool(sm.post, db, ctx, b.get("to"), b.get("text"), b.get("task", False),
                                             b.get("due"), b.get("reply_to")))
        qp = req.query_params
        return J(await off_loop(sm.conversation, db, ctx, qp.get("with") or "", _qlimit(req, 50, sm.MAX_PAGE),
                                qp.get("before") or None))

    @handler
    async def staff_messages_people(req):
        from ..staff import messages as sm
        ctx = ctx_of(req)
        return J({"people": await off_loop(sm.people, db, ctx), "tasks": await off_loop(sm.tasks, db, ctx)})

    @handler
    async def staff_messages_summary(req):
        from ..staff import messages as sm
        return J(await off_loop(sm.summary, db, ctx_of(req)))

    @handler
    async def staff_messages_seen(req):
        from ..staff import messages as sm
        return J(await run_in_threadpool(sm.seen, db, ctx_of(req), req.path_params["id"]))

    @handler
    async def staff_messages_state(req):
        from ..staff import messages as sm
        b = await body(req)
        return J(await run_in_threadpool(sm.set_state, db, ctx_of(req), req.path_params["id"], b.get("state")))

    @handler
    async def customers_all(req):
        from ..sales import customers as cu
        qp = req.query_params
        return J({"customers": cu.listing(db, ctx_of(req), qp.get("q", ""), qp.get("only") or None,
                                          sort=qp.get("sort") or None)})

    @handler
    async def customers_phone_doubles(req):
        from ..sales import customers as cu
        return J({"doubles": cu.phone_doubles(db, ctx_of(req))})

    @handler
    async def customer_profile(req):
        from ..sales import customers as cu
        ctx = ctx_of(req)
        if req.method == "PATCH":
            b = await body(req)
            _plain(b, "phone", "phone2", "phone3", "notes")
            return J(cu.update(db, ctx, req.path_params["id"], b))
        return J(cu.profile(db, ctx, req.path_params["id"]))

    @handler
    async def customer_refill(req):
        from ..sales import customers as cu
        ctx = ctx_of(req)
        b = await body(req)
        cid = req.path_params["id"]
        if b.get("prepare"):
            return J({"sale_id": cu.prepare_refill(db, ctx, cid)})
        if b.get("whatsapp"):
            return J(cu.whatsapp_reminder(db, ctx, cid))
        if b.get("remove"):
            return J(cu.remove_refill(db, ctx, cid, str(b.get("item_id", ""))))
        return J(cu.save_refill(db, ctx, cid, str(b.get("item_id", "")), _int(b.get("qty_base"), "الكمية"),
                                _int(b.get("every_days", 30), "المدة")))

    @handler
    async def expenses_list(req):
        ctx = ctx_of(req)
        qp = req.query_params
        flt = dict(status=qp.get("status") or None, month=qp.get("month") or None, date_from=qp.get("from") or None,
                   date_to=qp.get("to") or None)
        return J(await off_loop(lambda: {"expenses": fin.listing(db, ctx, **flt), "totals": fin.totals(db, ctx, **flt),
                                         "categories": fin.categories(db, ctx),
                                         "manager_limit": fin.manager_limit(db, ctx.org_id)}))

    @handler
    async def expenses_add(req):
        ctx = ctx_of(req)
        b = await body(req)
        if b.get("new_category"):
            return J({"categories": fin.add_category(db, ctx, str(b["new_category"]))})
        return J(fin.record(db, ctx, category_id=str(b.get("category_id", "")), amount=_int(b.get("amount"), "amount"),
                            paid_from=str(b.get("paid_from", "")), note=b.get("note"), spent_on=b.get("spent_on")),
                 status_code=201)

    @handler
    async def expenses_decide(req):
        ctx = ctx_of(req)
        b = await body(req)
        return J(fin.decide(db, ctx, req.path_params["id"], b.get("approve"), b.get("reason")))

    @handler
    async def profit_report(req):
        qp = req.query_params
        return J(await off_loop(fin.profit, db, ctx_of(req), qp.get("from", ""), qp.get("to", "")))

    @handler
    async def cost_per_lot_report(req):
        """«التكلفة: كل علبة بخصمها» (ADR-032): both ways of costing side by side; reads only."""
        from ..reports import cost_per_lot
        ctx = await run_in_threadpool(ctx_of, req)
        return J(await off_loop(cost_per_lot.report, db, ctx))

    @handler
    async def cost_per_lot_switch(req):
        """The owner's switch: {enabled: true | false}. It takes effect on the first day of a month."""
        from ..inventory import layers
        ctx = await run_in_threadpool(ctx_of, req)
        b = await body(req)
        if not isinstance(b, dict):
            raise ValidationFailed(msg("api.body_invalid"))
        return J(await run_in_threadpool(layers.choose, db, ctx, b.get("enabled")))

    def backup_health() -> dict:
        """The last good automatic backup and whether it is late: red when the last run failed, or the last good
        one (a run that found no changes counts) is older than two intervals. `green` is the home card's own
        question (walk 06/12, defect 3): a verified copy off this device, inside a sane age, as well."""
        from datetime import datetime, timedelta
        st, cfg = autob.state(), autob.settings()
        interval = int(cfg.get("interval_min") or 60)
        times = [st.get("last_at")] + ([st.get("last_check_at")] if st.get("last_ok") else [])
        good = None
        for t in times:
            try:
                d = datetime.fromisoformat(t) if t else None
            except (TypeError, ValueError):
                d = None
            if d and d <= datetime.now() and (good is None or d > good):
                good = d
        failed = st.get("last_ok") is False
        late = good is not None and datetime.now() - good > timedelta(minutes=2 * interval)
        card = autob.owner_card()
        return {"last_good_at": good.isoformat(timespec="seconds") if good else None, "ok": st.get("last_ok"),
                "failed": failed, "late": late, "warn": failed or late, "interval_min": interval,
                "last_fail_at": st.get("last_fail_at"), "last_error": st.get("last_error") if failed else None,
                "offsite_error": st.get("offsite_error"), **card}

    @handler
    async def day_health_view(req):
        """Part 3 item 4: the day's checks at shift close and the PC check, read only."""
        from ..reports import dayhealth
        ctx = ctx_of(req)

        def run():
            return {"day": dayhealth.day_checks(db, ctx, backup=backup_health()),
                    "pc": dayhealth.pc_checks(db, s.data_dir, org_id=ctx.org_id, backup_dir=s.backup_path)}
        return J(await off_loop(run))

    @handler
    async def backup_health_view(req):
        ctx = await run_in_threadpool(ctx_of, req)
        ctx.require("settings.manage")
        return J(await run_in_threadpool(backup_health))

    @handler
    async def home_view(req):
        from ..reports import service as rep_svc
        ctx = ctx_of(req)
        out = await off_loop(rep_svc.home, db, ctx)
        if ctx.can("settings.manage"):
            st = autob.state()
            out["backup"] = {"last_at": st.get("last_at"), "ok": st.get("last_ok"), "offsite_error": st.get("offsite_error"),
                             **backup_health()}
            out["restore_result"] = restore_report()      # after a restore: what came back, counted
        return J(out)

    @handler
    async def reports_sales(req):
        from ..reports import service as rep_svc
        qp = req.query_params
        return J(await off_loop(rep_svc.sales_report, db, ctx_of(req), qp.get("from", ""), qp.get("to", "")))

    @handler
    async def reports_stock(req):
        from ..reports import service as rep_svc
        return J(await off_loop(rep_svc.stock_report, db, ctx_of(req)))

    @handler
    async def reports_expiry(req):
        """The whole shelf by expiry (review 14/12 F2/F3): expired, month by month, and stock with no date."""
        from ..reports import expiry as exp_svc
        return J(await off_loop(exp_svc.expiry_overview, db, ctx_of(req)))

    @handler
    async def reports_expiry_list(req):
        from ..reports import expiry as exp_svc
        qp = req.query_params

        def whole(name, default):
            raw = qp.get(name)
            if raw is None or raw == "":
                return default
            if not raw.isascii() or not raw.isdigit() or len(raw) > 9:
                raise ValidationFailed(msg("api.limit_invalid"), code="expiry_page_invalid")
            return int(raw)
        return J(await off_loop(exp_svc.expiry_list, db, ctx_of(req), qp.get("group", ""), month=qp.get("month") or None,
                                offset=whole("offset", 0), limit=whole("limit", exp_svc.PAGE_DEFAULT)))

    @handler
    async def expiry_alert(req):
        """The bottom strip on every screen: the near-expiry count with the owner's months (read only)."""
        from ..core import staff_ui
        from ..reports import service as rep_svc
        ctx = ctx_of(req)
        ctx.require("inventory.read")     # exactly the permission the expiry list it opens needs (sweep 5/12)
        v = await off_loop(staff_ui.get, db, ctx.org_id)
        if not v["alerts_on"]:
            return J({"on": False, "months": v["expiry_months"], "expired": 0, "near": 0, "nearest": []})
        return J(await off_loop(rep_svc.expiry_strip, db, ctx, v["expiry_months"]))

    @handler
    async def feedback_view(req):
        from ..core import feedback as fb
        ctx = ctx_of(req)
        if req.method == "POST":
            b = _shaped(await body(req), "kind", "text", "screen", "reply", "status")
            if b.get("id"):
                fb.set_status(db, ctx, str(b["id"]), str(b.get("status", "")), b.get("reply"))
                return J({"items": fb.listing(db, ctx)})
            return J(fb.add(db, ctx, str(b.get("kind", "")), str(b.get("text", "")), b.get("screen")), status_code=201)
        return J({"items": fb.listing(db, ctx)})

    @handler
    async def register_settings(req):
        ctx = ctx_of(req)
        if req.method == "POST":
            return J(registers.save(db, ctx, await body(req)), status_code=201)
        out = registers.status(db, ctx)
        if out["can_manage"]:
            from .hostcheck import LOOPBACK
            port = req.url.port or (443 if req.url.scheme == "https" else 80)
            hosts = set(await run_in_threadpool(_lan_addresses)) | set(s.allowed_hosts)
            if req.url.hostname and req.url.hostname not in LOOPBACK:
                hosts.add(req.url.hostname)
            authorities = [f"[{h.strip('[]')}]" if ":" in h else h for h in sorted(hosts)]
            mobile = getattr(app.state, "mobile_https", None)
            base = f"https://{{}}:{mobile.port}" if mobile is not None and mobile.active else f"http://{{}}:{port}"
            out.update(lan_urls=[base.format(h) for h in authorities],
                       allowed_hosts=list(s.allowed_hosts))
        return J(out)

    @handler
    async def register_update(req):
        ctx = ctx_of(req)
        rid = _int(req.path_params["id"], "الخزينة")
        return J(registers.save(db, ctx, await body(req), rid))

    @handler
    async def register_bind(req):
        ctx = ctx_of(req)
        data = await body(req)
        row, token = registers.bind(db, ctx, _int(data.get("register_id"), "الخزينة"))
        resp = J({"current": row})
        cookie_set(req, resp, token, base=registers.COOKIE, secure=cookie_secure(req, s),
                   max_age=registers.COOKIE_AGE)
        if req.url.scheme == "https":
            # the drawer belongs to the device, not to the connection: bound over https, it is still this drawer when
            # https is switched off, and a Secure cookie is not sent there. This token opens nothing by itself, a
            # person signs in on top of it, so it also stays under the plain name (Codex on 886)
            resp.set_cookie(registers.COOKIE, token, httponly=True, samesite="strict", secure=False,
                            max_age=registers.COOKIE_AGE, path="/")
        return resp

    @handler
    async def system_storage(req):
        from ..core import retention
        ctx = ctx_of(req)
        ctx.require("settings.manage")
        # ?fresh=1 recomputes instead of reusing M-062's 30-second cache. A device visit compares the row
        # counts before and after an install (docs/visit/visit_runner.js, B5/B13): served from the cache the
        # second read returns the first one's numbers, so the visit says "nothing changed" and the audit
        # delta is +0 while the flows did add sales and audit rows.
        max_age = 0 if req.query_params.get("fresh") in ("1", "true", "yes") else retention.SIZES_MAX_AGE
        return J(await run_in_threadpool(retention.sizes, db, Path(db.path), s.upload_dir, s.backup_path,
                                         max_age=max_age))

    @handler
    async def system_network(req):
        """Mobiles on the pharmacy Wi-Fi: on/off (owner). Takes effect after the program restarts itself.

        The shop network is served over https, from the certificate authority this PC made for itself (tls);
        `https: false` is the kill switch that goes back to the plain address exactly as it was before 21/12."""
        ctx = ctx_of(req)
        ctx.require("settings.manage")
        f = s.data_dir / "network.json"
        try:
            cur = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            cur = {"lan": False}
        # a fresh install starts with https on; a config written before 21/12 (no key) starts with it off, so a
        # pharmacy already selling from its phones keeps working until the owner turns it on here
        default_https = not f.exists()
        cur = {"lan": bool(cur.get("lan")), "https": bool(cur["https"]) if "https" in cur else default_https}
        if req.method == "PUT":
            b = await body(req)
            want = {"lan": bool(b["lan"]) if "lan" in b else cur["lan"],
                    "https": bool(b["https"]) if "https" in b else cur["https"]}
            f.write_text(json.dumps(want), encoding="utf-8")
            with db.transaction():
                ended = accounts.end_network_sessions(db) if want["https"] != cur["https"] else 0
                audit.record(db, ctx, "system.network", "system", None, before=cur,
                             after={**want, **({"sessions_ended": ended} if ended else {})})
            cur = want
            if os.environ.get("PHARM_LAUNCHER") == "1":
                threading.Timer(1.5, lambda: os._exit(75)).start()
                cur["restarting"] = True
        listening_lan = req.url.hostname not in ("127.0.0.1", "localhost") or os.environ.get("PHARM_HOST") == "0.0.0.0"
        port = req.url.port or 80
        mobile = getattr(app.state, "mobile_https", None)
        on = bool(mobile is not None and mobile.active)
        scheme_port = f"https://{{}}:{mobile.port}" if on else f"http://{{}}:{port}"
        return J({**cur, "addresses": [scheme_port.format(ip) + "/" for ip in _lan_addresses()],
                  "active_now": listening_lan, "launcher": os.environ.get("PHARM_LAUNCHER") == "1",
                  "https_ready": on, "https_port": mobile.port if on else None,
                  # the plain address's port: a phone that switches https off goes there, its own page is gone
                  "plain_port": getattr(mobile, "plain_port", None) or (None if on else port),
                  "https_error": getattr(mobile, "error", None) if cur["https"] else None,
                  "https_skipped": list(getattr(mobile, "skipped", ()) or ()),
                  # the square codes: one for each address the PC has now, while the shop network is open
                  "codes": _phone_codes(mobile) if cur["lan"] and mobile is not None and not cur.get("restarting") else [],
                  "phones": phone.phones(), "can_ask_windows": phone_link.can_ask_windows() and own_pc(req),
                  "root_ca_url": ("/api/system/tls/root-ca"
                                  if mobile is not None and mobile.material is not None else None)})

    def _phone_codes(mobile) -> list[dict]:
        from ..core import qr
        port = getattr(mobile, "plain_port", None) or 8000
        out = []
        for ip in _lan_addresses()[:3]:
            url = f"http://{ip}:{port}/phone?k={phone.ticket()}"
            out.append({"ip": ip, "url": url, "rows": qr.rows(url)})
        return out

    @handler
    async def network_ask_windows(req):
        """Windows' own question, on this PC's screen: may the phones of this network reach the program?"""
        ctx = ctx_of(req)
        ctx.require("settings.manage")
        if not own_pc(req):
            raise Forbidden(msg("net.windows_this_pc_only"), code="local_only")
        mobile = getattr(app.state, "mobile_https", None)
        if mobile is None:
            raise Conflict(msg("net.turn_on_first"), code="network_off")
        ports = (getattr(mobile, "plain_port", None) or 8000, mobile.port)
        said_yes = await run_in_threadpool(phone_link.ask_windows, ports)
        if said_yes:
            with db.transaction():
                audit.record(db, ctx, "system.network_windows", "system", None, after={"ports": list(ports)})
        return J({"ok": said_yes})

    async def phone_page(req):
        """What the square code opens on the phone: no sign-in, no cookie, nothing of the pharmacy on it."""
        import html as html_mod
        mobile = getattr(app.state, "mobile_https", None)
        host = url_host(req.url.hostname or "")
        secure = mobile is not None and mobile.active
        ways = [f"http://{host}:{getattr(mobile, 'plain_port', None) or req.url.port or 80}/"]
        if secure:              # the PC's name first: it stays when the router gives the PC another number
            ways = [f"https://{h}:{mobile.port}/" for h in dict.fromkeys((*([own_name] if own_name else []), host))]
        ticket = req.query_params.get("k")
        ca = f"/phone/ca.crt?k={ticket}" if secure and phone.valid(ticket) else ""
        page = (WEB_DIR / "phone.html").read_text(encoding="utf-8")
        for name, value in (("ways", " ".join(ways)), ("secure", "1" if secure else ""), ("ca", ca),
                            ("kind", phone_link.kind_of(req.headers.get("user-agent", "")))):
            page = page.replace("{{" + name + "}}", html_mod.escape(value, quote=True))
        return HTMLResponse(page, headers={
            "Cache-Control": "no-store",
            "Content-Security-Policy": "default-src 'none'; style-src 'self'; script-src 'self'; img-src 'self' data:;"
                                       " connect-src https:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"})

    async def phone_file(req):
        name = req.path_params["name"]
        if name in ("phone.css", "phone.js"):
            return FileResponse(WEB_DIR / name, headers={"Cache-Control": "no-cache"})
        mobile = getattr(app.state, "mobile_https", None)
        cert = mobile.material.root_cert if mobile is not None and mobile.material is not None else None
        if name != "ca.crt" or cert is None or not phone.valid(req.query_params.get("k")):
            return Response("", status_code=404)
        # an iPhone opens it as a profile to install; the others keep the file, and their settings install it
        shown = "inline" if phone_link.kind_of(req.headers.get("user-agent", "")) == "iphone" else "attachment"
        return FileResponse(Path(cert), media_type="application/x-x509-ca-cert",
                            headers={"Cache-Control": "no-store", "Content-Disposition": f"{shown}; filename=pharmacy-root-ca.crt"})

    @handler
    async def tls_root_ca(req):
        """The pharmacy's own certificate authority, as the file the owner sends to his phone once (tls)."""
        ctx = ctx_of(req)
        ctx.require("settings.manage")
        mobile = getattr(app.state, "mobile_https", None)
        path = mobile.material.root_cert if mobile is not None and mobile.material is not None else None
        if path is None or not Path(path).is_file():
            raise NotFound(msg("net.tls_ca_missing"))
        return FileResponse(Path(path), media_type="application/x-x509-ca-cert",
                            filename="pharmacy-root-ca.crt",
                            headers={"Cache-Control": "no-store"})

    @handler
    async def attendance_me(req):
        from ..finance import payroll as pay
        ctx = ctx_of(req)
        if req.method == "POST":
            b = await body(req)
            src = "pc" if client_ip(req) in ("127.0.0.1", "::1", "testclient") else "phone"
            return J(pay.check(db, ctx, str(b.get("action", "")), src))
        return J(pay.status(db, ctx))

    @handler
    async def staff_sheet(req):
        from ..finance import payroll as pay
        ctx = ctx_of(req)
        month = req.query_params.get("month") or ""
        if req.method == "POST":
            b = await body(req)
            a, uid, month = str(b.get("action", "")), str(b.get("user_id", "")), b.get("month", month)
            if a in ("pay_settings", "fix"):          # not about a month: never save and then answer 422
                month = pay.sheet_month(month)
            if a == "pay_settings":
                pay.set_pay(db, ctx, uid, _int(b.get("monthly_salary"), "salary"), _int(b.get("work_days") or 26, "work_days"))
            elif a == "advance":
                pay.add_advance(db, ctx, uid, _int(b.get("amount"), "amount"), month, b.get("note"), str(b.get("paid_from", "outside")))
            elif a == "fix":
                pay.fix_attendance(db, ctx, uid, str(b.get("day", "")), str(b.get("check_in", "")), b.get("check_out") or None,
                                   str(b.get("note", "")))
            elif a == "approve":
                return J(pay.approve(db, ctx, uid, month, _int(b.get("bonus"), "bonus") or 0, _int(b.get("deduction"), "deduction") or 0,
                                     b.get("note")))
            elif a == "pay":
                net = b.get("expected_net")
                return J(pay.pay(db, ctx, uid, month, str(b.get("paid_from", "outside")),
                                 expected_net=_int(net, "net") if net not in (None, "") else None))
            else:
                raise ValidationFailed("عملية غير معروفة")
        return J(pay.month_sheet(db, ctx, month))

    @handler
    async def approvers_list(req):
        ctx = ctx_of(req)
        own_pin = ctx.can(approvals.CASH_REFUND) and approvals.cash_refund_challenge_pending(ctx, req.state.session_token)
        # SA-03: the owner or a manager alone may pass the courier-cash guard of his own shift with his own PIN
        courier = approvals.courier_override_challenge_pending(ctx, req.state.session_token)
        own_pin = own_pin or (ctx.can(approvals.COURIER_OVERRIDE) and courier)
        # what the box is asking for; the two courier-cash boxes send nothing, their refusal says it
        asked = req.query_params.get("permission") or (approvals.COURIER_OVERRIDE if courier else None)
        return J(people.approval_box(db, ctx, include_self=own_pin, permission=asked,
                                     discount_bp=_int(req.query_params.get("discount_bp"), "discount_bp")))

    @handler
    async def approval_check(req):
        """The approver typed his PIN: confirm it before the screen retries the action."""
        ctx = await run_in_threadpool(ctx_of, req)
        approver = req.headers.get("x-approver", "").strip()[:64]
        if not approver:
            raise ValidationFailed("اختر من سيوافق")
        b = await body(req)
        perm, path = str(b.get("permission", "")), str(b.get("path", "")).split("?")[0]
        if perm in PASSWORD_SESSION_PERMISSIONS:
            raise password_only(perm)                            # before the PIN is looked at: no PIN opens these
        method = str(b.get("method") or "GET").upper()
        # A written cash-refund exception requires fresh PIN verification even for an acting owner/manager.
        own_pin = (perm == approvals.CASH_REFUND and method == "POST"
                   and re.fullmatch(r"/api/sales/[^/]+/(?:return|exchange)", path) is not None)
        # SA-03: so does the courier-cash guard of the shift (close / open): the owner or a manager alone at night
        # passes it with his own PIN and the written reason the close still demands; a cashier's role approves nobody
        own_pin = own_pin or (perm == approvals.COURIER_OVERRIDE
                              and f"{method} {path}" in approvals.COURIER_OVERRIDE_ACTIONS)
        # the day's ceiling first: «انتظر دقيقة» would be wrong, a closed box does not open by waiting
        await run_in_threadpool(people.refuse_closed_box, db, ctx, approver)
        approver_limiter.check(("approver", approver.lower()))   # the budget belongs to the PIN being guessed
        approver_limiter.check(("actor", ctx.user_id))          # and to the session asking, against spam
        ctx = await run_in_threadpool(accounts.with_approval, db, ctx, approver,
                                      req.headers.get("x-approver-pin", "")[:6], allow_self=own_pin)
        ok = approvals.eligible(ctx, perm) and (perm == approvals.DISCOUNT or ctx.allowed(perm))
        out = {"ok": ok, "discount_limit_bp": ctx.discount_limit_bp}
        if ok and path.startswith("/api/") and len(path) <= 200 and path != "/api/approvals/check" \
                and method in ("GET", "POST", "PUT", "PATCH", "DELETE"):
            # #137: lend only this permission, only on the action (method + path) that asked for it, for 90 s
            out["token"], out["expires_in"] = await run_in_threadpool(
                approvals.issue, ctx, req.state.session_token, ctx.approver_id, f"{method} {path}", perm,
                challenge_token=str(b.get("challenge") or "")[:128],
                previous=str(b.get("previous") or "")[:128] or None)
        return J(out)

    @handler
    async def users_list(req):
        ctx = ctx_of(req)
        return J({"users": people.list_users(db, ctx), "roles": people.roles(db, ctx),
                  "guide": people.role_guide(db, ctx)})

    @handler
    async def users_create(req):
        ctx = ctx_of(req)
        b = await body(req)
        uid = people.add_user(db, ctx, username=str(b.get("username", "")), full_name=str(b.get("full_name", "")),
                              password=str(b.get("password", "")), role_code=str(b.get("role", "")),
                              pin=(str(b["pin"]) if b.get("pin") else None))
        return J(people.access_matrix(db, ctx, uid), status_code=201)

    @handler
    async def users_get(req):
        return J(people.access_matrix(db, ctx_of(req), req.path_params["id"]))

    @handler
    async def users_action(req):
        ctx = ctx_of(req)
        uid, action = req.path_params["id"], req.path_params["action"]
        b = await body(req)
        if action in ("pin", "password") and uid == ctx.user_id:
            # #131: an open session alone must not change its own sign-in (owner lock-out, PIN take-over)
            u = db.one("SELECT password_hash FROM users WHERE id=?", (ctx.user_id,))
            from ..core import security as _sec
            reauth_limiter.check(ctx.user_id)
            if not _sec.verify_password(str(b.get("current_password", "")), u["password_hash"]):
                raise ValidationFailed("اكتب كلمة المرور الحالية الصحيحة", code="current_password_required")
        if action == "permission":
            return J(people.set_exception(db, ctx, uid, str(b.get("permission", "")), str(b.get("mode", ""))))
        if action == "reset":
            return J(people.reset_to_role(db, ctx, uid))
        if action == "discount":
            return J(people.set_discount(db, ctx, uid, b.get("max_discount_bp")))
        if action == "role":
            return J(people.set_role(db, ctx, uid, str(b.get("role", ""))))
        if action == "active":
            return J(people.set_active(db, ctx, uid, bool(b.get("active"))))
        if action == "password":
            people.reset_password(db, ctx, uid, str(b.get("password", "")),
                                  keep_token=(req.state.session_token if uid == ctx.user_id else None))
            return J({"ok": True})
        if action == "pin":
            people.set_pin(db, ctx, uid, str(b.get("pin", "")))
            return J({"ok": True})
        raise ValidationFailed("عملية غير معروفة")

    @handler
    async def role_discount(req):
        ctx = ctx_of(req)
        people.set_role_discount(db, ctx, req.path_params["code"], (await body(req)).get("max_discount_bp"))
        return J({"roles": people.roles(db, ctx)})

    @handler
    async def notifications_list(req):
        ctx = await run_in_threadpool(ctx_of, req)
        out = await off_loop(notify.listing, db, ctx, unread_only=req.query_params.get("unread") == "1",
                             limit=_qlimit(req, 50, 200))
        if ctx.can("cash.see_expected") and req.query_params.get("unread") != "1":
            from ..core.clock import local_today
            from ..reports import first_screen
            from ..reports.owner_summary import day_totals    # UX-28: today's voids and cash refunds, every shift
            out["today"] = await off_loop(day_totals, db, ctx)
            out["money_red"] = await off_loop(first_screen.red_unread, db, ctx, local_today())
        return J(out)

    @handler
    async def notifications_read(req):
        ctx = ctx_of(req)
        ids = (await body(req)).get("ids")
        notify.mark_read(db, ctx, ids)
        return J({"unread": notify.unread_count(db, ctx)})

    @handler
    async def backup_status(req):
        ctx = ctx_of(req)
        if req.method == "PUT":
            b = await body(req)
            # SA-04 (security review 15/12): the flash folder receives every hourly backup (password and PIN hashes
            # inside). Changing WHERE it is goes from this PC's own screen only, like the local backup folder; the
            # screen always sends the folder, so the same folder sent back from another PC still saves the rest.
            if isinstance(b, dict) and "offsite_dir" in b:
                now = str(autob.settings().get("offsite_dir") or "").strip()
                if str(b.get("offsite_dir") or "").strip() != now:
                    ctx.require("settings.manage")
                    _own_screen_only(req)
                    if not own_pc(req):
                        raise Forbidden(msg("backup.flash_dir_local_only"), code="flash_dir_local_only")
            autob.update_settings(ctx, b)
        out = await run_in_threadpool(autob.status, ctx)      # reads the backups folders on the disk
        out["last_restore"] = restore_report()        # what the last restore reopened and counted
        out["restore_failure"] = restore_failure()    # why a restore was refused, in the owner's words
        return J(out)

    @handler
    async def backup_local_dir(req):
        """Owner 15/12/2026: the backups on D, nothing of the program on C. Same permission as the flash-drive
        folder. The copy (every backup, checked by sha256) can take minutes: off the event loop."""
        ctx = ctx_of(req)
        ctx.require("settings.manage")
        # it writes every backup (password and PIN hashes inside) to a folder typed here: only from this PC's own
        # screen, as the restore (security review 15/12)
        _own_screen_only(req)
        if not own_pc(req):          # the same this-PC rule as the flash folder (review of SA-04)
            raise Forbidden(msg("backup.local_dir_local_only"))
        b = await body(req)
        done = await run_in_threadpool(lambda: autob.change_local_dir(ctx, b.get("folder") if isinstance(b, dict) else None))
        out = await run_in_threadpool(autob.status, ctx)
        out["moved"] = done
        out["last_restore"] = restore_report()
        out["restore_failure"] = restore_failure()
        return J(out)

    @handler
    async def backup_run(req):
        ctx = ctx_of(req)
        ctx.require("settings.manage")
        st = await run_in_threadpool(lambda: autob.run("manual", force=True))
        if not st.get("last_ok"):
            raise Conflict(f"النسخة فشلت: {st.get('last_error')}", code="backup_failed")
        return J(autob.status(ctx))

    # --- restore from the backup screen (walk 06/12, defects 1 and 2) ---------------------------------------
    # The owner had no restore in the program: the only one sat on the first-run screen, which opens while a
    # pharmacy is running. These two steps are the whole flow: read the file and show what is inside it, then
    # take the owner's typed word and hand the file to the launcher, which runs the restore before the program
    # opens (no database connection is open then: the safety copy, the swap and the verification live in
    # app/core/backup.restore and manage.py restore, unchanged).
    def _restore_screen_guards(req) -> None:
        """A restore replaces this PC's data: only from this PC, only from the program's own screen, only for
        whoever may change the program's settings."""
        ctx_of(req).require("settings.manage")
        _own_screen_only(req)
        if client_ip(req) not in ("127.0.0.1", "::1", "localhost", "testclient"):
            raise Forbidden(msg("backup.restore_local_only"))

    @handler
    async def backup_inspect(req):
        """Read a backup file and answer what is inside it: its own date, its size, the pharmacy name, the item
        count and the last sale. The ZIP only; the live database is never opened, so a wrong file costs nothing.
        The file is kept under a name that carries its own sha256, so the restore that follows needs no second
        upload and cannot be pointed at other bytes."""
        from ..core import backup as backup_mod
        _restore_screen_guards(req)
        if "multipart/form-data" not in req.headers.get("content-type", ""):
            raise ValidationFailed(msg("backup.choose_file"))
        _length_guard(req, 4 * 1024 ** 3 + 1024 * 1024, required=True)
        n = int(req.headers["content-length"])
        short = backup_mod.space_shortfall([(Path(tempfile.gettempdir()), n), (s.data_dir, n)])
        if short:
            raise ValidationFailed(msg("backup.no_space").format(detail=short), code="no_space")
        form = await req.form(max_files=1, max_fields=3)
        up = form.get("file")
        if up is None or not hasattr(up, "read"):
            raise ValidationFailed(msg("backup.choose_file"))
        name = str(getattr(up, "filename", "") or "")
        s.data_dir.mkdir(parents=True, exist_ok=True)
        part = backup_mod.restore_upload_path(s.data_dir)     # this request's own part file, never a shared one
        size, limit = 0, 4 * 1024 ** 3
        try:
            with open(part, "wb") as out:
                while chunk := await up.read(1024 * 1024):
                    size += len(chunk)
                    if size > limit:
                        raise ValidationFailed(msg("backup.file_too_large"))
                    out.write(chunk)
            # the sha256 of the bytes just written becomes the file's own name, and the restore that follows asks
            # for the file its token names: an upload in another tab writes its own candidate instead of replacing
            # the bytes this screen showed (Codex P1-1: one fixed path made the token check a check-then-use).
            # Two inspects at once do not touch one path either: each request writes, hashes and moves its own part
            # file, so the bytes hashed are exactly the bytes moved, and neither request can empty the other's
            # file (Codex P1 on v2)
            token = await run_in_threadpool(backup_mod.archive_sha256, part)
            target = backup_mod.restore_candidate_path(s.data_dir, token)
            part.replace(target)
        finally:
            await up.close()
            part.unlink(missing_ok=True)      # a part file never outlives its request: success, refusal or a crash
        await run_in_threadpool(backup_mod.clear_restore_candidates, s.data_dir,
                                keep_newer_than=backup_mod.RESTORE_CANDIDATE_KEEP)
        info = await run_in_threadpool(backup_mod.inspect_file, target)
        info["file_name"] = name or target.name
        info["token"] = token
        # the screen reads Arabic, like every other line the owner sees (M-064)
        info["problems_ar"] = backup_mod.problems_ar(info["problems"][:3])
        info["warnings_ar"] = backup_mod.warnings_ar(info["warnings"][:5])
        if not info["ok"]:
            # a file the restore would refuse is not left where a later step could pick it up
            target.unlink(missing_ok=True)
            info["token"] = None
        return J(info)

    @handler
    async def backup_restore(req):
        """The typed confirmation, then the hand-off. Nothing here replaces anything: the file becomes
        pending_restore.zip, the program restarts, and the launcher runs manage.py restore (safety copy, staged
        verification, atomic swap). If any of that fails, the current database is left as it is."""
        from ..core import backup as backup_mod
        _restore_screen_guards(req)
        if os.environ.get("PHARM_LAUNCHER") != "1":
            raise ValidationFailed(msg("backup.restore_install_only"))
        b = await body(req)
        word = str(b.get("confirm") or "").strip().casefold()
        if word not in {w.casefold() for w in backup_mod.RESTORE_WORDS}:
            raise ValidationFailed(msg("backup.confirm_word"), code="confirm_word")
        token = str(b.get("token") or "").strip().lower()
        # the token is the file's own name: this moves the bytes the owner read and typed the word for, and a
        # candidate another tab wrote can never answer for this token (Codex P1-1)
        candidate = (backup_mod.restore_candidate_path(s.data_dir, token)
                     if backup_mod.is_restore_token(token) else None)
        if candidate is None or not candidate.is_file() \
                or await run_in_threadpool(backup_mod.archive_sha256, candidate) != token:
            raise Conflict(msg("backup.inspect_again"), code="restore_not_inspected")
        info = await run_in_threadpool(backup_mod.verify_archive, candidate)
        hard, warned = backup_mod.blocking(info), backup_mod.warnings_of(info)
        if hard:
            raise ValidationFailed(msg("backup.file_unsound").format(
                detail="؛ ".join(backup_mod.problems_ar(info["problems"][:3]))))
        if warned and not bool(b.get("accept_warnings")):
            raise Conflict(msg("backup.restore_warnings"), code="restore_warnings",
                           details={"warnings": backup_mod.warnings_ar(warned[:5])})
        pending = s.data_dir / "pending_restore.zip"
        # the file is staged under a name the launcher never runs; only a committed request moves it to
        # `pending_restore.zip`, so a power cut before the audit row exists leaves nothing runnable
        # (Codex audit 2026-12-10, U5)
        staging = s.data_dir / backup_mod.RESTORE_STAGING
        marker = s.data_dir / backup_mod.RESTORE_ACCEPTED
        staging.unlink(missing_ok=True)
        try:
            candidate.replace(staging)
        except OSError as e:
            staging.unlink(missing_ok=True)
            raise ValidationFailed(msg("backup.stage_failed").format(detail=str(e))) from e
        try:
            with db.transaction():
                audit.record(db, ctx_of(req), "system.restore", "system", None,
                             after={"backup_at": info.get("created_at"), "bytes": info.get("bytes"),
                                    "items": (info.get("counts") or {}).get("items"),
                                    "warnings": len(warned)})
        except BaseException:   # a power cut too: an unrecorded restore must never become runnable
            log.exception("the restore request could not be recorded in the audit log; nothing was staged")
            staging.unlink(missing_ok=True)
            raise
        try:
            staging.replace(pending)                 # from here the next start runs it
            marker.write_text(json.dumps({"sha256": token, "warnings": warned}, ensure_ascii=False),
                              encoding="utf-8")
        except OSError as e:
            # without the owner's go-ahead the file must not run: it goes back out rather than restore on a guess
            log.exception("the restore could not be put in place for the next start")
            pending.unlink(missing_ok=True)
            marker.unlink(missing_ok=True)
            raise ValidationFailed(msg("backup.confirm_not_saved")) from e
        threading.Timer(1.0, lambda: os._exit(75)).start()
        return J({"ok": True, "restarting": True, "warnings": backup_mod.warnings_ar(warned)})

    @handler
    async def backup_restore_result(req):
        """What the last restore did (written by manage.py restore after it reopened the new database), and why
        a restore was refused (written by the launcher). POST {dismiss: 'result'|'failure'} clears it once read."""
        ctx_of(req).require("settings.manage")
        if client_ip(req) not in ("127.0.0.1", "::1", "localhost", "testclient"):
            raise Forbidden(msg("backup.restore_local_only"))   # same device rule as the restore itself
        if req.method == "POST":
            which = str((await body(req)).get("dismiss") or "")
            name = _restore_file(which)
            if name is None:
                raise ValidationFailed(msg("backup.bad_action"), code="bad_action")
            (s.data_dir / name).unlink(missing_ok=True)
        return J({"result": restore_report(), "failure": restore_failure()})

    @handler
    async def sales_settings(req):
        from ..sales.refunds import ALLOCATION_POLICIES, METHODS, RULE_DEFAULTS, allocation_policy, rule_settings
        from ..sales.service import LINE_ORDERS, line_order, return_window_days
        ctx = ctx_of(req)
        if req.method == "PUT":
            ctx.require("settings.manage")
            b = await body(req)
            rules = RULE_DEFAULTS.keys() & b.keys()
            if (rules or "refund_allocation" in b) and not ctx.is_owner:
                raise Forbidden("إعدادات رد المدفوعات للمالك فقط")
            if "line_order" in b and b["line_order"] not in LINE_ORDERS:
                raise ValidationFailed("اختر ترتيب الأصناف")
            if "refund_allocation" in b and b["refund_allocation"] not in ALLOCATION_POLICIES:
                raise ValidationFailed("اختر طريقة توزيع المرتجع")
            if "refund_order" in rules:
                order = b["refund_order"]
                if (not isinstance(order, list) or len(order) != len(METHODS)
                        or not all(m in METHODS for m in order) or len(set(order)) != len(METHODS)):
                    raise ValidationFailed(msg("api.refund_order_invalid"))
            for key in rules - {"refund_order"}:
                if type(b[key]) is not bool:
                    raise ValidationFailed(msg("api.return_rule_invalid"))
            days = None
            if "return_window_days" in b or not (rules or {"line_order", "refund_allocation"}.intersection(b)):
                try:
                    days = whole_number(b.get("return_window_days"))
                except (TypeError, ValueError):
                    raise ValidationFailed("اكتب عدد الأيام")
                if not 0 <= days <= 365:
                    raise ValidationFailed("مدة المرتجع من 0 إلى 365 يومًا")
            with db.transaction():
                previous = rule_settings(db, ctx.org_id)
                changes = [
                    ("line_order", line_order(db, ctx.org_id), b.get("line_order"), "order"),
                    ("return_window_days", return_window_days(db, ctx.org_id), days, "days"),
                    ("refund_allocation", allocation_policy(db, ctx.org_id), b.get("refund_allocation"), "allocation"),
                    *((key, previous[key], b[key], "value") for key in RULE_DEFAULTS if key in rules),
                ]
                for key, before, value, field in changes:
                    if value is None:
                        continue
                    if isinstance(value, bool):
                        stored = "1" if value else "0"
                    elif isinstance(value, list):
                        stored = ",".join(value)
                    else:
                        stored = str(value)
                    db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?, ?, ?)"
                               " ON CONFLICT(org_id, key) DO UPDATE SET value=excluded.value",
                               (ctx.org_id, key, stored))
                    action = "settings.return_window" if key == "return_window_days" else f"settings.{key}"
                    audit.record(db, ctx, action, "organization", ctx.org_id,
                                 before={field: before}, after={field: value})
        return J({"return_window_days": return_window_days(db, ctx.org_id), "line_order": line_order(db, ctx.org_id),
                  "refund_allocation": allocation_policy(db, ctx.org_id), **rule_settings(db, ctx.org_id)})

    # ------------------------------------------------------------- catalog
    @handler
    async def items_list(req):
        ctx = await run_in_threadpool(ctx_of, req)
        return await off_loop(item_results, ctx, req.query_params, _qlimit(req, 20, 200))

    @handler
    async def unified_search(req):
        # review h6: one request for the top bar's search box, each group gated by the person's own rights
        from ..core import unified_search as us
        ctx = await run_in_threadpool(ctx_of, req)
        return J(await off_loop(us.search, db, ctx, req.query_params.get("q", "")))

    def item_results(ctx, query, limit):
        # the sale screen (update 1, owner): items with stock first, and those with none left out unless asked
        stock_first = query.get("stock") in ("first", "only")
        only_stock = query.get("stock") == "only"
        # the stock filter looks at up to 500 name matches, not the first 10x (Codex on #400)
        # scan=1: the text came off a barcode (the scanner or the camera), so only what that code IS answers - a
        # name that merely holds those digits is never a match (see catalog.search._scan)
        res = item_search(db, ctx, query.get("q", ""), 500 if stock_first else limit,
                          category=query.get("category") or None, scan=query.get("scan") == "1")
        cats = {c["id"]: c for c in db.all("SELECT id, name, mark, no_return FROM categories WHERE org_id=?", (ctx.org_id,))}
        for r in res["items"]:
            c = cats.get(r.get("category_id"))
            r["category"], r["mark"], r["no_return"] = (c["name"], c["mark"], c["no_return"]) if c else (None, None, 0)
            r["pack_question"] = (pack_question(r.get("dosage_form"), r.get("name_en"), r.get("name_ar"))
                                  if r.get("pack_size") == 1 else None)
        rows = res["items"]
        # 0055 (owner 04/12/2026): on an invoice of the Hikma hospital's store, its stock is what counts
        store = "pharmacy"
        if query.get("sale"):
            srow = db.one("SELECT * FROM sales WHERE id=? AND org_id=?", (query["sale"], ctx.org_id))
            if srow and "stock_owner" in srow.keys() and srow["stock_owner"] == "hospital":
                store = "hospital"
        if rows and ctx.can("inventory.read") and ctx.branch_id:
            ids = [r["id"] for r in rows]
            from ..sales.service import local_today as _today_local     # M-009: the sale's own filter
            day = _today_local().isoformat()
            # stock_qty is what can be sold (an expired lot is refused at the till); on_hand_qty is what the
            # pharmacy actually holds, expired lots included, so a balance never reads 0 while the expiry report
            # shows units of the same item. expired_qty is the part of on_hand that is past its date.
            qty = {r["item_id"]: dict(r) for r in db.all(
                f"SELECT sb.item_id,"
                f" sum(CASE WHEN b.expiry_date IS NULL OR {LAST_DAY}>=? THEN sb.qty ELSE 0 END) q,"
                f" sum(CASE WHEN b.expiry_date IS NOT NULL AND {LAST_DAY}<? THEN sb.qty ELSE 0 END) x"
                f" FROM stock_balances sb LEFT JOIN batches b ON b.id=nullif(sb.batch_key,'')"
                f" WHERE sb.org_id=? AND sb.branch_id=?"
                f" AND coalesce(b.owner,'pharmacy')=?"
                f" AND sb.item_id IN ({','.join('?' * len(ids))}) GROUP BY sb.item_id",
                (day, day, ctx.org_id, ctx.branch_id, store, *ids))}
            # U2-35: the nearest expiry still to come of what is on the shelf
            soon = {r["item_id"]: r["e"] for r in db.all(
                f"SELECT sb.item_id, min(b.expiry_date) e FROM stock_balances sb JOIN batches b ON b.id=sb.batch_key"
                f" WHERE sb.org_id=? AND sb.branch_id=? AND sb.qty>0 AND {LAST_DAY}>=?"
                f" AND coalesce(b.owner,'pharmacy')=? AND sb.item_id IN ({','.join('?' * len(ids))}) GROUP BY sb.item_id",
                (ctx.org_id, ctx.branch_id, _today_local().isoformat(), store, *ids))}
            for r in rows:
                got = qty.get(r["id"]) or {}
                r["stock_qty"] = got.get("q") or 0                 # base units that can be sold
                r["expired_qty"] = got.get("x") or 0               # of what is held, the part past its date
                r["on_hand_qty"] = r["stock_qty"] + r["expired_qty"]   # what the pharmacy holds, all lots
                r["nearest_expiry"] = soon.get(r["id"])
                r["recalled_qty"] = 0
            held = held_back(db, ctx, ctx.branch_id, ids, store)         # under a recall: held, and not there to sell
            for r in rows:
                if r["id"] in held:
                    r["recalled_qty"], r["nearest_expiry"] = held[r["id"]]["units"], held[r["id"]]["next_expiry"]
                    r["stock_qty"] -= r["recalled_qty"]
        hidden_no_stock, gone = 0, None
        if stock_first or query.get("meta") == "1":
            typed = Typed(query.get("q", ""), res["hint"])
            named = {r["id"]: 1 if query.get("scan") == "1" else typed.rank(r) for r in rows}      # a code off a barcode is that item, whatever its name
            for r in rows:
                r["guess"] = not named[r["id"]]            # Enter never takes it by itself
        if stock_first and rows and "stock_qty" in rows[0]:
            has = lambda r: bool(r.get("is_service")) or (r["stock_qty"] or 0) > 0      # noqa: E731
            # What he typed names an item that has nothing left to sell, better than any that has: «cetirizine» with only
            # LEVOcetirizine on the shelf. That other medicine stood alone and first, and Enter sold it (23/12/2026). The item he
            # named is sent beside the answers, and the screen marks none of them for Enter.
            if query.get("meta") == "1" and len(typed.code) >= 3:
                # alone too, where the finished ones are left out: its last price and «ناقص» without another press
                most, some = max((named[r["id"]] for r in rows if has(r)), default=0), any(map(has, rows))
                gone = max((r for r in rows if named[r["id"]] > most and (only_stock or r["expired_qty"] or some)),
                           key=lambda r: named[r["id"]], default=None)
                rows = [r for r in rows if r is not gone]
            rows = sorted(rows, key=lambda r: (not has(r), -named[r["id"]]))       # stable: the search order inside
            if only_stock:
                hidden_no_stock = sum(not has(r) for r in rows)
                rows = [r for r in rows if has(r)]
        # named too, and left out only because the list ends: the screen says how many, or a kind of the medicine that is there is denied
        more = sum(bool(named[r["id"]] and (r.get("is_service") or r.get("stock_qty"))) for r in rows[limit:]) if stock_first else 0
        rows = rows[:limit]
        told = [*rows, gone] if gone else rows
        if query.get("sale"):
            Sales(db).quote_items(ctx, query["sale"], told)
        # owner 15/12/2026: an item that ran out shows its last known price and when it was last bought / sold
        if stock_first or query.get("sale"):          # the sale screen only: other lists never show it (review)
            add_last_prices(db, ctx.org_id, told, store)
        hint = res["hint"]
        if not hint and rows and all(r.get("match") == "spelling" for r in rows):
            hint = {"kind": "spelling"}          # only spelling guesses left: Enter never adds one alone (Codex #400)
        if query.get("meta") == "1":
            return J({"items": rows, "hint": hint, "hidden_no_stock": hidden_no_stock, "gone": gone, "more": more})
        return J(rows)

    ITEM_TEXTS = ("name_en", "name_ar", "code", "active_ingredient", "strength", "dosage_form", "manufacturer", "location",
                  "base_unit_name", "pack_unit_name", "sale_note")

    @handler
    async def items_create(req):
        ctx = await run_in_threadpool(ctx_of, req)
        b = _shaped(await body(req), texts=("barcodes",))
        _shaped(_part(b, "item"), *ITEM_TEXTS)
        # 0059 (owner 06/12/2026 22:23, and the screen walk 22:39): the same rule on every screen a person uses to
        # create an item — the items screen, the new-item card and the card inside a purchase invoice. The only way
        # out is the person's own «الصنف بدون سعر» tick or a service; the E-Stock import and an item built from a
        # purchase line are service paths, not this door.
        source = "manual"

        def create():
            # UX-28: the group (section) of a new item is saved with it, so a refused group (unknown, or a
            # no-return one without the owner's right) refuses the whole item, never leaves it half made
            # 0059 v6: and it is refused before the item is built at all, so the answer is the section's (404/403),
            # never a price refusal that comes later in create_item (reviewer's pharmacist case).
            if b.get("category_id"):
                item_card.require_category_for_new(db, ctx, str(b["category_id"]))

            def make():
                return catalog.create_item(db, ctx, b.get("item") or {}, barcodes=b.get("barcodes") or [],
                                           force=bool(b.get("force")), source=source, price_required=True)
            if b.get("category_id"):
                with db.transaction():
                    iid = make()
                    item_card.set_category(db, ctx, [iid], str(b["category_id"]))
            else:
                iid = make()          # review P2: no outer transaction, so the search index is patched, not dropped
            created = catalog.get_item(db, ctx, iid)
            if created.get("public_price") == 0:
                created = {**created, "warning": catalog.ZERO_PRICE_WARNING}
            return J(created, status_code=201)

        return await run_in_threadpool(create)

    @handler
    async def item_get(req):
        ctx = ctx_of(req)
        item = catalog.get_item(db, ctx, req.path_params["id"])
        if ctx.can("inventory.read"):
            item["stock"] = inventory.stock_for_item(db, ctx, item["id"], sellable_only=True)
        return J(item)

    @handler
    async def item_update(req):
        ctx = await run_in_threadpool(ctx_of, req)
        changes = _shaped(await body(req), *ITEM_TEXTS)
        stock_price = None
        if isinstance(changes, dict):
            changes = dict(changes)
            stock_price = changes.pop("stock_price", None)
        # review 06/12/2026 on v5: a missing answer is not «all». The owner's «all» stays the default of the
        # question the screen asks; a screen that never asked may not reprice the shelf unseen. update_item asks
        # for the answer itself, after the permission and the validation (review on v7).
        def save():
            if "public_price" in changes and changes["public_price"] is None:
                ctx.require("items.write")          # the box emptied on the item's screen: a price is changed, never erased
                if catalog.get_item(db, ctx, req.path_params["id"]).get("public_price") is not None:
                    raise ValidationFailed(msg("catalog.price_not_erased"), code="price_not_erased")
            return catalog.update_item(db, ctx, req.path_params["id"], changes, stock_price, require_answer=True)
        saved = await run_in_threadpool(save)
        if isinstance(changes, dict) and "public_price" in changes and saved.get("public_price") == 0:
            n = len([c for c in ((saved.get("stock_reprice") or {}).get("changed") or []) if not c.get("pinned")])
            saved = {**saved, "warning": catalog.ZERO_PRICE_WARNING
                     + (f" — و{n} من الرصيد الحالي اتسعّر صفر كمان" if n else "")}
        elif saved.get("stock_price_left") and req.headers.get("x-ui-lang", "")[:2].lower() == "en":
            # review of #792: the notice rides a 200 body, so the refusal hook never translates it
            saved = {**saved, "warning": translate(saved.get("warning")) or saved.get("warning")}
        return J(saved)

    @handler
    async def suppliers_list(req):
        return J(catalog.list_suppliers(db, ctx_of(req)))

    @handler
    async def suppliers_create(req):
        ctx = ctx_of(req)
        b = await body(req)
        allowed = {"name", "supplier_type", "base_discount_local_bp", "base_discount_imported_bp",
                   "payment_terms", "phone"}
        _shaped(b, "name", "supplier_type", "payment_terms", "phone")
        for name in ("base_discount_local_bp", "base_discount_imported_bp"):
            if b.get(name) is not None:
                b[name] = _int(b[name], name)
        sid = catalog.create_supplier(db, ctx, **{"name": None, **{k: v for k, v in b.items() if k in allowed}})
        return J(catalog.get_supplier(db, ctx, sid), status_code=201)

    # ------------------------------------------------------------- purchases
    @handler
    async def purchases_list(req):
        qp = req.query_params
        args = dict(date_from=qp.get("from") or None, date_to=qp.get("to") or None,
                    supplier_id=qp.get("supplier") or None, order=qp.get("order") or None)
        if qp.get("totals") == "1":                # QA-29: totals of every match, not of the rows sent
            return J(await off_loop(purch.list_with_totals, ctx_of(req), qp.get("status") or None, **args))
        return J(purch.list(ctx_of(req), qp.get("status") or None, **args))

    @handler
    async def purchases_import(req):
        ctx = ctx_of(req)
        ctype = req.headers.get("content-type", "")
        if "multipart/form-data" not in ctype:
            raise ValidationFailed("ارفع الملف كـ multipart/form-data")
        _length_guard(req, s.max_upload_bytes + 64 * 1024, required=True)
        form = await req.form(max_files=1, max_fields=5)
        up = form.get("file")
        if up is None or not hasattr(up, "read"):
            raise ValidationFailed("اختر ملف الفاتورة")
        try:
            data = await up.read(s.max_upload_bytes + 1)
        finally:
            await up.close()
        await run_in_threadpool(uploads.check, data)
        inv_id = await run_in_threadpool(purch.import_file, ctx, data, up.filename or "upload",
                                         form.get("supplier_id") or None)
        return J(purch.get(ctx, inv_id), status_code=201)

    @handler
    async def purchases_manual(req):
        ctx = ctx_of(req)
        b = await body(req)
        head = {k: b[k] for k in ("invoice_no", "invoice_date") if b.get(k)}
        sid = b.get("supplier_id") or None
        # QA-29: a refused number never leaves a cancelled empty draft behind (checked before creating)
        dup = purch.duplicate_of(ctx, sid, head.get("invoice_no"))
        if dup:
            raise Conflict(msg("purchase.invoice_number_duplicate"), code="duplicate_invoice",
                           details={"invoice_id": dup})
        inv_id = purch.create_manual(ctx, supplier_id=sid)
        if head:
            try:
                purch.update_header(ctx, inv_id, head, purch.get(ctx, inv_id)["invoice"]["version"])
            except DomainError:      # e.g. duplicate invoice number: don't leave an empty draft behind
                purch.cancel(ctx, inv_id, "إلغاء تلقائي: بيانات الفاتورة مرفوضة عند الإنشاء", None)
                raise
        return J(purch.get(ctx, inv_id), status_code=201)

    @handler
    async def purchase_get(req):
        return J(purch.get(ctx_of(req), req.path_params["id"]))

    @handler
    async def purchase_scan(req):
        return J(purch.scan_item(ctx_of(req), req.path_params["id"], req.query_params.get("barcode", "")))

    @handler
    async def purchase_last_discount(req):
        return J({"last": purch.last_supplier_discount(ctx_of(req), req.path_params["id"],
                                                       req.query_params.get("item", ""))})

    @handler
    async def purchase_header(req):
        ctx = ctx_of(req)
        b = await body(req)
        return J(purch.update_header(ctx, req.path_params["id"], _part(b, "changes"),
                                     b.get("version")))

    @handler
    async def line_add(req):
        ctx = await run_in_threadpool(ctx_of, req)
        b = await body(req)
        return J(await run_in_threadpool(purch.add_line, ctx, req.path_params["id"], _part(b, "line"), b.get("version"),
                                         picked=b.get("picked") is True))

    @handler
    async def line_update(req):
        ctx = await run_in_threadpool(ctx_of, req)
        b = await body(req)
        return J(await run_in_threadpool(purch.update_line, ctx, req.path_params["id"], req.path_params["line_id"],
                                         _part(b, "changes"), b.get("version")))

    @handler
    async def line_delete(req):
        ctx = await run_in_threadpool(ctx_of, req)
        b = await body(req)
        return J(await run_in_threadpool(purch.delete_line, ctx, req.path_params["id"], req.path_params["line_id"],
                                         b.get("version")))

    @handler
    async def line_split(req):
        ctx = ctx_of(req)
        b = await body(req)
        try:
            qty = whole_number(b.get("qty"))
        except (TypeError, ValueError):
            raise ValidationFailed("الكمية لازم رقم صحيح")
        return J(purch.split_line(ctx, req.path_params["id"], req.path_params["line_id"], qty, b.get("expiry_date"),
                                  b.get("batch_no"), b.get("version")))

    @handler
    async def line_merge(req):
        ctx = ctx_of(req)
        b = await body(req)
        return J(purch.merge_lines(ctx, req.path_params["id"], req.path_params["line_id"], str(b.get("other_line", "")),
                                   b.get("version")))

    @handler
    async def line_new_item(req):
        ctx = ctx_of(req)
        b = await body(req)
        return J(purch.create_item_from_line(ctx, req.path_params["id"], req.path_params["line_id"],
                                             _shaped(_part(b, "item"), *ITEM_TEXTS), b.get("version"),
                                             force=bool(b.get("force"))))

    @handler
    async def purchase_ack(req):
        ctx = ctx_of(req)
        b = await body(req)
        return J(purch.acknowledge(ctx, req.path_params["id"], str(b.get("code", "")),
                                   str(b.get("reason", "")), b.get("line_id"), b.get("version")))

    @handler
    async def purchase_discount_reading(req):
        ctx = await run_in_threadpool(ctx_of, req)
        b = await body(req)
        return J(await run_in_threadpool(purch.read_discounts_as, ctx, req.path_params["id"], str(b.get("reading", "")), b.get("version")))

    @handler
    async def purchase_vat(req):
        ctx = ctx_of(req)
        if req.method == "POST":
            b = await body(req)
            return J(purch.vat_preview(ctx, req.path_params["id"])) if b.get("preview") else \
                J(purch.apply_vat(ctx, req.path_params["id"], b.get("version"), line_id=b.get("line_id")))
        return J(purch.vat_preview(ctx, req.path_params["id"]))

    @handler
    async def purchase_vat_undo(req):
        ctx = ctx_of(req)
        b = await body(req)
        return J(purch.undo_vat(ctx, req.path_params["id"], b.get("version")))

    @handler
    async def purchase_vat_setting(req):
        ctx = ctx_of(req)
        if req.method == "PUT":
            return J(entry_settings.save_vat_button(db, ctx, await body(req)))
        ctx.require("settings.manage")        # the switch is the settings screen's, not the cashier's
        return J(entry_settings.vat_button_setting(db, ctx.org_id))

    @handler
    async def purchase_price_default(req):
        ctx = ctx_of(req)
        if req.method == "PUT":
            value = purch.set_price_review_default(ctx, (await body(req)).get("default"))
        else:
            value = purch.price_review_default(ctx)
        return J({"default": value})

    @handler
    async def purchase_entry_settings(req):
        ctx = ctx_of(req)
        ctx.require("settings.manage")
        if req.method == "PUT":
            return J(entry_settings.save(db, ctx, await body(req)))
        return J(entry_settings.get(db, ctx.org_id))

    @handler
    async def stock_price_settings(req):
        # owner 07/12/2026: moving the new price onto the stock already on the shelf is money, so it ships off and
        # he opens it after trying it. Off = the program's behaviour before the feature, exactly.
        ctx = ctx_of(req)
        ctx.require("settings.manage")
        if req.method == "PUT":
            return J(catalog.save_stock_reprice(db, ctx, await body(req)))
        return J(catalog.stock_reprice_setting(db, ctx.org_id))

    @handler
    async def month_only_expiry_setting(req):
        # owner 23/12/2026: a box that shows a month and no day: sold to the end of it, or stopped from its first day
        from ..core import expiry_rules
        ctx = await run_in_threadpool(ctx_of, req)
        if req.method == "PUT":
            b = await body(req)
            if not isinstance(b, dict):
                raise ValidationFailed(msg("api.body_invalid"))
            return J(await run_in_threadpool(expiry_rules.set_month_only, db, ctx, b.get("stops_first")))
        ctx.require("settings.manage")
        return J(expiry_rules.month_only_setting(db, ctx.org_id))

    @handler
    async def discount_ceiling_setting(req):
        # N1 (review 15/12/2026) shipped off with no way in from any screen: the owner could not open it (review 22/12/2026)
        from ..procurement import purchase_plan as pp
        ctx = ctx_of(req)
        if req.method == "PUT":
            b = await body(req)
            return J(pp.set_discount_ceiling(db, ctx, enabled=b.get("enabled"), bp=b.get("bp")))
        ctx.require("settings.manage")
        return J(pp.ceiling_setting(db, ctx.org_id))

    @handler
    async def purchase_approve(req):
        ctx = ctx_of(req)
        if req.method == "GET":
            return J(purch.price_review(ctx, req.path_params["id"]))
        b = await body(req)
        return J(purch.approve(ctx, req.path_params["id"], b.get("version"), require_price_review=True,
                               price_decisions=b.get("price_decisions"), price_token=b.get("price_token"), with_prices=b.get("with_prices") is True))

    @handler
    async def purchase_cancel(req):
        ctx = ctx_of(req)
        b = await body(req)
        return J(purch.cancel(ctx, req.path_params["id"], str(b.get("reason", "")),
                              b.get("version")))

    @handler
    async def file_get(req):
        ctx = ctx_of(req)
        data, mime, _name = purch.get_file(ctx, req.path_params["id"])
        return _kept_file(data, mime)

    # ------------------------------------------------------------- data import
    async def _upload(req) -> tuple[bytes, str, dict]:
        if "multipart/form-data" not in req.headers.get("content-type", ""):
            raise ValidationFailed("ارفع الملف كـ multipart/form-data")
        _length_guard(req, s.max_upload_bytes + 64 * 1024, required=True)
        form = await req.form(max_files=1, max_fields=8)
        up = form.get("file")
        if up is None or not hasattr(up, "read"):
            raise ValidationFailed("اختر الملف")
        try:
            data = await up.read(s.max_upload_bytes + 1)
        finally:
            await up.close()
        if len(data) > s.max_upload_bytes:
            raise ValidationFailed(msg("api.file_too_big"))
        await run_in_threadpool(uploads.check, data)
        return data, up.filename or "upload", {k: v for k, v in form.items() if k != "file"}

    @handler
    async def import_analyze(req):
        ctx = ctx_of(req)
        data, name, fields = await _upload(req)
        try:
            mapping = json.loads(fields["mapping"]) if fields.get("mapping") else None
            options = {"qty_unit": fields.get("qty_unit") or "pack"}
            if fields.get("header_row"):
                options["header_row"] = int(fields["header_row"])
        except (TypeError, ValueError):
            raise ValidationFailed("قيم غير صحيحة")
        if mapping is not None and not (isinstance(mapping, dict) and all(
                k.isdigit() and isinstance(v, str) for k, v in mapping.items())):
            raise ValidationFailed("قيم غير صحيحة")
        kwargs = dict(kind=fields.get("kind") or "items", mapping=mapping,
                      source_system=fields.get("source_system") or "generic", options=options)
        if fields.get("background") == "1":     # QA-29: a job with progress; the screen asks for it
            # the permissions first, here: a refusal inside the job never reached the approval dialog (Codex P2)
            from ..dataimport import service as dimp_service
            ctx.require("items.import")
            dimp_service._require_kind(ctx, kwargs["kind"])
            return J({"job": _start_import_job(ctx, data, name, kwargs)}, status_code=202)
        # QA-29: in a worker thread; on the event loop a 20,000-row file stopped every request for 164 s
        run = await run_in_threadpool(lambda: dimp.analyze(ctx, data, name, **kwargs))
        return J(await run_in_threadpool(dimp.get, ctx, run), status_code=201)

    # QA-29: background analysis jobs, in memory (an analysis writes nothing until its end, so a restart only
    # loses the job, never half a run). One running job per person; a finished job is kept for an hour.
    import_jobs: dict[str, dict] = {}
    import_jobs_lock = threading.Lock()
    # two reused workers (Codex P2 on #501): a thread per job opened a SQLite connection per job, never closed
    from concurrent.futures import ThreadPoolExecutor
    import_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="import")

    def _start_import_job(ctx, data: bytes, name: str, kwargs: dict) -> str:
        now = time.monotonic()
        with import_jobs_lock:
            for k in [k for k, j in import_jobs.items() if j["status"] != "running" and now - j["at"] > 3600]:
                import_jobs.pop(k)
            running = next((k for k, j in import_jobs.items() if j["status"] == "running"
                            and j["org_id"] == ctx.org_id and j["user_id"] == ctx.user_id), None)
            if running:      # the screen follows that job instead (review P2)
                raise Conflict(msg("api.import_running"), code="import_running", details={"job": running})
            job_id = new_id()
            job = import_jobs[job_id] = {"org_id": ctx.org_id, "user_id": ctx.user_id, "status": "running",
                                         "done": 0, "total": None, "run_id": None, "error": None, "at": now}

        def progress(done, total):
            job["done"], job["total"] = done, total

        def run():
            try:
                rid = dimp.analyze(ctx, data, name, progress=progress, **kwargs)
                job.update(run_id=rid, status="done", done=job["total"] or 0)
            except DomainError as e:
                job.update(status="failed", error={"code": e.code, "message": e.message, "details": e.details})
            except Exception:
                log.exception("import analysis failed")
                job.update(status="failed", error={"code": "internal", "message": "حدث خطأ غير متوقع", "details": {}})
            finally:
                job["at"] = time.monotonic()
        # not tied to the request's event loop (nor waited for when that loop ends)
        import_pool.submit(run)
        return job_id

    @handler
    async def import_job(req):
        ctx = ctx_of(req)
        ctx.require("items.import")
        job = import_jobs.get(req.path_params["id"])
        if not job or job["org_id"] != ctx.org_id or job["user_id"] != ctx.user_id:
            raise NotFound("المهمة غير موجودة")
        return J({k: job[k] for k in ("status", "done", "total", "run_id", "error")})

    @handler
    async def import_get(req):
        return J(dimp.get(ctx_of(req), req.path_params["id"], req.query_params.get("action")))

    @handler
    async def import_decide(req):
        ctx = ctx_of(req)
        b = await body(req)
        dimp.decide(ctx, req.path_params["id"], str(b.get("row_id", "")), str(b.get("decision", "")))
        return J({"ok": True})

    @handler
    async def import_apply(req):
        ctx = ctx_of(req)
        return J(await run_in_threadpool(dimp.apply, ctx, req.path_params["id"]))      # QA-29: off the loop

    @handler
    async def import_discard(req):
        ctx = ctx_of(req)
        dimp.discard(ctx, req.path_params["id"])
        return J({"ok": True})

    @handler
    async def import_template(req):
        ctx_of(req)
        kind = req.path_params["kind"]
        return Response(template_xlsx(kind), media_type=(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
            headers={"Content-Disposition": f"attachment; filename=template-{kind}.xlsx"})

    @handler
    async def export_items(req):
        from ..dataimport import service as dimp_service
        ctx = ctx_of(req)
        # QA-29: off the event loop (the whole program waited ~170 s for it at 30k items)
        return Response(await off_loop(_sheet(dimp_service.export_catalog), db, ctx), media_type=(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
            headers={"Content-Disposition": "attachment; filename=items-export.xlsx"})

    # ------------------------------------------------------------- safety
    @handler
    async def safety_check(req):
        ctx = ctx_of(req)
        b = _shaped(await body(req), parts=("lines",))
        lines = [l for l in (b.get("lines") or []) if l.get("item_id")]
        if not lines:
            raise ValidationFailed("أرسل الأصناف المراد فحصها")
        findings = safety.check(ctx, lines, context_type="check")
        return J({"findings": [f.as_dict() for f in findings]})

    @handler
    async def safety_ingredients(req):
        ctx = ctx_of(req)
        b = _shaped(await body(req), "source_id", parts=("ingredients",))
        ings = [(str(i.get("name", "")), _shaped(i, "name", "strength").get("strength")) for i in (b.get("ingredients") or [])]
        safety.set_item_ingredients(ctx, req.path_params["id"], ings, b.get("source_id"))
        if b.get("verify"):
            safety.verify_item_ingredients(ctx, req.path_params["id"])
        return J({"ok": True})

    @handler
    async def safety_rules_list(req):
        ctx = ctx_of(req)
        ctx.require("safety.read")
        rows = db.all("SELECT r.*, s.name source_name, s.version source_version FROM safety_rules r"
                      " LEFT JOIN knowledge_sources s ON s.id=r.source_id"
                      " WHERE r.org_id IS NULL OR r.org_id=? ORDER BY r.created_at DESC", (ctx.org_id,))
        return J([dict(r) for r in rows])

    @handler
    async def counts_items(req):
        """One page of the items the count covers, with whether each was counted, plus the counter over the
        whole scope («جُرد X من Y»). Paged from the server: a full count of 30,000 items answers the first page
        in the time 379 takes, instead of one 9 MB answer that freezes the screen (review P2). The old answer
        had no list at all above 50 items, so the list vanished exactly where it was needed."""
        ctx = ctx_of(req)
        ctx.require("inventory.count")
        try:
            offset = int(req.query_params.get("offset") or 0)
            limit = int(req.query_params.get("limit") or counting.PAGE)
        except (TypeError, ValueError):
            raise ValidationFailed(msg("count.page_invalid"))
        return J(await off_loop(counting.progress, ctx, req.path_params["id"], offset=offset, limit=limit))

    @handler
    async def counts_next(req):
        """The first item of the scope not counted yet: the screen's «التالي الذي لم يُجرد بعد» button."""
        ctx = ctx_of(req)
        ctx.require("inventory.count")
        return J(await off_loop(counting.next_uncounted, ctx, req.path_params["id"]))

    @handler
    async def safety_rule_create(req):
        ctx = ctx_of(req)
        b = await body(req)
        rid = safety.create_rule(ctx, rule_type=str(b.get("rule_type")), severity=str(b.get("severity")),
                                 title=str(b.get("title", "")), explanation=str(b.get("explanation", "")),
                                 params=b.get("params") or {}, source_id=b.get("source_id"),
                                 source_ref=b.get("source_ref"), supersedes=b.get("supersedes"))
        return J({"id": rid}, status_code=201)

    @handler
    async def safety_rule_approve(req):
        ctx = ctx_of(req)
        b = await body(req)
        safety.approve_rule(ctx, req.path_params["id"], self_approval_reason=b.get("reason"))
        return J({"ok": True})

    @handler
    async def safety_rule_disable(req):
        ctx = ctx_of(req)
        b = await body(req)
        safety.disable_rule(ctx, req.path_params["id"], str(b.get("reason", "")))
        return J({"ok": True})

    @handler
    async def safety_source_add(req):
        ctx = ctx_of(req)
        b = await body(req)
        sid = safety.add_source(ctx, name=str(b.get("name", "")), version=str(b.get("version", "")),
                                license=str(b.get("license", "")), publisher=b.get("publisher"),
                                url=b.get("url"), published_at=b.get("published_at"),
                                notes=b.get("notes"))
        return J({"id": sid}, status_code=201)

    # ------------------------------------------------------------- recalls
    @handler
    async def recall_extract(req):
        ctx_of(req).require("items.read")
        b = await body(req)
        return J({"batches": extract_batches(str(b.get("text", ""))[:20000])})

    @handler
    async def recall_add(req):
        ctx = ctx_of(req)
        b = _shaped(await body(req), "title", "notice_no", "notice_date", "url", "raw_text", parts=("items",))
        for line in b.get("items") or []:
            _shaped(line, "product_name", "action", texts=("batch_numbers",))
        nid = recalls.add_notice(ctx, title=str(b.get("title", "")), items=b.get("items") or [],
                                 notice_no=b.get("notice_no"), notice_date=b.get("notice_date"),
                                 url=b.get("url"), raw_text=b.get("raw_text"))
        return J({"id": nid, "alerts": recalls.alerts(ctx)}, status_code=201)

    @handler
    async def recall_alerts(req):
        ctx = ctx_of(req)
        st = req.query_params.get("status", "pending")
        return J(recalls.alerts(ctx, None if st == "all" else st))

    @handler
    async def recall_decide(req):
        ctx = ctx_of(req)
        b = await body(req)
        recalls.decide(ctx, req.path_params["id"], str(b.get("status", "")), b.get("note"))
        return J({"ok": True})

    # ------------------------------------------------------------- counting
    @handler
    async def counts_list(req):
        ctx = ctx_of(req)
        ctx.require("inventory.count")
        rows = db.all("SELECT id, title, scope, status, blind, created_at FROM count_sessions"
                      " WHERE org_id=? ORDER BY created_at DESC LIMIT 50", (ctx.org_id,))
        return J([dict(r) for r in rows])

    @handler
    async def counts_daily_pick(req):
        return J({"items": await off_loop(counting.daily_pick, ctx_of(req), 10)})

    @handler
    async def counts_create(req):
        ctx = ctx_of(req)
        b = _shaped(await body(req), "title", texts=("item_ids", "locations"))
        if b.get("daily"):                  # U3-5: today's mini-count, picked by the program
            sid = counting.create_daily(ctx, 10)
            return J({"id": sid}, status_code=201)
        scope, ids = b.get("scope", "full"), b.get("item_ids")
        if scope == "category":            # count one section: its items, stored as an items-scope count
            cid = str(b.get("category_id") or "")
            ids = [r["id"] for r in db.all("SELECT id FROM items WHERE org_id=? AND status='active' AND category_id=?",
                                            (ctx.org_id, cid))]
            if not ids:
                raise ValidationFailed("هذا القسم ليس به أصناف")
            scope = "items"
        sid = counting.create(ctx, title=str(b.get("title", "")), scope=scope,
                              locations=b.get("locations"), item_ids=ids,
                              blind=bool(b.get("blind", True)))
        return J({"id": sid}, status_code=201)

    @handler
    async def counts_entry(req):
        ctx = await run_in_threadpool(ctx_of, req)
        b = await body(req)
        try:
            qty = whole_number(b.get("qty"))          # a counted 2.5 is refused, never posted as 2
        except (TypeError, ValueError):
            raise ValidationFailed("الكمية غير صحيحة")
        new_batch = None
        if str(b.get("batch_no") or "").strip() or str(b.get("expiry") or "").strip():
            # an item found on the shelf with no balance: its lot is made at the count (no guessing a date)
            iso, prec = parse_expiry(str(b.get("expiry") or ""), compact=True)
            if str(b.get("expiry") or "").strip() and not iso:
                raise ValidationFailed(msg("count.expiry_invalid"))
            new_batch = (str(b.get("batch_no") or "").strip() or None, iso, prec)
        reason = b.get("reason")
        return J(await run_in_threadpool(counting.record, ctx, req.path_params["id"],
                                         item_id=str(b.get("item_id", "")),
                                         qty=qty, batch_id=b.get("batch_id"), new_batch=new_batch,
                                         location=str(b.get("location") or ""), mode=b.get("mode", "set"),
                                         recount=bool(b.get("recount")), device=req.headers.get("user-agent", "")[:80],
                                         confirm_repeat=b.get("confirm_repeat") is True,
                                         reason=reason[:300] if isinstance(reason, str) else reason,
                                         confirm_big_difference=b.get("confirm_big_difference") is True,
                                         ask_before_replace=b.get("ask_before_replace") is True))

    @handler
    async def counts_line_batch(req):
        """Request (أ): the lot an item-level increase is booked on, picked on the count screen."""
        ctx = await run_in_threadpool(ctx_of, req)
        b = await body(req)
        reason = b.get("reason")
        return J(await run_in_threadpool(counting.assign_surplus_batch, ctx, req.path_params["id"],
                                         item_id=str(b.get("item_id") or ""),
                                         batch_id=str(b.get("batch_id") or ""),
                                         reason=reason[:300] if isinstance(reason, str) else reason))

    @handler
    async def counts_variances(req):
        report = await off_loop(counting.variances, ctx_of(req), req.path_params["id"])
        # The count screen echoes these IDs from the report it is displaying. Carry the
        # stock revision in the first reference so existing tabs submit their own preview.
        if report["uncounted_with_stock"]:
            first = report["uncounted_with_stock"][0]
            first["stock_item_id"] = first["item_id"]
            first["item_id"] = f'{first["stock_item_id"]}:{report["uncounted_confirmation"]}'
        return J(report)

    @handler
    async def counts_precheck(req):
        """The pre-approval check (owner 08/12/2026): what stops the approval and what would leave its money or
        its shelf unclear, one line at a time, before the money step. Reads only — approve() keeps every rule."""
        ctx = ctx_of(req)
        b = await body(req)
        reasons = b.get("reasons") if isinstance(b.get("reasons"), dict) else None
        ids = b.get("uncounted_item_ids")
        confirmation = b.get("uncounted_confirmation")
        if isinstance(ids, list) and ids and isinstance(ids[0], str):
            item_id, separator, revision = ids[0].partition(":")     # the same revision echo approve() takes
            if separator:
                ids = [item_id, *ids[1:]]
                if confirmation is None:
                    confirmation = revision
        return J(await off_loop(counting.precheck, ctx, req.path_params["id"], reasons=reasons,
                                shortage_reason=b.get("shortage_reason") or None,
                                zero_uncounted=b.get("zero_uncounted", False), reason=b.get("reason"),
                                zero_reason=b.get("zero_reason") or None, uncounted_item_ids=ids,
                                uncounted_confirmation=confirmation,
                                lines_confirmation=b.get("lines_confirmation") or None))

    @handler
    async def counts_approve(req):
        ctx = await run_in_threadpool(ctx_of, req)
        b = await body(req)
        reasons = b.get("reasons") if isinstance(b.get("reasons"), dict) else None
        zero = b.get("zero_uncounted", False)
        if not isinstance(zero, bool):       # the string "false" was truthy and zeroed every uncounted item (#324 X20)
            raise ValidationFailed("قيمة تصفير الأصناف غير المجرودة غير صحيحة")
        ids = b.get("uncounted_item_ids")
        confirmation = b.get("uncounted_confirmation")
        if zero and isinstance(ids, list) and ids and isinstance(ids[0], str):
            item_id, separator, revision = ids[0].partition(":")
            if separator:
                ids = [item_id, *ids[1:]]
                if confirmation is None:
                    confirmation = revision
        lines_confirmation = b.get("lines_confirmation")
        if not isinstance(lines_confirmation, str) or not lines_confirmation.strip():
            # Codex audit 10/12/2026 S3: the approval posts the figures in the report the approver read. A recount
            # or a correction recorded after he opened it used to be posted unseen; the route now names the report.
            raise ValidationFailed("افتح «تقرير الجرد والفروق» قبل الاعتماد: الاعتماد يتم على الأرقام التي شاهدتها",
                                   code="count_preview_required")
        return J(await run_in_threadpool(counting.approve, ctx, req.path_params["id"], zero_uncounted=zero,
                                         reason=b.get("reason"), reasons=reasons,
                                         shortage_reason=b.get("shortage_reason") or None, zero_reason=b.get("zero_reason") or None,
                                         uncounted_item_ids=ids, uncounted_confirmation=confirmation,
                                         lines_confirmation=lines_confirmation.strip()))

    @handler
    async def counts_cancel(req):
        ctx = ctx_of(req)
        counting.cancel(ctx, req.path_params["id"])
        return J({"ok": True})

    # ------------------------------------------------------------- procurement
    def _hundredths(v) -> int:
        """Pounds or percent as typed ("12.5", 12.5, 30) -> whole hundredths (piasters / basis points).
        More than two decimals, non-numbers and booleans are refused, never rounded."""
        if isinstance(v, bool) or v is None:
            raise ValueError("not a number")
        d = Decimal(str(v).strip()) * 100
        if not d.is_finite() or d.adjusted() > 15:      # "1e10000000": int() would spend seconds building it
            raise ValueError("out of range")
        if d != d.to_integral_value():
            raise ValueError("more than two decimals")
        return int(d)

    def _sugg_params(req):
        qp = req.query_params
        try:
            out = {"cover_days": int(qp.get("cover_days", 30)), "lead_days": int(qp.get("lead_days", 2)),
                   "safety_days": int(qp.get("safety_days", 5)), "window_days": int(qp.get("window_days", 90))}
        except ValueError:
            raise ValidationFailed("قيم غير صحيحة")
        # the screen's own limits (min 1/0/0/7); the top ends keep a typo from overflowing a date (500)
        bounds = {"cover_days": (1, 730), "lead_days": (0, 365), "safety_days": (0, 365), "window_days": (7, 3650)}
        if any(not lo <= out[k] <= hi for k, (lo, hi) in bounds.items()):
            raise ValidationFailed("قيم غير صحيحة: التغطية 1–730 يوم، التوريد والأمان 0–365، فترة الاستهلاك 7–3650")
        return out

    @handler
    async def proc_suggest(req):
        ctx = ctx_of(req)
        return J(await off_loop(Procurement(db).suggest, ctx, **_sugg_params(req)))

    @handler
    async def proc_suggest_xlsx(req):
        from ..procurement import service as proc_service
        ctx, params = ctx_of(req), _sugg_params(req)

        def build():
            return proc_service.suggestions_xlsx(Procurement(db).suggest(ctx, **params), db, ctx)
        return Response(await off_loop(_sheet(build)), media_type=(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
            headers={"Content-Disposition": "attachment; filename=order-suggestions.xlsx"})

    @handler
    async def proc_plan(req):
        from ..procurement import purchase_plan as pp
        qp = req.query_params
        try:
            dear = _hundredths(qp.get("expensive_from") or "300")
        except (TypeError, ValueError, ArithmeticError):
            raise ValidationFailed("قيم غير صحيحة")
        if not 0 <= dear <= 10_000_000:
            raise ValidationFailed("حد الصنف الغالي غير صحيح")
        return J(await off_loop(pp.plan, db, ctx_of(req), scope=qp.get("scope") or "default",
                                supplies=qp.get("supplies") in ("1", "true"), expensive_from=dear))

    @handler
    async def proc_plan_xlsx(req):
        from ..procurement import purchase_plan as pp
        b = await body(req)
        return Response(await off_loop(_sheet(pp.order_xlsx), db, ctx_of(req), b.get("groups")), media_type=(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
            headers={"Content-Disposition": "attachment; filename=order-by-supplier.xlsx"})

    @handler
    async def proc_order_cost(req):
        """What the picked order costs per supplier and what the cheaper supplier would have saved (read-only)."""
        from ..procurement import purchase_plan as pp
        b = await body(req)
        return J(await off_loop(pp.order_cost, db, ctx_of(req), b.get("groups")))

    @handler
    async def proc_orders(req):
        from ..procurement import purchase_plan as pp
        ctx = ctx_of(req)
        if req.method == "POST":
            b = await body(req)
            return J(pp.create_order(db, ctx, supplier_id=b.get("supplier_id"), lines=b.get("lines")))
        return J({"orders": pp.list_orders(db, ctx)})

    @handler
    async def proc_order_line(req):
        from ..procurement import purchase_plan as pp
        b = await body(req)
        return J(pp.set_line(db, ctx_of(req), req.path_params["id"], str(b.get("item_id") or ""),
                             status=str(b.get("status") or ""), got=b.get("got")))

    @handler
    async def proc_order_receipt(req):
        """الوارد: record one delivery on an order line (how many boxes came). No stock moves here."""
        from ..procurement import purchase_plan as pp
        b = await body(req)
        return J(pp.add_receipt(db, ctx_of(req), req.path_params["id"], str(b.get("item_id") or ""),
                                packs=b.get("packs"), key=b.get("key")))

    @handler
    async def proc_supplier_name(req):
        from ..procurement import purchase_plan as pp
        b = await body(req)
        pp.remember_name(db, ctx_of(req), b.get("supplier_id"), b.get("item_id"), b.get("name"))
        return J({"ok": True})

    @handler
    async def proc_message(req):
        from ..procurement import purchase_plan as pp
        b = await body(req)
        return J({"text": pp.message_draft(db, ctx_of(req), b.get("supplier_id"), b.get("lines"))})

    @handler
    async def proc_draft(req):
        """The order list the branch is working on (one list for every PC) and the decision taken on it."""
        from ..procurement import purchase_plan as pp
        ctx = ctx_of(req)
        if req.method == "PUT":
            b = await body(req)
            return J(pp.save_draft(db, ctx, b.get("lines"), b.get("based_on")))
        return J(pp.get_draft(db, ctx))

    @handler
    async def proc_draft_approve(req):
        from ..procurement import purchase_plan as pp
        return J(pp.approve_draft(db, ctx_of(req)))

    @handler
    async def proc_health(req):
        return J(await off_loop(Procurement(db).stock_health, ctx_of(req), limit=_qlimit(req, 200, 1_000_000)))

    @handler
    async def proc_supplier_costs(req):
        return J(await off_loop(Procurement(db).supplier_costs, ctx_of(req), req.path_params["id"]))

    # ------------------------------------------------ «الليستة والمقارنة» (supplier lists)
    @handler
    async def suplist_all(req):
        from ..procurement import supplier_lists as sl
        ctx = ctx_of(req)
        if req.method == "POST":
            data, name, sup, day, mapping, sheet = await _suplist_file(req)
            return J(await run_in_threadpool(sl.save, db, ctx, supplier_id=sup, data=data, file_name=name,
                                             list_date=day, mapping=mapping, sheet=sheet))
        return J(await off_loop(sl.overview, db, ctx))

    async def _suplist_file(req):
        data, name, f = await _upload(req)
        try:
            mapping = json.loads(f["mapping"]) if f.get("mapping") else None
        except (TypeError, ValueError):
            raise ValidationFailed(msg("suplist.columns_invalid"))
        return data, name, f.get("supplier_id"), f.get("list_date"), mapping, f.get("sheet") or None

    @handler
    async def suplist_read(req):
        from ..procurement import supplier_lists as sl
        ctx = ctx_of(req)
        data, name, sup, _day, mapping, sheet = await _suplist_file(req)
        return J(await off_loop(sl.read_file, db, ctx, supplier_id=sup, data=data, file_name=name, mapping=mapping,
                                sheet=sheet))

    @handler
    async def suplist_switch(req):
        from ..procurement import supplier_lists as sl
        b = await body(req)
        return J(sl.set_enabled(db, ctx_of(req), b.get("enabled")))

    @handler
    async def suplist_compare(req):
        from ..procurement import supplier_lists as sl
        qp = req.query_params
        try:
            n = {k: whole_number(qp.get(k) or d) for k, d in (("period", 7), ("max_age", sl.AGE_DEFAULT),
                                                              ("offset", 0), ("limit", sl.PAGE))}
        except (TypeError, ValueError):
            raise ValidationFailed(msg("suplist.compare_invalid"))
        return J(await off_loop(sl.compare, db, ctx_of(req), scope=qp.get("scope") or "needed", q=qp.get("q") or "",
                                **n))

    @handler
    async def suplist_lines(req):
        from ..procurement import supplier_lists as sl
        qp = req.query_params
        try:
            offset = whole_number(qp.get("offset") or 0)
        except (TypeError, ValueError):
            raise ValidationFailed(msg("suplist.state_invalid"))
        return J(await off_loop(sl.lines, db, ctx_of(req), req.path_params["id"], state=qp.get("state") or "suggested",
                                q=qp.get("q") or "", offset=offset))

    @handler
    async def suplist_match(req):
        from ..procurement import supplier_lists as sl
        return J(await run_in_threadpool(sl.match_next, db, ctx_of(req), req.path_params["id"]))

    @handler
    async def suplist_decide(req):
        from ..procurement import supplier_lists as sl
        b = await body(req)
        return J(await run_in_threadpool(sl.decide, db, ctx_of(req), req.path_params["id"], req.path_params["line_id"],
                                         item_id=b.get("item_id"), none=b.get("none") is True))

    @handler
    async def suplist_remove(req):
        from ..procurement import supplier_lists as sl
        return J(sl.remove(db, ctx_of(req), req.path_params["id"]))

    # ------------------------------------------------ «عرض التصريف» (clearance offer; nothing is stored)
    @handler
    async def clearance_offer(req):
        from ..procurement import clearance as cl
        qp = req.query_params
        if qp.get("item_id"):
            return J(await off_loop(cl.item_lines, db, ctx_of(req), qp["item_id"]))
        try:
            days, months = whole_number(qp.get("days") or 90), whole_number(qp.get("months") or 6)
        except (TypeError, ValueError):
            raise ValidationFailed(msg("clearance.choice_invalid"))
        return J(await off_loop(cl.offer, db, ctx_of(req), days=days, months=months))

    @handler
    async def clearance_price(req):
        from ..procurement import clearance as cl
        b = await body(req)
        return J(await off_loop(cl.price, db, ctx_of(req), b.get("lines")))

    @handler
    async def clearance_xlsx(req):
        from ..procurement import clearance as cl
        b = await body(req)
        return Response(await off_loop(_sheet(cl.workbook), db, ctx_of(req), b.get("lines")), media_type=(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
            headers={"Content-Disposition": "attachment; filename=clearance-offer.xlsx"})

    @handler
    async def proc_keep_box(req):
        """The whole-box rule: the owner's switch, or one item's own answer when item_id is given."""
        from ..procurement import purchase_plan as pp
        b = await body(req)
        if b.get("item_id"):
            return J(pp.set_keep_box_item(db, ctx_of(req), b["item_id"], b.get("keep")))
        return J(pp.set_keep_box(db, ctx_of(req), enabled=b.get("enabled")))

    @handler
    async def proc_sold_out(req):
        """The owner's switch for the list of what ran out and stopped selling (the plan's answer carries it as "sold_out")."""
        from ..procurement import sold_out
        return J(sold_out.set_enabled(db, ctx_of(req), (await body(req)).get("enabled")))

    @handler
    async def proc_offer(req):
        ctx = ctx_of(req)
        b = await body(req)
        try:                       # typed in pounds and percent; exact, never through float (2.5 packs is refused)
            packs = whole_number(b.get("packs", 0))
            bp = _hundredths(b.get("discount_pct", -1))
            cash = _hundredths(b["cash_available"]) if b.get("cash_available") not in (None, "") else None
        except (TypeError, ValueError, ArithmeticError):
            raise ValidationFailed("قيم غير صحيحة")
        return J(Procurement(db).evaluate_offer(ctx, str(b.get("item_id", "")), packs=packs, discount_bp=bp,
                                                expiry_date=b.get("expiry_date") or None, cash_available=cash))

    @handler
    async def proc_consumption(req):
        ctx = ctx_of(req)
        data, name, fields = await _upload(req)
        return J(import_consumption(db, ctx, data, name,
                                    period_start=read_day_required(str(fields.get("period_start", "")),
                                                                    required_message="تاريخ بداية الفترة مطلوب"),
                                    period_end=read_day_required(str(fields.get("period_end", "")),
                                                                  required_message="تاريخ نهاية الفترة مطلوب"),
                                    qty_unit=fields.get("qty_unit") or "pack",
                                    dry_run=fields.get("apply") != "1"))

    @handler
    async def deadstock_program(req):
        """«الرواكد» from the program's own sales and purchases (item 15): items with stock and no sale for N days."""
        from ..reports import deadstock_program as dsp
        ctx = await run_in_threadpool(ctx_of, req)
        raw = req.query_params.get("days") or "90"
        if not raw.isdigit():
            raise ValidationFailed(msg("report.deadstock_days_invalid"), code="deadstock_days_invalid")
        return J(await run_in_threadpool(lambda: dsp.report(db, ctx, days=int(raw))))

    @handler
    async def proc_deadstock(req):
        """Dead/slow stock from 3 E-Stock exports (nothing is stored). ?format=xlsx downloads."""
        ctx = ctx_of(req)
        ctx.require("inventory.read")
        ctx.require("costs.read")
        if "multipart/form-data" not in req.headers.get("content-type", ""):
            raise ValidationFailed("ارفع الملفات كـ multipart/form-data")
        _length_guard(req, MAX_UPLOAD_FILES * s.max_upload_bytes + 64 * 1024, required=True)
        form = await req.form(max_files=MAX_UPLOAD_FILES, max_fields=4)
        files = {}
        for k in ("stock", "sales", "purchases"):
            up = form.get(k)
            if up is None or not hasattr(up, "read"):
                raise ValidationFailed("يلزم الملفات الثلاثة: الأرصدة، والمبيعات، والمشتريات")
            files[k] = await up.read(s.max_upload_bytes + 1)
            await up.close()
            if len(files[k]) > s.max_upload_bytes:
                raise ValidationFailed(msg("api.file_too_big"))
        rep = await run_in_threadpool(deadstock.compute, files["stock"], files["sales"], files["purchases"],
                                      store=str(form.get("store") or "الصيدلية"))
        if req.query_params.get("format") == "xlsx":
            return Response(await run_in_threadpool(_sheet(deadstock.to_xlsx), rep), media_type=(
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
                headers={"Content-Disposition": f"attachment; filename=deadstock-{rep['as_of']}.xlsx"})
        return J(rep)

    # ------------------------------------------------------------- sales
    def _int(v, name):
        try:
            return whole_number(0 if v is None or v == "" else v)
        except (TypeError, ValueError):
            raise ValidationFailed(f"قيمة غير صحيحة: {name}")

    # One person signed in on two devices has one list of open invoices, and each screen used to take the last of them: two
    # customers' items met in one invoice (23/12/2026). So the server remembers which device worked on an open invoice last.
    # The name is one the browser made for itself: it opens nothing, a wrong or missing one only means «not known».
    open_on: dict[str, tuple[str, float]] = {}

    def device_of(req) -> str:
        return req.headers.get("x-device", "")[:64]

    def works_on(req, sid: str) -> None:
        if device_of(req):
            if len(open_on) > 5000:
                open_on.clear()                      # nothing depends on an old one
            open_on[sid] = (device_of(req), time.monotonic())

    @handler
    async def sales_create(req):
        ctx = await run_in_threadpool(ctx_of, req)
        b = await body(req)
        sales = Sales(db)
        sid = await run_in_threadpool(sales.create, ctx, b.get("customer_id") or None)
        works_on(req, sid)
        return J(await run_in_threadpool(sales.get, ctx, sid), status_code=201)

    @handler
    async def sales_list(req):
        qp = req.query_params
        no = qp.get("no")
        if no is not None and not no.isdigit():
            raise ValidationFailed("رقم الفاتورة يجب أن يكون رقمًا")
        return J(Sales(db).list_sales(ctx_of(req), day=qp.get("day") or None, sale_no=int(no) if no else None,
                                      date_from=qp.get("from") or None, date_to=qp.get("to") or None,
                                      with_colleagues=True))

    @handler
    async def sales_get(req):
        sale = Sales(db).get(ctx_of(req), req.path_params["id"])
        if req.headers.get("x-works-on"):            # the sale screen takes it, not only a look at it: it is worked on there now
            works_on(req, sale["id"])
        return J(sale)

    @handler
    async def sales_add_line(req):
        ctx = await run_in_threadpool(ctx_of, req)
        b = await body(req)
        sale = await run_in_threadpool(Sales(db).add_line, ctx, req.path_params["id"], str(b.get("item_id", "")),
                                       packs=_int(b.get("packs"), "packs"), units=_int(b.get("units"), "units"),
                                       discount_bp=_int(b.get("discount_bp"), "discount"),
                                       client_ref=(str(b["client_ref"])[:64] if b.get("client_ref") else None),
                                       lot=b.get("lot") if isinstance(b.get("lot"), str) else None, box=b.get("box"))
        works_on(req, sale["id"])                    # after the answer: only an invoice this person may work on is remembered
        return J(sale)

    @handler
    async def sales_remove_line(req):
        ctx = await run_in_threadpool(ctx_of, req)
        return J(await run_in_threadpool(Sales(db).remove_line, ctx, req.path_params["id"], req.path_params["line_id"]))

    @handler
    async def sales_drafts(req):
        drafts = Sales(db).list_drafts(ctx_of(req))
        for d in drafts:
            name, at = open_on.get(d["id"], ("", 0.0))
            d["elsewhere"] = bool(name and device_of(req) and name != device_of(req) and time.monotonic() - at < 12 * 3600)
        return J({"drafts": drafts})

    @handler
    async def sales_details(req):
        ctx = await run_in_threadpool(ctx_of, req)
        return J(await run_in_threadpool(Sales(db).set_details, ctx, req.path_params["id"], await body(req)))

    @handler
    async def sales_discard(req):
        await run_in_threadpool(Sales(db).discard, await run_in_threadpool(ctx_of, req), req.path_params["id"])
        return J({"ok": True})

    @handler
    async def sales_update_line(req):
        ctx = await run_in_threadpool(ctx_of, req)
        b = await body(req)
        return J(await run_in_threadpool(Sales(db).update_line, ctx, req.path_params["id"], req.path_params["line_id"],
                                         qty_base=b.get("qty_base"), discount_bp=b.get("discount_bp"),
                                         discount_amount=b.get("discount_amount"),
                                         lot=b["lot"] if "lot" in b else False, rest=b.get("rest") is True,
                                         price=b["price"] if "price" in b else False, price_note=b.get("price_note")))

    @handler
    async def sales_line_lots(req):
        """The lots one line of an open invoice may be sold from (owner 23/12/2026)."""
        ctx = await run_in_threadpool(ctx_of, req)
        return J(await run_in_threadpool(Sales(db).lots, ctx, req.path_params["id"], req.path_params["line_id"]))

    @handler
    async def sales_invoice_discount(req):
        ctx = await run_in_threadpool(ctx_of, req)
        b = await body(req)
        return J(await run_in_threadpool(Sales(db).set_invoice_discount, ctx, req.path_params["id"],
                                         amount=b.get("amount"), bp=b.get("bp")))

    @handler
    async def sales_delivery(req):
        ctx = await run_in_threadpool(ctx_of, req)
        b = await body(req)
        # review of 15/12/2026 (P1-1): the cashier's yes after the screen showed him the sale's date and the
        # amount. A missing flag is False, so nothing changes for the same-shift hand-in and an old invoice is
        # refused until the screen asks; the flag opens no permission — the same sales.create and the same device
        # check run before it either way.
        # The yes carries the drawer the question named (confirm_shift). A yes without it is not accepted over HTTP,
        # and the service compares it with the receiving shift resolved inside the posting transaction: the client
        # says which drawer it saw, never which one gets the money.
        shift = b.get("confirm_shift")
        shift = shift if isinstance(shift, str) and shift else None
        return J(await run_in_threadpool(Sales(db).delivery_status, ctx, req.path_params["id"],
                                         str(b.get("status", "")), confirm_old=b.get("confirm_old") is True and shift is not None,
                                         confirm_shift=shift))

    @handler
    async def sales_delivery_to_credit(req):
        """A delivery saved as cash by mistake, corrected to credit on the customer's account (owner 14/12/2026)."""
        from ..sales import delivery_credit
        ctx = await run_in_threadpool(ctx_of, req)
        b = await body(req)
        return J(await run_in_threadpool(lambda: delivery_credit.to_credit(
            db, ctx, req.path_params["id"], b.get("reason"),
            confirm_over_limit=b.get("confirm_over_limit", False))))

    @handler
    async def deliveries_open(req):
        return J({"deliveries": Sales(db).open_deliveries(ctx_of(req))})

    @handler
    async def channels_list(req):
        return J({"channels": pay_channels.listing(db, ctx_of(req))})

    @handler
    async def channels_save(req):
        ctx = ctx_of(req)
        b = _shaped(await body(req), "name", "kind", "account_id")
        return J({"channels": pay_channels.save(db, ctx, b, req.path_params.get("id"))})

    @handler
    async def sales_check(req):
        ctx = await run_in_threadpool(ctx_of, req)
        findings = await run_in_threadpool(Sales(db).safety_check, ctx, req.path_params["id"])
        return J({"findings": [f.as_dict() for f in findings]})

    @handler
    async def sales_complete(req):
        ctx = await run_in_threadpool(ctx_of, req)
        b = await body(req)
        decisions = _decisions(b)
        # cash_given: what the customer handed over, only to print the change due (F27); never stored.
        # Checked before the sale is saved so a bad value can never fail an already-saved sale.
        given = _int(b.get("cash_given"), "المبلغ المدفوع من العميل")
        if not 0 <= given <= 100_000_000:
            raise ValidationFailed(msg("api.customer_paid_invalid"))
        # an amount typed below the cash part is a short tender, not a full payment: refused before posting so
        # the cashier corrects it or splits the payment (#324 M2-03); nothing typed (0) prints no change
        pays = b.get("payments") if isinstance(b.get("payments"), list) else None
        cash_part = (sum(p.get("amount") for p in pays if isinstance(p, dict) and p.get("method") == "cash"
                         and isinstance(p.get("amount"), int) and not isinstance(p.get("amount"), bool))
                     if pays is not None else _int(b.get("paid_cash"), "cash"))
        if 0 < given < cash_part:
            # the sentence names both numbers the cashier is looking at: the cash part of this order that is still
            # due, and the invoice total it is part of. The cash part is what the guard must compare against — a
            # split payment already on the order is money in the drawer — so the invoice total is named, never used
            # as the baseline (review 21/12: 20.00 of a 40.00 invoice read as if the invoice wanted 20.00)
            sale = await run_in_threadpool(Sales(db).get, ctx, req.path_params["id"])
            total = (sale.get("total") if sale else 0) or 0
            def pounds(p: int) -> str:          # integer piastres to «1,234.50» without a float on the way
                return f"{p // 100:,}.{p % 100:02d}"
            raise ValidationFailed(msg("sale.cash_given_short").format(given=pounds(given), cash=pounds(cash_part),
                                                                      total=pounds(total)),
                                   code="cash_given_short",
                                   details={"given": given, "cash": cash_part, "total": total})
        done = await run_in_threadpool(Sales(db).complete, ctx, req.path_params["id"],
                                    paid_cash=_int(b.get("paid_cash"), "cash"),
                                    paid_card=_int(b.get("paid_card"), "card"),
                                    on_credit=_int(b.get("on_credit"), "credit"),
                                    safety_decisions=decisions, version=b.get("version"),
                                    request_id=(str(b["request_id"])[:64] if b.get("request_id") else None),
                                    confirm_below_cost=bool(b.get("confirm_below_cost")), cost_reason=b.get("cost_reason"),
                                    payments=b.get("payments") if isinstance(b.get("payments"), list) else None,
                                    # «خليها رصيد للعميل»: the change he leaves, kept as his credit in the same posting
                                    change_to_credit=(given - cash_part) if b.get("keep_change") is True and given > cash_part else 0,
                                    manual_rounding=b.get("manual_rounding"),
                                    credit_only_reason=b.get("credit_only_reason"))
        receipt = b.get("receipt") is True
        kept = given - cash_part if b.get("keep_change") is True and given > cash_part else 0
        if b.get("defer_devices") is True:
            key = (ctx.org_id, ctx.user_id, ctx.register_id, done["id"])
            if not done.get("replayed"):
                checkout_results[key] = None
                task = BackgroundTask(finish_checkout_devices, key, ctx, done, receipt, given - kept)
                # A failure saving the HTTP replay record must still dispatch the committed sale's devices.
                req.state.checkout_task = task
                return J({**done, "devices_pending": True}, background=task)
            if key in checkout_results:
                return J({**done, "devices_pending": True})
        elif not done.get("replayed"):
            done["devices"] = device_words(req, await run_in_threadpool(
                printing.checkout_devices, db, ctx, done, receipt, given - kept))
        return J(done)

    # This cache is only for showing device feedback. Posting and replay use the durable sale and request IDs.
    checkout_results = OrderedDict()
    checkout_device_slots = CapacityLimiter(4)

    async def finish_checkout_devices(key, ctx, sale, receipt, given):
        try:
            job = functools.partial(printing.checkout_devices, db, ctx, sale, receipt, given, drawer_first=True)
            result = await to_thread.run_sync(job, limiter=checkout_device_slots)
        except Exception:
            log.exception("checkout device feedback failed for %s", sale["id"])
            result = {"receipt": "unknown", "drawer": "unknown", "message": None}
        checkout_results[key] = result
        checkout_results.move_to_end(key)
        if len(checkout_results) > 512:
            # Keep in-flight entries so a retry can always follow its original job.
            expired = next((k for k, v in checkout_results.items() if v is not None), None)
            if expired is not None:
                checkout_results.pop(expired)

    @handler
    async def sales_devices(req):
        ctx = await run_in_threadpool(ctx_of, req)
        ctx.require("sales.create")
        key = (ctx.org_id, ctx.user_id, ctx.register_id, req.path_params["id"])
        if key not in checkout_results:
            raise NotFound(msg("api.device_result_missing"))
        return J({"devices": device_words(req, checkout_results[key])})

    def _may_see_figures(ctx, new_sid: str = ""):
        """Whoever may open an invoice may see what a return of it would give back: nothing is written, and the save asks
        for each right by itself, with the figures in front of whoever types his PIN. A late return used to ask for one
        PIN to see them and a second one to save. The replacement of an exchange is opened by his own rights alone: an
        approval for one invoice shows nothing of another."""
        if new_sid:
            Sales(db).get(replace(ctx, approver_permissions=frozenset()), new_sid)
        seen = approvals.SEEN_BEFORE_THE_SAVE | ({"sales.return_others"} if ctx.can("sales.totals") else set())
        return replace(ctx, approver_permissions=ctx.approver_permissions | seen)

    @handler
    async def sales_return(req):
        ctx = await run_in_threadpool(ctx_of, req)
        b = await body(req)
        raw = b.get("lines")
        if not isinstance(raw, dict) or not raw:
            raise ValidationFailed(msg("sale.return_items"), code="empty_return")
        lines = {str(k): _int(v, "qty") for k, v in raw.items()}
        if b.get("preview"):
            # the one confirmation screen before saving (owner 04/12/2026, part 2 of simple returns)
            ctx = _may_see_figures(ctx)
            return J(await run_in_threadpool(Sales(db).return_quote, ctx, req.path_params["id"], lines,
                                             refund_method=str(b.get("refund_method", "")),
                                             channel_id=b.get("channel_id")))
        return J(await run_in_threadpool(Sales(db).return_items, ctx, req.path_params["id"], lines,
                                         refund_method=str(b.get("refund_method", "")),
                                         reason=b.get("reason", ""), channel_id=b.get("channel_id"),
                                         expected_refund=(_int(b["expected_refund"], "expected_refund")
                                                          if b.get("expected_refund") is not None else None),
                                         expected_change_back=(_int(b["expected_change_back"], "expected_change_back")
                                                               if b.get("expected_change_back") is not None else None),
                                         expected_payments=(b["expected_payments"]
                                                            if isinstance(b.get("expected_payments"), list) else None)))

    @handler
    async def sales_exchange(req):
        """Part 3 item 6a: a return and its replacement sale in one operation."""
        ctx = await run_in_threadpool(ctx_of, req)
        b = await body(req)
        raw = b.get("lines")
        if not isinstance(raw, dict) or not raw:
            raise ValidationFailed(msg("sale.return_items"), code="empty_return")
        lines = {str(k): _int(v, "qty") for k, v in raw.items()}
        if b.get("preview"):
            ctx = await run_in_threadpool(_may_see_figures, ctx, str(b.get("new_sale_id") or ""))
            return J(await run_in_threadpool(Sales(db).return_value, ctx, req.path_params["id"], lines,
                                             new_sid=str(b["new_sale_id"]) if b.get("new_sale_id") else None,
                                             refund_method=str(b.get("refund_method", "")),
                                             channel_id=b.get("refund_channel_id"), quote=True))
        decisions = _decisions(b)
        done = await run_in_threadpool(Sales(db).exchange, ctx, req.path_params["id"], lines, str(b.get("new_sale_id", "")),
                                       refund_method=str(b.get("refund_method", "")), pay_method=str(b.get("pay_method", "cash")),
                                       reason=b.get("reason", ""), channel_id=b.get("channel_id") or None,
                                       refund_channel_id=b.get("refund_channel_id") or None,
                                       version=b.get("version"),
                                       request_id=(str(b["request_id"])[:64] if b.get("request_id") else None),
                                       safety_decisions=decisions, confirm_below_cost=bool(b.get("confirm_below_cost")), cost_reason=b.get("cost_reason"),
                                       expected_refund_due=b.get("expected_refund_due"),
                                       credit_only_reason=b.get("credit_only_reason"),
                                       expected_new_total=(_int(b["expected_new_total"], "expected_new_total")
                                                           if b.get("expected_new_total") is not None else None))
        if not done.get("replayed"):        # the receipt, and the drawer only when cash really moves
            sale = done["sale"]
            sale = {**sale, "paid_cash": abs(done["cash_delta"])}
            done["devices"] = await run_in_threadpool(printing.checkout_devices, db, ctx, sale, b.get("receipt") is True, 0)
        return J(done)

    @handler
    async def item_branch_stock(req):
        from ..catalog import card as _card
        return J(_card.branch_stock(db, ctx_of(req), req.path_params["id"]))

    @handler
    async def returns_find(req):
        return J({"sales": await off_loop(Sales(db).find_for_return, ctx_of(req), req.query_params.get("q", ""))})

    @handler
    async def sales_void(req):
        ctx = await run_in_threadpool(ctx_of, req)
        b = await body(req)
        return J(await run_in_threadpool(Sales(db).void, ctx, req.path_params["id"], str(b.get("reason", ""))))

    @handler
    async def sales_summary(req):
        return J(Sales(db).day_summary(ctx_of(req), req.query_params.get("day")))

    @handler
    async def customers_list(req):
        ctx = ctx_of(req)
        ctx.require("sales.read")
        from ..sales import customers as cu
        where, wp, rank, rp = cu.search_clause(req.query_params.get("q", ""))   # update 1: code, titles, spelling
        # every customer, none hidden for E-Stock's flags (owner 21/11); a deleted one is tagged
        rows = db.all("SELECT c.id, c.name, c.name_alt, c.phone, c.phone2, c.phone3, c.address1, c.credit_limit, c.credit_only,"
                      f" {cu.CODE_SQL} estock_code FROM customers c"
                      f" WHERE c.org_id=? AND ({where}) ORDER BY {rank}, c.name LIMIT 30",
                      (ctx.org_id, *wp, *rp))
        sales = Sales(db)
        return J([{**dict(r), "balance": sales.balance(ctx, r["id"])} for r in rows])

    @handler
    async def customers_create(req):
        ctx = ctx_of(req)
        b = await body(req)
        _plain(b, "phone", "phone2", "phone3", "notes")
        cid = Sales(db).create_customer(ctx, name=str(b.get("name", "")), phone=b.get("phone") or None,
                                        credit_limit=_int(b.get("credit_limit"), "limit"), notes=b.get("notes"),
                                        **{k: b.get(k) for k in ("name_alt", "address1", "address2", "phone2", "phone3")})
        return J({"id": cid}, status_code=201)

    @handler
    async def customers_pay(req):
        ctx = ctx_of(req)
        ctx.require("customers.manage")
        b = await body(req)
        raw = await req.body()
        key = req.headers.get("idempotency-key", "").strip()
        rhash = hashlib.sha256(req.method.encode() + req.url.path.encode() + _query_part(req) + raw +
                               registers.replay_scope(ctx)).hexdigest()

        def perform():
            resp = J({"balance": Sales(db).customer_payment(
                ctx, req.path_params["id"], _int(b.get("amount"), "amount"), b.get("note"),
                method=str(b.get("method", "cash")), channel_id=b.get("channel_id") or None, place=b.get("place"))})
            return resp.status_code, resp.body.decode("utf-8")

        # Database-only operation; no await or external effect inside this transaction.
        status, payload, replayed = idempotency.run(
            db, ctx, key=key, method=req.method, path=req.url.path,
            request_hash=rhash, ttl_days=IDEMPOTENCY_TTL_DAYS, action=perform,
            replay_only=getattr(req.state, "approval_replay_only", False))
        resp = Response(payload, status_code=status, media_type="application/json")
        if replayed:
            resp.headers["Idempotent-Replay"] = "true"
        return resp

    @handler
    async def cash_open(req):
        ctx = await run_in_threadpool(ctx_of, req)
        b = await body(req)
        opening = _int(b.get("opening_cash"), "opening_cash")
        # review a-money 1 (soft): a balance that differs from the float the drawer was left with is recorded and
        # warned about, never refused; the screen shows it and the owner is notified
        warn = await run_in_threadpool(CashDrawer(db).opening_warning, ctx, opening)
        note = b.get("note") if isinstance(b.get("note"), str) else None
        sid = await run_in_threadpool(CashDrawer(db).open, ctx, opening, note=note)
        extra = {"opening_warning": warn} if warn else {}
        if not ctx.can("sales.read"):       # the shift is open: never a 403 after it committed (#324 M2-26)
            s = await off_loop(db.one, "SELECT id, status, opening_cash, opened_at FROM cash_shifts WHERE id=? AND org_id=?",
                               (sid, ctx.org_id))
            return J({**dict(s), "blind": True, **extra}, status_code=201)
        return J({**await off_loop(CashDrawer(db).summary, ctx, sid), **extra}, status_code=201)

    @handler
    async def cash_current(req):
        return J(await off_loop(CashDrawer(db).summary, ctx_of(req)))

    @handler
    async def cash_move(req):
        ctx = await run_in_threadpool(ctx_of, req)
        # Recheck permissions even when the response was cached before revocation.
        ctx.require("cash.manage")
        ctx.require("sales.read")
        b = await body(req)
        raw = await req.body()
        rhash = hashlib.sha256(req.method.encode() + req.url.path.encode() + _query_part(req) + raw +
                               registers.replay_scope(ctx)).hexdigest()
        # no key from the client: the payout's own content is its key for a few seconds (review a-money item 9).
        # A client key longer than allowed is never stored: such a request is guarded like one without a key, and
        # can never pass for a server-made key (Codex P1 on #558).
        key = req.headers.get("idempotency-key", "").strip()
        if not key or len(key) > idempotency.MAX_CLIENT_KEY:
            key = idempotency.auto_key(rhash)

        def perform():
            drawer = CashDrawer(db)
            drawer.movement(ctx, _int(b.get("amount"), "amount"), str(b.get("kind", "")), str(b.get("note", "")))
            resp = J(drawer.summary(ctx))
            return resp.status_code, resp.body.decode("utf-8")

        # All awaits are above: the transaction below never spans an async yield.
        status, payload, replayed = await run_in_threadpool(
            idempotency.run,
            db, ctx, key=key, method=req.method, path=req.url.path,
            request_hash=rhash, ttl_days=IDEMPOTENCY_TTL_DAYS, action=perform,
            replay_only=getattr(req.state, "approval_replay_only", False))
        # A stored response must not restore visibility removed since the write.
        resp = J(redact_summary(ctx, json.loads(payload)), status_code=status)
        if replayed:
            resp.headers["Idempotent-Replay"] = "true"
        return resp

    @handler
    async def cash_close(req):
        ctx = await run_in_threadpool(ctx_of, req)
        b = _shaped(await body(req), "to_account")
        more = {"float_left": _int(b["float_left"], "float_left") if b.get("float_left") not in (None, "") else None,
                "to_account": b.get("to_account") or None,
                "handover": b["handover"] if isinstance(b.get("handover"), bool) else None,
                "float_ack": b["float_ack"] if isinstance(b.get("float_ack"), bool) else None}
        shift = b.get("shift_id")
        if shift is not None and not isinstance(shift, str):
            raise ValidationFailed(msg("api.shift_invalid"))
        # The count belongs to the shift the screen showed, and a close that names none closed whichever shift was
        # open when it arrived: a screen left open for a shift another till closed since then closed the NEXT
        # shift with the earlier count, and that shift showed a shortage it never had (Codex C2; #324 M2-06
        # guarded only the close that names its shift). The screen always sends it.
        if not shift:
            raise ValidationFailed(msg("cash.shift_required"), code="shift_required")
        # a count is a map of notes or an amount, never an empty list or nothing at all (#324 M2-19)
        if "denominations" in b:
            if not isinstance(b["denominations"], dict):
                raise ValidationFailed(msg("cash.denoms_invalid"))
            return J(await run_in_threadpool(CashDrawer(db).close, ctx, note=b.get("note"), denominations=b["denominations"],
                                             shift_id=shift, **more))
        if b.get("counted_cash") in (None, ""):
            raise ValidationFailed("اكتب المبلغ المعدود في الخزينة")
        return J(await run_in_threadpool(CashDrawer(db).close, ctx, _int(b.get("counted_cash"), "counted_cash"),
                                         b.get("note"), shift_id=shift, **more))

    # ------------------------------------------------------------- money accounts (F105) and reconciliation (F108)
    @handler
    async def money_accounts_view(req):
        ctx = ctx_of(req)
        if req.method == "POST":
            b = await body(req)
            return J(money.create_account(db, ctx, str(b.get("name", "")), str(b.get("kind", "")),
                                          allow_negative=b.get("allow_negative") is True), status_code=201)
        return J({"accounts": await off_loop(money.accounts, db, ctx,
                                             include_inactive=req.query_params.get("all") == "1"),
                  "drawer_totals": await off_loop(money.drawer_totals, db, ctx),
                  "kinds": money.ACCOUNT_KINDS, "movement_kinds": money.KINDS})

    @handler
    async def money_account_one(req):
        ctx = ctx_of(req)
        if req.method == "PATCH":
            return J(money.update_account(db, ctx, req.path_params["id"], await body(req)))
        return J(money.get_account(db, ctx, req.path_params["id"]))

    @handler
    async def money_movements_view(req):
        qp = req.query_params
        return J(await off_loop(money.movements, db, ctx_of(req), account_id=qp.get("account") or None,
                                kind=qp.get("kind") or None, date_from=qp.get("from") or None,
                                date_to=qp.get("to") or None, limit=_int(qp.get("limit") or 500, "limit")))

    @handler
    async def money_statement_view(req):
        qp = req.query_params
        return J(await off_loop(money.statement, db, ctx_of(req), req.path_params["id"], qp.get("from") or None,
                                qp.get("to") or None))

    @handler
    async def money_summary_view(req):
        qp = req.query_params
        return J(await off_loop(money.summary, db, ctx_of(req), qp.get("from") or None, qp.get("to") or None,
                                qp.get("by") or "day"))

    @handler
    async def money_transfer_view(req):
        b = await body(req)
        return J(money.transfer(db, ctx_of(req), str(b.get("from", "")), str(b.get("to", "")),
                                _int(b.get("amount"), "amount"), b.get("note")), status_code=201)

    @handler
    async def money_owner_view(req):
        b = await body(req)
        return J(money.owner_movement(db, ctx_of(req), str(b.get("account", "")), _int(b.get("amount"), "amount"),
                                      str(b.get("kind", "")), b.get("note")), status_code=201)

    @handler
    async def money_count_view(req):
        b = await body(req)
        return J(money.count(db, ctx_of(req), req.path_params["id"], _int(b.get("counted"), "counted"),
                             b.get("reason")), status_code=201)

    @handler
    async def money_adjust_view(req):
        b = await body(req)
        return J(money.adjust_opening(db, ctx_of(req), req.path_params["id"], _int(b.get("correct_balance"), "amount"),
                                      str(b.get("reason") or "")), status_code=201)

    @handler
    async def money_routes_view(req):
        ctx = ctx_of(req)
        if req.method == "PUT":
            b = await body(req)
            return J({"routes": money.set_route(db, ctx, str(b.get("method", "")), b.get("channel_id") or None,
                                                b.get("account_id") or None)})
        return J({"routes": money.routes(db, ctx)})

    @handler
    async def reconcile_parties_view(req):
        qp = req.query_params
        return J({"parties": await off_loop(reconcile.parties, db, ctx_of(req), qp.get("party") or None,
                                            qp.get("q", "")), "types": reconcile.TYPES})

    @handler
    async def reconcile_record_view(req):
        b = _shaped(await body(req), "adj_type")
        ctx = ctx_of(req)
        party, pid = str(b.get("party", "")), str(b.get("party_id", ""))
        if b.get("check"):
            return J(reconcile.check(db, ctx, party, pid, _int(b.get("statement_balance"), "statement_balance")))
        return J(reconcile.record(db, ctx, party, pid, _int(b.get("statement_balance"), "statement_balance"),
                                  program_balance=_int(b.get("program_balance"), "program_balance"),
                                  adj_type=b.get("adj_type") or None, note=b.get("note")), status_code=201)

    @handler
    async def opening_corrections_view(req):
        from ..dataimport import opening_balances as ob
        return J({"parties": await off_loop(ob.corrections, db, ctx_of(req), req.path_params["kind"],
                                            req.query_params.get("q", ""))})

    @handler
    async def opening_correct_view(req):
        from ..dataimport import opening_balances as ob
        ctx = ctx_of(req)
        kind, pid = req.path_params["kind"], req.path_params["id"]
        if req.method == "GET":
            return J({"history": ob.correction_history(db, ctx, kind, pid)})
        b = await body(req)
        if b.get("amount") in (None, "") or b.get("seen_opening") in (None, "") or b.get("seen_revision") in (None, ""):
            raise ValidationFailed(msg("api.balance_invalid"))
        return J(ob.correct(db, ctx, kind, pid, _int(b.get("amount"), "amount"),
                            seen_opening=_int(b.get("seen_opening"), "seen_opening"), reason=b.get("reason"),
                            seen_revision=_int(b.get("seen_revision"), "seen_revision")),
                 status_code=201)

    @handler
    async def reconcile_history_view(req):
        return J({"history": reconcile.history(db, ctx_of(req), req.path_params["party"], req.path_params["id"])})

    @handler
    async def cash_shifts(req):
        ctx = ctx_of(req)
        value = req.query_params.get("register")
        register_id = _int(value, "الخزينة") if value else None
        return J(await off_loop(lambda: {"shifts": CashDrawer(db).recent(ctx, register_id=register_id, closing=req.query_params.get("closing")),
                                         "drawer_totals": money.drawer_totals(db, ctx)}))

    @handler
    async def customer_usual(req):
        from ..sales import customers as cu
        return J({"items": await off_loop(cu.usual_items, db, ctx_of(req), req.path_params["id"])})

    @handler
    async def hikma_claim_api(req):
        from ..printing import hikma_copy
        from ..reports import hikma_claim as hk
        ctx, q = ctx_of(req), req.query_params

        def read():
            claim = hk.claim(db, ctx, q.get("branch") or "", q.get("from") or "", q.get("to") or "", q.get("regen") or None)
            return {**claim, "boxes": hikma_copy.boxes(db, ctx.org_id, claim)}      # for the copy the hospital gets
        return J(await off_loop(read))

    @handler
    async def hikma_claim_issue_api(req):
        """Record the claim as issued (or correct an issued one with `regen` + the reason in `note`)."""
        from ..reports import hikma_claim as hk
        ctx = await run_in_threadpool(ctx_of, req)
        b = _shaped(await body(req), "branch", "from", "to", "note", "regen", "expected")
        if max(b.get("from") or "", b.get("to") or "")[:4] > "2200":              # as a report's address with such a day
            raise ValidationFailed(msg("api.address_unreadable"), code="address_unreadable")
        return J(await run_in_threadpool(hk.issue, db, ctx, str(b.get("branch") or ""), str(b.get("from") or ""),
                                         str(b.get("to") or ""), str(b.get("note") or ""), b.get("regen") or None,
                                         str(b.get("expected") or "")))

    @handler
    async def hikma_claim_issued_api(req):
        """The claims this branch issued, and — for a period — the one that covers it beside a fresh read of its own
        days (review of 15/12/2026: a claim recorded under the old rule is named with its difference). Read only:
        nothing is issued or corrected here."""
        from ..reports import hikma_claim as hk
        ctx, q = ctx_of(req), req.query_params
        return J(await off_loop(hk.issued_claims, db, ctx, q.get("branch") or "", q.get("from") or None,
                                q.get("to") or None))

    @handler
    async def hospital_store_settings_api(req):
        from ..inventory import hospital_store as hs
        ctx = await run_in_threadpool(ctx_of, req)
        if req.method == "PUT":
            b = await body(req)
            return J(await run_in_threadpool(hs.set_enabled, db, ctx, b.get("enabled")))
        ctx.require("inventory.read")
        return J({"enabled": hs.enabled(db, ctx.org_id)})

    @handler
    async def hospital_store_stock_api(req):
        from ..inventory import hospital_store as hs
        ctx = await run_in_threadpool(ctx_of, req)
        return J(await off_loop(hs.stock, db, ctx))

    @handler
    async def hospital_store_opening_api(req):
        """Typed by hand for a few items: {lines:[{item_id, units, expiry_date, batch_no?, unit_cost, pack_price?}],
        ref} — the screen makes `ref` once per save, so a retried request is refused, never posted twice."""
        from ..inventory import hospital_store as hs
        ctx = await run_in_threadpool(ctx_of, req)
        b = await body(req)
        return J(await run_in_threadpool(hs.post_opening, db, ctx, b.get("lines"), b.get("ref"),
                                         str(b.get("note") or "")))

    @handler
    async def hospital_store_import_api(req):
        """E-Stock's hospital-stock.csv as text: {text, confirm}. Without confirm: what would move and what not."""
        from ..inventory import hospital_store as hs
        ctx = await run_in_threadpool(ctx_of, req)
        b = await body(req)
        return J(await run_in_threadpool(hs.load_estock_csv, db, ctx, b.get("text"), b.get("confirm") is True))

    @handler
    async def hikma_settings_api(req):
        from ..reports import hikma_claim as hk
        ctx = ctx_of(req)
        if req.method == "PUT":
            b = await body(req)
            # Codex H8: the advance is fixed at the agreed 10,000 a branch, so the screen need not send it
            adv = b.get("advance")
            return J(hk.save_settings(db, ctx, str(b.get("branch") or ""), b.get("customer_id") or None,
                                      None if adv is None else _int(adv, "advance")))
        ctx.require("costs.read")
        ctx.require("sales.totals")
        return J(hk.settings(db, ctx.org_id))

    @handler
    async def hikma_counter_line_api(req):
        """The claim's line «مبيعات من مخزن المستشفى اتدفعت عند الكاشير: حق المستشفى» (plan item 9), off by default.
        Whoever reads the claim sees whether it is on; the owner alone switches it, in a password session (a PIN session
        never holds settings.manage), and `set_counter_line` writes the audit row."""
        from ..reports import hikma_claim as hk
        ctx = ctx_of(req)
        if req.method == "PUT":
            b = await body(req)
            return J(hk.set_counter_line(db, ctx, b.get(hk.COUNTER_FLAG)))
        ctx.require("costs.read")
        ctx.require("sales.totals")
        return J({hk.COUNTER_FLAG: hk.counter_line_on(db, ctx.org_id),
                  "can_switch": ctx.is_owner and ctx.can("settings.manage")})

    @handler
    async def day_review_api(req):
        from ..reports.day_review import day_review
        return J(await off_loop(day_review, db, ctx_of(req), req.query_params.get("day") or None))

    @handler
    async def slow_requests(req):
        ctx = ctx_of(req)
        ctx.require("settings.manage")
        # only this pharmacy's requests (Codex P1 on #407); requests before sign-in carry no pharmacy and are not shown
        mine = [{k: v for k, v in x.items() if k != "org_id"} for x in SLOW_LOG if x.get("org_id") == ctx.org_id]
        return J({"threshold_ms": SLOW_MS, "requests": mine[::-1]})

    @handler
    async def shift_owner_summary(req):
        from ..reports.owner_summary import shift_summary
        return J(await off_loop(shift_summary, db, ctx_of(req), req.path_params["id"]))

    @handler
    async def cash_report(req):
        return J(await off_loop(CashDrawer(db).report, ctx_of(req), req.path_params["id"]))

    @handler
    async def cash_float_target(req):
        from ..sales import shift_tools
        ctx = ctx_of(req)
        if req.method == "POST":
            return J(shift_tools.save_target(db, ctx, (await body(req)).get("target")))
        ctx.require("cash.close")
        return J(shift_tools.get_target(db, ctx.org_id))

    @handler
    async def cash_change_count(req):
        """عدّ الفكة الدوري: قراءة الشاشة وتسجيل عدّ. سجل معلومة، ولا حركة نقدية."""
        from ..finance import change_count
        ctx = ctx_of(req)
        if req.method == "POST":
            b = await body(req)
            return J(await run_in_threadpool(change_count.record, db, ctx, b.get("denominations"), b.get("note")))
        return J(await off_loop(change_count.state, db, ctx))

    @handler
    async def cash_change_count_days(req):
        from ..finance import change_count
        b = await body(req)
        return J(await run_in_threadpool(change_count.set_every_days, db, ctx_of(req), b.get("every_days")))

    @handler
    async def sales_change_fill(req):
        """«مفيش فكة» (U2-20): small in-stock items that fit in the customer's change."""
        from ..sales import change_fill
        ctx = ctx_of(req)
        try:
            change = int(req.query_params.get("change") or 0)
        except ValueError:
            raise ValidationFailed("الباقي غير صحيح")
        return J(await off_loop(change_fill.suggestions, db, ctx, change, req.query_params.get("sale") or None))

    @handler
    async def cash_float_preview(req):
        """Which notes stay in the drawer and which go to the treasury, for the count on the close screen."""
        from ..sales import shift_tools
        from ..sales.cash import DRAWER_MAX, _too_large, count_total
        ctx = ctx_of(req)
        ctx.require("cash.close")
        registers.require_current(db, ctx)
        b = await body(req)
        total, clean = count_total(b.get("denominations") or {})
        if total > DRAWER_MAX:          # the close refuses this count; the preview refuses it before any work (P1-1)
            raise _too_large()
        fl = b.get("float_left")
        if fl is not None:              # the closer typed his own float: show the notes for that amount (Codex P2)
            try:
                fl = whole_number(fl)
            except (TypeError, ValueError):
                raise ValidationFailed(msg("cash.float_invalid"))
            if not 0 <= fl <= total:
                raise ValidationFailed(msg("cash.float_too_large"), code="float_too_large")

        def preview():                  # the note search runs off the server loop: one count never stops every till
            target = shift_tools.get_target(db, ctx.org_id)      # the owner's float target: what the dialog names
            if fl is None and b.get("empty_float"):    # the closer emptied the box: the close's own default (QA-31)
                from ..sales.cash import open_shift_id
                sid = b.get("shift_id") if isinstance(b.get("shift_id"), str) else None
                sid = sid or open_shift_id(db, ctx)
                row = db.one("SELECT opening_cash FROM cash_shifts WHERE id=? AND org_id=? AND branch_id=?"
                             " AND status='open'", (sid, ctx.org_id, ctx.branch_id)) if sid else None
                wanted = min(row["opening_cash"] if row else 0, total)
                return {**shift_tools.split_for(clean, target, shift_tools.default_float(clean, wanted, total)),
                        "wanted": wanted, "target": sum(target.values())}
            return {**shift_tools.split_for(clean, target, fl), "target": sum(target.values())}
        return J(await off_loop(preview))

    @handler
    async def cash_hunt(req):
        from ..finance import drawer_clues
        from ..sales import shift_tools

        def hunt():
            ctx, sid = ctx_of(req), req.path_params["id"]
            found = shift_tools.difference_hunt(db, ctx, sid)          # checks who may read this shift
            clues = drawer_clues.find(db, ctx, sid)
            if any(c["kind"] != "no_payout" for c in clues):           # an amount that fits is a visible cause
                found["hints"] = [h for h in found["hints"] if h != shift_tools.NO_CAUSE]
            return {**found, "clues": clues}
        return J(await off_loop(hunt))

    @handler
    async def shift_slip_page(req):
        """«إيصال تسليم الخزينة» — the short paper the cashier who closes the shift keeps (owner 14/12/2026).

        The full closing report is for the owner and the manager (`cash.see_expected`) and, by the existing rule,
        for the cashier who closed that shift; it is long: expected cash, difference, refunds, channels, drawer
        openings, credit sales, discounts per seller. The person who hands the drawer over needs one line of it:
        what he counted, the float he left, and what he is handing in. No expected, no difference, no breakdown —
        a cashier who may not see the drawer's figures cannot read them here either."""
        from ..printing import settings as rs
        ctx = ctx_of(req)
        # the slip's own reader rule and figures live once, in sales.cash.slip_figures: the page and the paper the
        # receipt printer gets (printing.documents.print_shift_slip) cannot drift apart
        from ..sales import cash as cash_mod
        row = cash_mod.slip_figures(db, ctx, req.path_params["id"])
        org = row["org"]
        e = _html.escape
        m = lambda p: cash_mod._pounds(p or 0)  # noqa: E731  (integer piasters, no float)
        tf = rs.get(db, ctx.org_id)["time_format"]
        t = lambda iso: rs.fmt_when(accounts.parse_iso(iso).astimezone(), tf) if iso else "—"  # noqa: E731
        counted_rows = shift_slip_rows(row["counted_cash"], row["float_left"])

        page = f"""<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>تسليم الخزينة</title>
<link rel="stylesheet" href="{_static_v('receipt.css')}"></head><body>
<div class="r"><h1>{e(org)}</h1><p>إيصال تسليم خزينة — {e(row['register_name'] or '')}<br>
من {t(row['opened_at'])} ({e(row['opened_by_name'] or '')})<br>إلى {t(row['closed_at'])} ({e(row['closed_by_name'] or '')})</p>
<table>
<tr><td>رصيد البداية (الفكة)</td><td>{m(row['opening_cash'])}</td></tr>
{counted_rows}
</table>
<p>الاسم والتوقيع: ............................</p>
<p><small>هذا إيصال التسليم فقط. تفاصيل الشيفت الكاملة للمالك والمدير.</small></p>
</div><script src="/static/print.js"></script></body></html>"""
        return Response(page, media_type="text/html; charset=utf-8")

    @handler
    async def shift_report_page(req):
        """Closing report sized for the 80mm receipt printer (browser print)."""
        from ..sales.cash import DENOMINATIONS, difference_word, small_difference
        ctx = ctx_of(req)
        r = CashDrawer(db).report(ctx, req.path_params["id"])
        org = db.one("SELECT name FROM organizations WHERE id=?", (ctx.org_id,))["name"]
        e = _html.escape
        m = lambda p: f"{(p or 0) / 100:,.2f}"  # noqa: E731
        from ..printing import settings as rs
        tf = rs.get(db, ctx.org_id)["time_format"]                                                        # #206
        t = lambda iso: rs.fmt_when(accounts.parse_iso(iso).astimezone(), tf) if iso else "—"  # noqa: E731
        k = r["cash_by_kind"]
        sale_rows = ([("مبيعات الصيدلية النقدية", r["store_cash_sales"]), ("فلوس توصيل استلمتها", r["delivery_in"])]
                     if r.get("delivery_in_count") else [("مبيعات نقدي", k.get("sale", 0))])
        rows = [("رصيد البداية", r["opening_cash"]), *sale_rows,
                ("تحصيل من العملاء (آجل وباقٍ حُفظ رصيدًا)", k.get("customer_payment", 0)), ("مرتجع نقدي", k.get("refund", 0)),
                ("إلغاء فواتير", k.get("void", 0)), ("مصروفات من الخزينة", k.get("payout", 0)), ("إيداع", k.get("deposit", 0)),
                ("منها تقريب النقدي (مش مبيعات)", r.get("rounding_total", 0))]
        cash_rows = "".join(
            f"<tr><td>{a}</td><td>{m(v)}</td></tr>"
            + (f"<tr><td><small>منها من شيفتات قديمة ({r['delivery_in_old_count']})</small></td><td>{m(r['delivery_in_old'])}</td></tr>"
               if a == "فلوس توصيل استلمتها" and r.get("delivery_in_old_count") else "")
            for a, v in rows if v or a == "رصيد البداية")
        ch_rows = "".join(
            f"<tr><td>{'بطاقة' if c['method'] == 'card' else 'تحويل'} — {e(c['channel'])}</td>"
            f"<td>{m(c['amount'] - c.get('refunded', 0))}</td></tr>"
            + (f"<tr><td>مرتجع على نفس المحفظة</td><td>{m(c['refunded'])}</td></tr>" if c.get("refunded") else "")
            for c in r["by_channel"])

        den = r["counted_detail"] or {}
        den_rows = "".join(f"<tr><td>{d / 100:g} × {den[str(d)]}</td><td>{m(d * den[str(d)])}</td></tr>"
                           for d in DENOMINATIONS if den.get(str(d)))
        diff = r["difference"]
        res = ("" if r["status"] != "closed" else
               f"<tr class='t'><td>{difference_word(diff)}</td><td>{m(abs(diff or 0))}</td></tr>")
        # delivery cash recorded in this shift by mistake and corrected to credit after its close: the figures
        # above are final, this line says how much of the difference is no real shortage
        res += "".join(f"<tr><td><small>من الفرق: مبلغ توصيل الفاتورة {c['sale_no']} سُجّل بالخطأ ثم صُحّح إلى آجل</small></td>"
                       f"<td>{m(c['cash_amount'])}</td></tr>" for c in r.get("delivery_corrections") or [])
        # #81: drawer-open commands (the printer cannot confirm the drawer physically opened)
        drawer = "".join(f"<tr><td><small>{t(d['at'])} {e(d.get('by') or '')} — {e(d.get('reason') or '')}"
                         f"{(' : ' + e(d['note'])) if d.get('note') else ''}{' (فشل)' if d.get('outcome') == 'failed' else ''}</small></td><td></td></tr>"
                         for d in r["drawer_manual"])
        drawer = (f"<hr><table><tr><td>فتح الدرج مع البيع النقدي</td><td>{r['drawer_auto_count']}</td></tr>"
                  f"<tr><td>فتح الدرج من غير بيع</td><td>{r['drawer_manual_count']}</td></tr>{drawer}</table>")
        # U2-28: duration, credit sales by customer, discounts by seller, notes kept / moved, signatures
        dur = ""
        if r.get("closed_at"):
            mins = int((accounts.parse_iso(r["closed_at"]) - accounts.parse_iso(r["opened_at"])).total_seconds() // 60)
            dur = f"<br>مدة الشيفت: {mins // 60} ساعة و{mins % 60} دقيقة"
        credit_rows = "".join(f"<tr><td>آجل فاتورة {c['sale_no']} — {e(c['customer'] or 'بدون اسم')}</td><td>{m(c['on_credit'])}</td></tr>"
                              for c in r.get("credit_sales") or [])
        disc_rows = "".join(f"<tr><td>خصم {e(d['name'] or '')} ({d['n']} فاتورة)</td><td>{m(d['total'])}</td></tr>"
                            for d in r.get("discount_by_user") or [])
        sp = r.get("float_split") or {}
        keep_rows = "".join(f"<tr><td>{int(d) / 100:g} × {n}</td><td>{m(int(d) * n)}</td></tr>"
                            for d, n in sorted((sp.get("keep") or {}).items(), key=lambda kv: -int(kv[0])))
        fl = r.get("float_left")
        kept = ""
        if r["status"] == "closed" and fl is not None:
            # the page is the paper the owner keeps when there is no printer: a close that left
            # the drawer short of the change the next shift needs says so here too, with what was wanted
            short = ""
            if r.get("float_short"):
                short = (f"<tr class='t'><td>الفكة للشيفت الجاي ناقصة</td><td>{m(r.get('float_short'))}</td></tr>"
                         f"<tr><td>الفكة المطلوبة للشيفت الجاي</td><td>{m(r.get('float_target'))}</td></tr>")
                if r.get("float_reason"):            # the person who closed wrote why: it belongs on the paper
                    short += f"<tr><td>سبب النقص</td><td>{e(r['float_reason'])}</td></tr>"
            kept = (f"<hr><table><tr class='t'><td>الفكة المتروكة في الخزينة</td><td>{m(fl)}</td></tr>{keep_rows}"
                    f"<tr class='t'><td>المحوَّل إلى الخزينة الرئيسية</td><td>{m((r['counted_cash'] or 0) - fl)}</td></tr>"
                    f"{short}</table>")
        hint = ""
        if r["status"] == "closed" and diff and not small_difference(diff):
            hint = "<p><small>دوّر على سبب الفرق من شاشة الشيفت ← «دوّر على الفرق» (قروش الفواتير، فتح الدرج، المرتجعات).</small></p>"
        page = f"""<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>إغلاق الشيفت</title>
<link rel="stylesheet" href="{_static_v('receipt.css')}"></head><body>
<div class="r"><h1>{e(org)}</h1><p>تقرير إغلاق الشيفت — {e(r['register_name'])}<br>من {t(r['opened_at'])} ({e(r['opened_by_name'] or '')})<br>
إلى {t(r['closed_at'])} ({e(r['closed_by_name'] or '')}){dur}</p>
<table><tr><td>عدد الفواتير</td><td>{r['sales_count']}</td></tr><tr><td>إجمالي المبيعات</td><td>{m(r['sales_total'])}</td></tr>
{f"<tr><td>الخصومات</td><td>{m(r['discount_total'])}</td></tr>" if r['discount_total'] else ""}
{f"<tr><td>مرتجعات ({r['returns_count']})</td><td>{m(r['returns_total'])}</td></tr>" if r['returns_count'] else ""}
{f"<tr><td>منها مرتجع على البطاقة</td><td>{m(r['card_refunds'])}</td></tr>" if r['card_refunds'] else ""}
{f"<tr><td>منها مرتجع للمحفظة</td><td>{m(r['transfer_refunds'])}</td></tr>" if r['transfer_refunds'] else ""}
{f"<tr><td>منها مرتجع على حساب العميل</td><td>{m(r['credit_refunds'])}</td></tr>" if r['credit_refunds'] else ""}
{f"<tr><td>فواتير ملغاة</td><td>{r['voided_count']}</td></tr>" if r['voided_count'] else ""}</table><hr>
<table>{cash_rows}<tr class="t"><td>المتوقع في الخزينة</td><td>{m(r['expected_cash'])}</td></tr></table>
{f"<hr><table>{den_rows}</table>" if den_rows else ""}
{f"<table><tr class='t'><td>المعدود</td><td>{m(r['counted_cash'])}</td></tr>{res}</table>" if r['counted_cash'] is not None else ""}
{f"<hr><table>{ch_rows}</table>" if ch_rows else ""}
{f"<table><tr><td>آجل</td><td>{m(r['credit_total'])}</td></tr>{credit_rows}</table>" if r['credit_total'] else ""}
{f"<hr><table>{disc_rows}</table>" if disc_rows else ""}
{kept}{hint}
{f"<p>ملاحظة: {e(r['close_note'])}</p>" if r.get('close_note') else ""}
{drawer}
<p class="f">توقيع الكاشير: ..................</p><p class="f">توقيع المستلم: ..................</p></div><script src="/static/print.js"></script></body></html>"""
        return Response(page, media_type="text/html; charset=utf-8")

    @handler
    async def print_receipt(req):
        ctx = ctx_of(req)
        # a reprint never opens the drawer (#81): the automatic pulse belongs to the sale's completion only
        # `given` (cash handed over) only shapes the change line on the paper; the sale itself is untouched
        b = await body(req)
        given = b.get("given", 0)
        if isinstance(given, bool) or not isinstance(given, int) or not 0 <= given <= 100_000_000:
            given = 0
        return J(await run_in_threadpool(printing.print_receipt, db, ctx, req.path_params["id"], given=given))

    @handler
    async def print_return_receipt(req):
        ctx = ctx_of(req)
        await body(req)
        return J(await run_in_threadpool(print_docs.print_return_receipt, db, ctx, req.path_params["id"]))

    @handler
    async def print_shift_report(req):
        ctx = ctx_of(req)
        await body(req)
        return J(await run_in_threadpool(print_docs.print_shift_report, db, ctx, req.path_params["id"]))

    @handler
    async def print_shift_slip(req):
        """The short hand-over slip on the receipt printer (owner 20/12/2026: the page printed «؟» all over)."""
        ctx = ctx_of(req)
        await body(req)
        return J(await run_in_threadpool(print_docs.print_shift_slip, db, ctx, req.path_params["id"]))

    @handler
    async def print_supplier_return(req):
        ctx = ctx_of(req)
        await body(req)
        return J(await run_in_threadpool(print_docs.print_supplier_return, db, ctx, req.path_params["id"]))

    @handler
    async def print_drawer(req):
        ctx = ctx_of(req)
        b = await body(req)
        return J(await run_in_threadpool(printing.open_drawer, db, ctx, str(b.get("reason", "")),
                                         note=str(b.get("note", ""))))

    @handler
    async def print_printers(req):
        return J(await run_in_threadpool(printing.printers_payload, db, ctx_of(req)))

    @handler
    async def print_test(req):
        ctx = ctx_of(req)
        b = await body(req)
        return J(await run_in_threadpool(printing.print_test, db, ctx, b.get("target") or None))

    @handler
    async def return_receipt(req):
        """Printed slip for a return: what came back, how much, how it was refunded, who and why."""
        from ..printing import escpos as _esc, settings as rs
        ctx = ctx_of(req)
        x = Sales(db).return_receipt(ctx, req.path_params["id"])
        r, sale = x["return"], x["sale"]
        cfg = rs.get(db, ctx.org_id)
        if req.query_params.get("w") in ("58", "80"):
            cfg["paper"] = int(req.query_params["w"])
        org = db.one("SELECT name FROM organizations WHERE id=?", (ctx.org_id,))["name"]
        e = _html.escape
        m = lambda p: f"{(p or 0) / 100:,.2f}"  # noqa: E731
        rl = "en" if cfg.get("receipt_lang") == "en" else "ar"     # the customer's copy, its own setting (جزء ج)

        def L(ar: str, en: str) -> str:
            return en if rl == "en" else ar

        def name(it):
            if it.get("hide_on_receipt"):       # the owner chose to keep this name off the paper
                return "—"
            if cfg["names"] == "ar":
                return f"<bdi>{e(_esc.upper_en(it.get('name_ar') or it['name']))}</bdi>"
            return f"<bdi>{e(_esc.upper_en(it.get('name_en') or it['name']))}</bdi>"
        rows = "".join(f"<tr><td>{name(l['item'])}<br><small>{l['returned_now']} {e(l['item']['base_unit'] if l['item']['base_unit'] not in (None, 'unit') else L('وحدة', 'unit'))}</small></td><td></td></tr>"
                       for l in x["lines"])
        when = rs.fmt_when(accounts.parse_iso(r["created_at"]).astimezone(), cfg["time_format"])
        if rl == "en":                          # the same clock, in the page's own language (جزء ج)
            when = when.replace("ص", "AM").replace("م", "PM").replace(" ", "\u00a0")
        sold = accounts.parse_iso(sale["completed_at"]).astimezone().strftime("%d/%m/%Y")
        MET = ({"cash": "Cash from the drawer", "card": "To the card", "credit": "On the customer's account",
                "transfer": "To the original wallet"} if rl == "en" else
               {"cash": "نقدًا من الخزينة", "card": "بالبطاقة", "credit": "على حساب العميل", "transfer": "إلى المحفظة الأصلية"})
        exchange = x["exchange"]
        parts = exchange["refund_due"] if exchange else x["refund_payments"]
        total_back = exchange["settled"]["refund"] if exchange else r["total"]
        tenders = "".join(
            f"<tr><td>{MET.get(p['method'], '')}{' · ' + e(p['channel']) if p['channel'] else ''}</td>"
            f"<td>{m(p['amount'])}</td></tr>" for p in parts)
        exchange_value = (f"<tr><td>{L('قيمة الأصناف المرتجعة في الاستبدال', 'Value of the returned items in the exchange')}</td><td>{m(r['total'])}</td></tr>"
                          if exchange else "")
        head = "".join(f"<p>{e(v)}</p>" for v in cfg["lines"] if v)
        info = [f"{L('إيصال مرتجع — فاتورة رقم', 'Return receipt — invoice')} {sale['sale_no']}",
                (f"Sold <bdi dir='ltr'>{sold}</bdi> · returned <bdi dir='ltr'>{when}</bdi>" if rl == "en" else
                 f"بيعت <bdi dir='ltr'>{sold}</bdi> · أُرجعت <bdi dir='ltr'>{when}</bdi>"),
                f"{L('سجّله', 'Recorded by')}: {e(r['by_name'] or '')}"]
        if sale.get("customer"):
            info.append(f"{L('العميل', 'Customer')}: {e(sale['customer']['name'])}")
        page = f"""<!doctype html><html lang="{rl}" dir="{'ltr' if rl == 'en' else 'rtl'}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{L('مرتجع', 'Return')} {sale['sale_no']}</title>
<link rel="stylesheet" href="{_static_v('receipt.css')}">{f'<link rel="stylesheet" href="{_static_v("receipt-58.css")}">' if cfg['paper'] == 58 else ''}</head><body class="w{cfg['paper']}">
<div class="r">{f"<p>{e(cfg['header'])}</p>" if cfg['header'] else ""}<h1>{e(cfg['title'] or org)}</h1>{head}<p class="tag">{L('مرتجع', 'RETURN')}</p><p>{'<br>'.join(info)}</p><hr>
<table>{rows}</table><hr><table>
{exchange_value}<tr class="t"><td>{L('المبلغ المرتجع', 'Amount refunded')}</td><td>{m(total_back)}</td></tr>{tenders}</table>
<p class="s">{L('السبب', 'Reason')}: {e(r['reason'])}</p><p class="sig">{L('توقيع العميل', 'Customer signature')}: ................</p></div><script src="/static/print.js"></script></body></html>"""
        return Response(page, media_type="text/html; charset=utf-8")

    @handler
    async def receipt(req):
        """Printable receipt for 80 / 58 mm thermal printers (browser print), as set in the program page."""
        from ..printing import settings as rs
        from ..sales.service import return_window_days
        ctx = ctx_of(req)
        sale = Sales(db).get(ctx, req.path_params["id"])
        if sale["status"] not in ("completed", "voided") or not sale.get("completed_at"):   # never a discarded draft
            # a voided invoice prints its void slip (owner 04/12)
            raise ValidationFailed("الإيصال متاح للفواتير المكتملة أو الملغاة فقط")
        voided = sale["status"] == "voided"
        cfg = rs.get(db, ctx.org_id)
        if req.query_params.get("w") in ("58", "80"):
            cfg["paper"] = int(req.query_params["w"])
        org = db.one("SELECT name FROM organizations WHERE id=?", (ctx.org_id,))["name"]
        e = _html.escape
        m = lambda p: f"{(p or 0) / 100:,.2f}"  # noqa: E731
        # جزء ج (21/12): the receipt's own words. The customer reads the paper, not the cashier's screen, so the
        # pharmacy sets this once in print settings; the default is Arabic, which is what the counter prints today.
        rl = "en" if cfg.get("receipt_lang") == "en" else "ar"

        def L(ar: str, en: str) -> str:
            return en if rl == "en" else ar

        def name(it):
            if it.get("hide_on_receipt"):       # the owner chose to keep this name off the paper
                return "—"
            if cfg["names"] == "ar":
                return f"<bdi>{e(_esc.upper_en(it.get('name_ar') or it['name']))}</bdi>"
            if cfg["names"] == "both" and it.get("name_ar") and it.get("name_en"):
                return f"<bdi>{e(_esc.upper_en(it['name_en']))}</bdi><br><small><bdi>{e(it['name_ar'])}</bdi></small>"
            return f"<bdi>{e(_esc.upper_en(it.get('name_en') or it['name']))}</bdi>"   # UX-26: an English name reads left to right

        from ..printing import escpos as _esc

        rows = []
        restricted = False
        # UX-26: hidden discount kinds folded into the lines; the quantity's own words follow the page's language
        view = _esc.discount_view(sale, cfg, rl)
        for l, prices, item_off in view["lines"]:
            restricted |= bool(l["item"].get("no_return"))
            exp = ""
            if cfg["show_expiry"]:
                exps = sorted({a.get("expiry_date") or "" for a in l["allocations"] if a.get("expiry_date")})
                exp = f" · {L('صلاحية', 'Exp')} {' / '.join(rs.fmt_month(x) for x in exps)}" if exps else ""
            disc = "" if not item_off else f" · {L('خصم', 'Disc')} {l['discount_bp'] / 100:g}%" if l["discount_bp"] else \
                f" · {L('خصم', 'Disc')} {m(l['discount_amount'])} {L('ج', 'EGP')}" if l.get("discount_amount") else ""
            star = " ✱" if l["item"].get("no_return") else ""
            for i, (qty, price, gross) in enumerate(prices):
                title = f"{name(l['item'])}{star}<br>" if not i else ""
                shown = e(qty) + (f" × {m(price)}" if price is not None else "")
                details = exp + disc if not i else ""
                rows.append(f"<tr><td>{title}<small>{shown}{details}</small></td><td>{m(gross)}</td></tr>")
        MET = ({"cash": "Cash", "card": "Card", "transfer": "Wallet", "credit": "Credit"} if rl == "en" else
               {"cash": "نقدي", "card": "بطاقة", "transfer": "محفظة", "credit": "آجل"})
        pays = sale.get("payments") or []
        delivery = sale.get("delivery") or {}
        is_delivery = sale.get("kind") == "delivery"

        def pay_label(p):
            """The paper's own wording, so a reprint from «فواتير البيع» reads like the till's copy (M-026):
            a wallet is «محفظة», and a delivery's cash stays «نقدي عند الاستلام» until the courier hands it in.
            The page used to say «تحويل», and «نقدي» as if the cash had already been paid."""
            if p["method"] == "cash" and is_delivery and delivery.get("status") not in ("delivered", "settled"):
                return L("نقدي عند الاستلام", "Cash on delivery")
            return MET.get(p["method"], "")

        pay = "".join(f"<tr><td>{pay_label(p)}{' — ' + e(p['channel']) if p.get('channel') else ''}</td><td>{m(p['amount'])}</td></tr>"
                      for p in pays)
        if not pays:
            pay = "".join(f"<tr><td>{lbl}</td><td>{m(sale[k])}</td></tr>" for k, lbl in
                          (("paid_cash", MET["cash"]), ("paid_card", MET["card"]), ("on_credit", MET["credit"]))
                          if sale.get(k))
        cashier = db.one("SELECT full_name FROM users WHERE id=?", (sale["created_by"],))
        # F27: change due — only on the receipt opened right after checkout (?given=, never stored)
        try:
            given = int(req.query_params.get("given") or 0)
        except ValueError:
            given = 0
        cash = sale.get("paid_cash") or 0
        if cfg["show_change"] and cash and cash < given <= 100_000_000:
            pay += (f"<tr><td>{L('المدفوع من العميل', 'Cash received')}</td><td>{m(given)}</td></tr>"
                    f"<tr class='chg'><td>{L('الباقي', 'Change')}</td><td>{m(given - cash)}</td></tr>")
        count = (f"<tr><td>{L('عدد الأصناف', 'Items')}</td><td>{len(sale['lines'])}</td></tr>"
                 if cfg["show_item_count"] and sale["lines"] else "")
        bx = sum(p["qty"] for l in sale["lines"] for p in l["official_prices"] if p["pack"])
        un = sum(p["qty"] for l in sale["lines"] for p in l["official_prices"] if not p["pack"])
        if sale["lines"]:                    # U2-23: the total quantity
            count += (f"<tr><td>{L('إجمالي الكمية', 'Total quantity')}</td><td>"
                      + " + ".join(x for x in (f"{bx} {L('علبة', 'box')}" if bx else "",
                                               f"{un} {L('وحدة', 'unit')}" if un else "") if x)
                      + "</td></tr>")
        cu = sale.get("customer")
        if cu and sale.get("on_credit") and cu.get("balance_before") is not None:   # U2-23: his balance
            pay += (f"<tr><td>{L('الرصيد السابق', 'Previous balance')}</td><td>{m(cu['balance_before'])}</td></tr>"
                    f"<tr><td>{L('الرصيد الحالي', 'Current balance')}</td><td>{m(cu['balance'])}</td></tr>")
        hd = []
        if cfg["has_logo"]:
            from ..printing import logo as logo_mod
            png = logo_mod.get_png(db, ctx.org_id)
            if png:
                hd.append(f'<img alt="" src="data:image/png;base64,{base64.b64encode(png).decode()}">')
        from ..printing import qr as qr_mod, qrlinks

        def qr_fig(text, own):
            if not text:
                return ""
            try:
                code = qr_mod.svg(qr_mod.encode(text), 22 if cfg["paper"] == 80 else 17)
            except qr_mod.QRTooLong:
                return ""
            cap = qrlinks.caption(text, own)
            return f"<figure class='qr'>{code}{f'<figcaption>{e(cap)}</figcaption>' if cap else ''}</figure>"
        if cfg["qr_text"]:
            hd.append(qr_fig(cfg["qr_text"], cfg["qr_caption"]))
        hd = [x for x in hd if x]
        header = f'<div class="hd{" one" if len(hd) == 1 else ""}">{"".join(hd)}</div>' if hd else ""
        bottom_qr = f"<div class='hd one'>{qr_fig(cfg['qr2_text'], cfg['qr2_caption'])}</div>" if cfg["qr2_text"] else ""
        bottom_qr += qrlinks.social_html(cfg)        # owner 09/12: the row of small codes; "" when none is set
        d = sale.get("delivery") or {}
        head = "".join(f"<p>{e(x)}</p>" for x in cfg["lines"] if x)
        head += "".join(f"<p>{lbl}: {e(cfg[k])}</p>" for k, lbl in
                        (("tax_no", L("رقم التسجيل الضريبي", "Tax reg. no.")),
                         ("cr_no", L("السجل التجاري", "Comm. reg. no."))) if cfg[k])
        when = rs.fmt_when(accounts.parse_iso(sale['completed_at']).astimezone(), cfg["time_format"])
        if rl == "en":                          # the same clock, in the page's own language
            when = when.replace("ص", "AM").replace("م", "PM")
        info = [f"{L('فاتورة رقم', 'Invoice')} {sale['sale_no']}", when]
        if cfg["show_cashier"] and cashier:
            info.append(f"{L('البائع', 'Cashier')}: {e(cashier['full_name'])}")
        if cfg["show_customer"] and sale.get("customer"):
            cu = sale["customer"]
            # UX-26 (owner 26/11): the customer's name, phone and address bold and larger
            info.append('<b class="cu">' + f"{L('العميل', 'Customer')}: {e(cu['name'])}"
                        + (f" ({L('كود', 'code')} {e(str(cu['estock_code']))})" if cu.get("estock_code") is not None else "")
                        + "</b>")
            if sale.get("on_credit") and sale.get("kind") != "delivery":   # U2-23 (a delivery prints its own line)
                info += [f'<b class="cu">{lbl}: {e(cu[k])}</b>' for k, lbl in
                         (("phone", L("موبايل", "Mobile")), ("address1", L("العنوان", "Address"))) if cu.get(k)]
        if sale.get("kind") == "delivery":
            info.append('<b class="cu">' + L("توصيل: ", "Delivery: ")
                        + e(" ".join(x for x in (d.get("address"), d.get("phone")) if x)) + "</b>")
        void_box = ""
        if voided:
            vby = db.one("SELECT full_name FROM users WHERE id=?", (sale.get("voided_by"),)) if sale.get("voided_by") else None
            vwhen = rs.fmt_when(accounts.parse_iso(sale["voided_at"]).astimezone(), cfg["time_format"]) if sale.get("voided_at") else ""
            void_box = (f"<div class='void'><h2>{L('إيصال إلغاء — هذه الفاتورة ملغاة', 'VOID RECEIPT — this invoice is cancelled')}</h2>"
                        + (f"<p>{L('السبب', 'Reason')}: {e(sale.get('void_reason') or '')}</p>" if sale.get("void_reason") else "")
                        + (f"<p>{L('أُلغيت', 'Voided')}: {e(vwhen)}</p>" if vwhen else "")
                        + (f"<p>{L('ألغاها', 'Voided by')}: {e(vby['full_name'])}</p>" if vby else "")
                        + f"<p>{L('أُعيدت هذه الأصناف إلى المخزون', 'These items went back to stock')}</p></div><hr>")
        # the last line: the built-in default follows the page's language; a footer the owner typed is his own
        # words and prints exactly as he wrote it (and an old record without the flag is his, see settings.footer_for)
        footer = rs.footer_for(cfg, rl)
        policy = ""
        if cfg["show_return_policy"] and not voided:
            # one text for both receipts (B1): Arabic number agreement, 0 days, the ✱ note
            days = return_window_days(db, ctx.org_id)
            policy = f"<p class='s'>{e(_esc.policy_text(days, restricted, rl))}</p>"
        page = f"""<!doctype html><html lang="{rl}" dir="{'ltr' if rl == 'en' else 'rtl'}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{L('إيصال إلغاء' if voided else 'إيصال', 'Void receipt' if voided else 'Receipt')} {sale['sale_no']}</title>
<link rel="stylesheet" href="{_static_v('receipt.css')}">{f'<link rel="stylesheet" href="{_static_v("receipt-58.css")}">' if cfg['paper'] == 58 else ''}</head><body class="w{cfg['paper']}">
<div class="r">{f"<p>{e(cfg['header'])}</p>" if cfg['header'] else ""}{header}<h1>{e(cfg['title'] or org)}</h1>{head}<p>{'<br>'.join(info)}</p><hr>{void_box}
<table>{''.join(rows)}</table><hr><table>{count}
<tr><td>{L('الإجمالي', 'Subtotal')}</td><td>{m(view['subtotal'])}</td></tr>
{f"<tr><td>{L('الخصم', 'Discount')}</td><td>{m(view['shown'])}</td></tr>" if view['item'] is not None or view['invoice'] is not None else ""}
{f"<tr><td>{L('رسوم التوصيل', 'Delivery fee')}</td><td>{m(sale['delivery_fee'])}</td></tr>" if sale.get('delivery_fee') else ""}
{f"<tr><td>{L('التقريب', 'Rounding')}</td><td>{'+' if sale['rounding'] > 0 else '-'}{m(abs(sale['rounding']))}</td></tr>" if sale.get('rounding') and cfg['show_rounding'] else ""}
<tr class="t"><td>{L('المطلوب', 'Total due')}</td><td>{m(sale['total'] + (sale.get('rounding') or 0))}</td></tr>{pay}</table>
<p class="f">{e(footer)}</p>{policy}{bottom_qr}</div><script src="/static/print.js"></script></body></html>"""
        return Response(page, media_type="text/html; charset=utf-8")

    def _text_dir(text: str) -> str:
        """Which way a line runs, for a cell that has to say it: Arabic and Hebrew run right to left."""
        from ..printing.escpos import text_direction
        return text_direction(text)

    def _label_barcode_ok(cfg: dict, it, data: dict) -> None:
        """QA-29: a barcode that cannot be drawn (Code 128 is English letters and digits only; an Arabic item code
        with no barcode) is refused with what to do, before anything prints. It was a 500 inside the hidden print
        frame: nothing printed and nothing was said."""
        from ..printing import barcode as bc
        if not cfg["label_fields"].get("barcode"):
            return
        try:
            bc.svg(data["value"])
            return
        except ValueError:
            pass
        name = it["name_ar"] or it["name_en"] or it["code"] or ""
        why = (msg("print.label_code_not_english").format(code=data["value"]) if data["value"]
               else msg("print.label_no_code"))
        raise ValidationFailed(msg("print.label_barcode").format(name=name, why=why), code="label_barcode",
                               details={"item_id": it["id"], "why": why})

    @handler
    async def labels_page(req):
        """Barcode labels for browser printing: ?items=<id>:<count>,... — the owner's fields and size (#84),
        one label per page on a label roll, or a grid on an A4 sheet."""
        from ..printing import barcode as bc, labels as lb, service as ps, settings as rs
        ctx = ctx_of(req)
        ctx.require("items.read")
        cfg = ps.label_config(db, ctx, rs.get(db, ctx.org_id))
        w, h = ps.label_size(cfg, req.query_params.get("size"))
        wanted = []
        for part in (req.query_params.get("items") or "").split(",")[:200]:
            iid, _, n = part.partition(":")
            if iid:
                wanted.append((iid, max(1, min(int(n) if n.isdecimal() else 1, 500))))
        e = _html.escape
        cells, refused = [], []
        for iid, n in wanted:
            it = db.one("SELECT * FROM items WHERE id=? AND org_id=?", (iid, ctx.org_id))
            if not it or (it["hidden"] and not ctx.can("items.hidden")):
                continue
            data = ps.label_data(db, ctx, it, cfg)
            try:
                _label_barcode_ok(cfg, it, data)
                on, _dropped = lb.layout(cfg["label_fields"], data, w, h, cfg["label_dpi"])
            except ValidationFailed as err:
                refused.append((it, err))
                continue
            except lb.PrinterError as err:
                # this page prints from the browser on the saved size, whatever printer the direct print uses: only the
                # sheet has words of its own here (independent review of #908: it named Windows' paper, 38 for 60)
                refused.append((it, ps.label_refusal(err, w, "a4" if cfg["label_lang"] == "a4" else "")))
                continue
            phone = e(data["phone"]) if on["phone"] else ""
            pharmacy = f'<span dir="rtl">{e(data["pharmacy"])}</span>' if on["pharmacy"] else ""
            top = f'<div class="t"><span>{phone}</span>{pharmacy}</div>' if on["phone"] or on["pharmacy"] else ""
            mark = f'<div class="b">{bc.svg(data["value"])[0]}</div>' if on["barcode"] else ""   # text-only: no 4 mm box
            # the name follows its own direction: forced ltr, a long Arabic name lost its beginning to the
            # ellipsis and the label read «٢٠ قرص فوار سريع الذوبان» with no drug name on it (جزء ج، 21/12)
            name = (f'<div class="n" dir="{_text_dir(data["name"])}">{e(data["name"][:40])}</div>'
                    if on["name"] else "")
            left = data["code"] if on["code"] else data["value"] if on["digits"] else ""
            bottom = (f'<div class="c"><span>{e(left)}</span><span>{e(data["expiry"]) if on["expiry"] else ""}</span>'
                      f'<b>{e(data["price"]) if on["price"] else ""}</b></div>') if (left or on["expiry"] or on["price"]) else ""
            content = bottom + name if data["internal_barcode"] and on["barcode"] else name + bottom
            cells += [f'<div class="lb">{top}{mark}{content}</div>'] * n
        if refused:                                   # all of them at once: the screen prints the others (review of 925)
            raise ps.labels_refused(refused)
        if not cells:
            raise ValidationFailed("اختر الأصناف")
        ps.confirm_large_labels(db, ctx, wanted, req.query_params.get("confirm") == "1")
        if req.query_params.get("check") == "1":       # QA-29: the screen asks first; nothing printed, nothing recorded
            return Response(status_code=204)
        with db.transaction():
            audit.record(db, ctx, "print.labels", "item", None, after={"labels": len(cells), "size": f"{w:g}x{h:g}"})
        a4 = cfg["label_lang"] == "a4"
        css = f"/labels/page.css?w={w:g}&h={h:g}" + (f"&a4={cfg['label_a4']}" if a4 else "")
        page = f"""<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8"><title>ملصقات باركود</title>
<link rel="stylesheet" href="{_static_v('labels.css')}"><link rel="stylesheet" href="{e(css)}"></head><body class="{'a4' if a4 else 'roll'}">{''.join(cells)}
<script src="/static/print.js"></script></body></html>"""
        return Response(page, media_type="text/html; charset=utf-8")

    async def labels_css(req):
        """Page and label size for the labels page: any size the settings accept, roll or A4 grid (#84)."""
        from ..printing import labels as lb, settings as rs
        q = req.query_params
        try:
            w, h = lb.parse_size(f"{q.get('w', '')}x{q.get('h', '')}") if not q.get("a4") else (0, 0)
        except lb.PrinterError:
            return Response("", status_code=400)
        if q.get("a4"):
            try:
                cols, rows = rs.a4_grid(q["a4"])
            except ValidationFailed:
                return Response("", status_code=400)
            w, h = lb.a4_cell(cols, rows)
            css = (f"@page {{ size: 210mm 297mm; margin: 0; }}\nbody.a4 {{ display: grid; grid-template-columns: repeat({cols}, {w:g}mm);"
                   f" grid-auto-rows: {h:g}mm; gap: 0; padding: 0; }}\n.a4 .lb {{ page-break-after: auto; break-inside: avoid; }}\n")
        else:
            css = f"@page {{ size: {w:g}mm {h:g}mm; margin: 0; }}\n"
        # the margin the bar-width check assumes (labels.PAD_MM): the barcode is never stretched thinner than checked
        css += f".lb {{ width: {w:g}mm; height: {h:g}mm; padding: {lb.PAD_MM:g}mm; }}\n"
        if h < 20:
            css += ".lb .n, .lb .t, .lb .c { font-size: 6pt; } .lb .c b { font-size: 6.5pt; }\n"
        return Response(css, media_type="text/css", headers={"Cache-Control": "no-cache"})

    @handler
    async def label_preview(req):
        from ..printing import service as ps
        ctx = ctx_of(req)
        b = await body(req)
        png, dropped, info = await run_in_threadpool(ps.label_preview, db, ctx, b)
        return Response(png, media_type="image/png", headers={"X-Label-Dropped": ",".join(dropped),
                                                              "X-Label-Size": info["size"], "X-Label-Source": info["source"]})

    @handler
    async def print_label_test(req):
        from ..printing import service as ps
        ctx = ctx_of(req)
        b = await body(req)
        return J(await run_in_threadpool(ps.print_label_test, db, ctx, b if isinstance(b, dict) else {}))

    # ------------------------------------------------------------- U4-0: device settings from an older copy
    def _dev_dirs() -> tuple:
        off = autob.settings().get("offsite_dir")
        return (Path(off),) if off else ()

    @handler
    async def device_restore_sources(req):
        from ..core import device_settings as dvs
        ctx_of(req).require("settings.manage")
        rows = await run_in_threadpool(dvs.sources, s.data_dir, s.backup_path, _dev_dirs())
        return J({"sources": [{k: r[k] for k in ("id", "kind", "name", "when")} for r in rows]})

    @handler
    async def device_restore_preview(req):
        from ..core import device_settings as dvs
        ctx = ctx_of(req)
        ctx.require("settings.manage")
        b = await body(req)
        sid, dirs = str(b.get("source") or ""), _dev_dirs()
        # the folder scan touches D: and the off-site folder (a sleeping drive): off the event loop
        return J(await run_in_threadpool(lambda: dvs.preview(db, ctx, dvs._find(sid, s.data_dir, s.backup_path, dirs))))

    @handler
    async def device_restore_apply(req):
        from ..core import device_settings as dvs
        ctx = ctx_of(req)
        ctx.require("settings.manage")
        b = _shaped(await body(req), texts=("groups",))
        sid, dirs = str(b.get("source") or ""), _dev_dirs()
        # the folder scan touches D: and the off-site folder (a sleeping drive): off the event loop
        return J(await run_in_threadpool(lambda: dvs.restore(db, ctx, dvs._find(sid, s.data_dir, s.backup_path, dirs), b.get("groups"))))

    @handler
    async def print_label_calibrate(req):
        from ..printing import service as ps
        ctx = ctx_of(req)
        b = await body(req)
        return J(await run_in_threadpool(ps.calibrate_labels, db, ctx, b if isinstance(b, dict) else {}))

    @handler
    async def print_labels_api(req):
        from ..printing import service as ps
        ctx = ctx_of(req)
        b = _shaped(await body(req), parts=("items",))
        wanted = []
        for x in (b.get("items") or [])[:200]:
            if isinstance(x, dict) and x.get("id"):
                wanted.append((str(x["id"]), x.get("count", 1)))

        def run():
            from ..printing import settings as rs
            ctx.require("items.read")                  # before the check names an item (review P2)
            cfg = ps.label_config(db, ctx, rs.get(db, ctx.org_id))    # this device's own label printer wins
            refused = []
            if cfg["label_lang"] not in ("browser", "a4"):          # QA-29: refused with a reason, before the printer
                for iid, _n in wanted:
                    it = db.one("SELECT * FROM items WHERE id=? AND org_id=?", (iid, ctx.org_id))
                    if it and not (it["hidden"] and not ctx.can("items.hidden")):
                        try:
                            _label_barcode_ok(cfg, it, ps.label_data(db, ctx, it, cfg))
                        except ValidationFailed as e:
                            refused.append((it, e))
            if refused:
                raise ps.labels_refused(refused)
            return ps.print_labels(db, ctx, wanted, size=b.get("size"), confirmed=b.get("confirm") is True)
        return J(await run_in_threadpool(run))

    @handler
    async def receipt_logo(req):
        """The stored receipt logo as it will print (black/white), for the settings page preview (F27)."""
        from ..printing import logo as logo_mod
        ctx = ctx_of(req)
        png = logo_mod.get_png(db, ctx.org_id)
        if not png:
            return Response(status_code=404)
        return Response(logo_mod.print_look(png), media_type="image/png", headers={"Cache-Control": "no-store"})

    @handler
    async def receipt_settings(req):
        from ..printing import settings as rs
        ctx = ctx_of(req)
        if req.method == "PUT":
            return J(rs.save(db, ctx, await body(req)))
        cfg = rs.get(db, ctx.org_id)
        device = registers.current(db, ctx)
        # M-024: the screen shows (and saves) the calibration of the device it is open on
        return J({**cfg, **rs.calibration(device, cfg),
                  "device_label_lang": printing.label_config(db, ctx, cfg)["label_lang"],
                  "device_register": {"id": device["id"], "name": device["name"]} if device else None})

    @handler
    async def health(req):
        from ..core import app_window
        # review full-2026-12-04 M-123: a phone or any other machine on the LAN reads this without a login, so
        # it is told the program is up and nothing about which build it runs. The launcher, the local scripts
        # and a signed-in screen still get the detail (the reload after an update reads the web build).
        local = own_pc(req)      # this PC itself: loopback with nothing in front of it, or the test client
        try:
            ctx_of(req)
            signed_in = True
        except Unauthorized:
            signed_in = False
        out = {"ok": True, "app_window_only": app_window.only(s.data_dir)}
        if local or signed_in:
            from ..printing import escpos as _paper
            from ..version import __version__
            from ..core import capabilities as caps
            out.update(version=__version__, schema=db.one("SELECT max(version) v FROM schema_migrations")["v"],
                       boot_id=os.environ.get("PHARM_BOOT_ID"), web=_web_build(),
                       # whether this copy can join Arabic letters on the receipt, and which library version:
                       # the installer carries it and the in-app update may not, so the program answers for itself
                       receipt_shaping={"available": _paper.shaping_available(),
                                        "version": _paper.shaping_version()},
                       # the fields this server really stores: a screen reads these, never a migration number
                       capabilities=caps.names())
        return J(out)

    async def open_app_window(req):
        """POST, from a browser tab on this PC only: open the program in its own window (owner 04/12/2026). No
        session needed: it starts a window on this PC and writes nothing. A tab on a phone is never blocked."""
        from ..core import app_window
        if client_ip(req) not in ("127.0.0.1", "::1", "testclient"):
            return J({"ok": False, "reason": "not_local"}, status_code=403)
        try:
            _auth_screen(req, screen_only=True)          # the program's own screen only, as the keyboard switch
        except Unauthorized:
            return J({"ok": False, "reason": "not_this_screen"}, status_code=403)
        if os.environ.get("PHARM_LAUNCHER") != "1":    # a test or developer server never starts a window
            return J({"ok": False, "reason": "not_installed"}, status_code=503)
        port = req.url.port or 80
        out = await run_in_threadpool(app_window.open_window, s.data_dir, f"http://127.0.0.1:{port}/")
        return J(out, status_code=200 if out["ok"] else 503)

    @handler
    async def app_window_setting(req):
        """The owner turns «only in its own window» on or off (settings.manage)."""
        from ..core import app_window
        ctx = ctx_of(req)
        ctx.require("settings.manage")
        if req.method == "PUT":
            want = bool((await body(req)).get("only"))
            before = app_window.only(s.data_dir)
            app_window.set_only(s.data_dir, want)
            with db.transaction():
                audit.record(db, ctx, "system.app_window", "system", None, before={"only": before}, after={"only": want})
        return J({"only": app_window.only(s.data_dir)})

    async def keyboard_layout(req):
        """POST {"lang": "ar" | "en"}: the input language of the window in front, on the cashier PC itself.
        No session and no database (it must answer while a sale is being written, and the sign-in screen
        may ask too): only this PC's own screen may call it, and it can do nothing but switch the language.
        It never raises. The body is always {"ok": ...} (app/core/keyboard_layout.py); the status is what the
        screen reads (keyboardSwitcher): 200 asked; 503 could not just now (no window in front, refused): it
        asks again on the next field; 501 this device can never switch (not Windows, language not installed,
        not the cashier PC itself): it stops asking; 403 not this program's screen; 400 not "ar" / "en"."""
        from ..core import keyboard_layout
        no = lambda detail, status: J({"ok": False, "reason": "unsupported", "detail": detail}, status_code=status)  # noqa: E731
        try:
            if client_ip(req) not in ("127.0.0.1", "::1", "testclient"):
                return no("not_local", 501)
            try:
                _auth_screen(req, screen_only=True)      # the sign-in screen's own rule, so the two cannot drift
            except Unauthorized:
                return no("not_this_screen", 403)
            try:
                b = json.loads(await req.body() or b"{}")
            except ValueError:
                b = {}
            out = keyboard_layout.switch(b.get("lang") if isinstance(b, dict) else None)
            status = 200 if out.get("ok") else {"not_windows": 501, "not_installed": 501, "bad_lang": 400}.get(out.get("detail"), 503)
            return J(out, status_code=status)
        except Exception:
            return no("error", 503)

    async def index(req):
        return HTMLResponse(_index_html(), headers={"Cache-Control": "no-cache"})

    async def sw(req):
        return FileResponse(WEB_DIR / "sw.js", media_type="text/javascript",
                            headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})

    routes = [
        Route("/api/health", health),
        Route("/api/auth/login", login, methods=["POST"]),
        Route("/api/setup", setup_status),
        Route("/api/system/update", system_update_status),
        Route("/api/system/update", system_update_run, methods=["POST"]),
        Route("/api/system/device-alert", device_alert),
        Route("/api/system/whats-new", whats_new_card, methods=["GET", "POST"]),
        Route("/api/system/data-home", data_home_confirm, methods=["POST"]),
        Route("/api/system/network", system_network, methods=["GET", "PUT"]),
        Route("/api/system/network/windows", network_ask_windows, methods=["POST"]),
        Route("/phone", phone_page),
        Route("/phone/{name}", phone_file),
        Route("/api/system/storage", system_storage),
        Route("/api/system/keyboard-layout", keyboard_layout, methods=["POST"]),
        Route("/api/system/open-window", open_app_window, methods=["POST"]),
        Route("/api/system/app-window", app_window_setting, methods=["GET", "PUT"]),
        Route("/api/setup", setup_create, methods=["POST"]),
        Route("/api/setup/restore", setup_restore, methods=["POST"]),
        Route("/api/auth/logout", logout, methods=["POST"]),
        Route("/api/me", me),
        Route("/api/stock/alert", stock_alert_api),
        Route("/api/reports/stock-check", stock_check_report, methods=["POST"]),
        Route("/api/reports/stock-check/ack", stock_check_ack, methods=["POST"]),
        Route("/api/auth/quick-users", quick_users),
        Route("/api/auth/pin", pin_login, methods=["POST"]),
        Route("/api/me/pin", my_pin, methods=["POST"]),
        Route("/api/me/password", my_password, methods=["POST"]),
        Route("/api/me/prefs", my_prefs, methods=["PUT"]),
        Route("/api/approvers", approvers_list),
        Route("/api/approvals/check", approval_check, methods=["POST"]),
        Route("/api/users", users_list),
        Route("/api/users", users_create, methods=["POST"]),
        Route("/api/users/{id}", users_get),
        Route("/api/users/{id}/{action}", users_action, methods=["POST"]),
        Route("/api/roles/{code}/discount", role_discount, methods=["POST"]),
        Route("/api/notifications", notifications_list),
        Route("/api/notifications/read", notifications_read, methods=["POST"]),
        Route("/api/settings/sales", sales_settings, methods=["GET", "PUT"]),
        Route("/api/settings/ui", ui_settings_api, methods=["GET", "PUT"]),
        Route("/api/settings/staff-ui", staff_ui_api, methods=["GET", "PUT"]),
        Route("/api/settings/rounding", rounding_api, methods=["GET", "PUT"]),
        Route("/api/settings/dispensing-notes", dispensing_notes_api, methods=["GET", "PUT"]),
        Route("/api/sales/{id}/attachments", sale_attach, methods=["POST"]),
        Route("/api/attachments/{id}", attachment_get),
        Route("/api/attachments/{id}/review", attachment_review, methods=["POST"]),
        Route("/api/reports/transfers", transfers_report),
        Route("/api/expense-schedules", exp_sched, methods=["GET", "POST"]),
        Route("/api/expense-schedules/{id}", exp_sched, methods=["POST"]),
        Route("/api/expenses", expenses_list),
        Route("/api/expenses", expenses_add, methods=["POST"]),
        Route("/api/expenses/{id}/decide", expenses_decide, methods=["POST"]),
        Route("/api/reports/profit", profit_report),
        Route("/api/reports/cost-per-lot", cost_per_lot_report),
        Route("/api/settings/cost-per-lot", cost_per_lot_switch, methods=["PUT"]),
        Route("/api/reports/sales", reports_sales),
        Route("/api/reports/stock", reports_stock),
        Route("/api/reports/expiry", reports_expiry),
        Route("/api/reports/expiry/list", reports_expiry_list),
        Route("/api/alerts/expiry", expiry_alert),
        Route("/api/home", home_view),
        Route("/api/feedback", feedback_view, methods=["GET", "POST"]),
        Route("/api/attendance", attendance_me, methods=["GET", "POST"]),
        Route("/api/staff", staff_sheet, methods=["GET", "POST"]),
        Route("/api/backup", backup_status, methods=["GET", "PUT"]),
        Route("/api/backup/run", backup_run, methods=["POST"]),
        Route("/api/backup/local-dir", backup_local_dir, methods=["POST"]),
        Route("/api/backup/inspect", backup_inspect, methods=["POST"]),
        Route("/api/backup/restore", backup_restore, methods=["POST"]),
        Route("/api/backup/restore-result", backup_restore_result, methods=["GET", "POST"]),
        Route("/api/backup/health", backup_health_view),
        Route("/api/health/day", day_health_view),
        Route("/api/search", unified_search),
        Route("/api/items", items_list),
        Route("/api/items", items_create, methods=["POST"]),
        Route("/api/items/{id}", item_get),
        Route("/api/items/{id}", item_update, methods=["PATCH"]),
        Route("/api/items/{id}/card", item_card_get),
        Route("/api/items/{id}/pack-fix", item_pack_preview),
        Route("/api/items/{id}/pack-fix", item_pack_correct, methods=["POST"]),
        Route("/api/reports/item-health", item_health_api),
        Route("/api/items/{id}/merge", item_merge, methods=["GET", "POST"]),
        Route("/api/item-merges/{run}/undo", item_merge, methods=["POST"]),
        Route("/api/item-merges/{run}/bring", item_merge, methods=["POST"]),
        Route("/api/settings/item-merge", item_merge_setting, methods=["GET", "PUT"]),
        Route("/api/item-fixes/spaces", item_names_spaced, methods=["POST"]),
        Route("/api/item-fixes/{fix}/undo", item_fix, methods=["POST"]),
        Route("/api/items/{id}/fix", item_fix, methods=["POST"]),
        Route("/api/reports/distribution", distribution_report),
        Route("/api/reports/distribution.xlsx", distribution_xlsx),
        Route("/api/items/{id}/branch-stock", item_branch_stock),
        Route("/api/items/{id}/movements", item_moves),
        Route("/api/audit", audit_list),
        Route("/api/stock/reasons", stock_reasons),
        Route("/api/items/flags", item_flags, methods=["POST"]),
        Route("/api/items/{id}/alternatives", item_alternatives),
        Route("/api/ingredients", ingredients_list),
        Route("/api/therapeutic-groups", groups_api, methods=["GET", "POST"]),
        Route("/api/therapeutic-groups/{id}", groups_api, methods=["PUT", "DELETE"]),
        Route("/api/pos/quick", pos_quick),
        Route("/api/reports/item-warnings", warnings_rep),
        Route("/api/reports/owner/{kind}", owner_report),
        Route("/api/reports/invoices", invoices_report),
        Route("/api/items/{id}/adjust", item_adjust, methods=["POST"]),
        Route("/api/items/{id}/batches/{batch_id}/expiry", batch_expiry_correct, methods=["POST"]),
        Route("/api/reports/losses", losses_report),
        Route("/api/supplier-returns", supplier_returns_api, methods=["GET", "POST"]),
        Route("/api/supplier-returns/{id}", supplier_returns_api),
        Route("/supplier-return/{id}", supplier_return_page),
        Route("/api/categories/suggest", sections_suggest),
        Route("/api/categories/suggest/apply", sections_apply, methods=["POST"]),
        Route("/api/categories/suggest/undo", sections_undo, methods=["POST"]),
        Route("/api/categories/by-form", sections_by_form, methods=["POST"]),
        Route("/api/categories/shelf-guide", shelf_guide_view),
        Route("/api/contracts", contracts_api, methods=["GET", "POST"]),
        Route("/api/contracts/{id}", contracts_api, methods=["POST"]),
        Route("/api/contracts/{id}/report", contract_report),
        Route("/api/customers/{id}/contract", customer_contract, methods=["POST"]),
        Route("/api/items/{id}/{action}", item_action, methods=["POST"]),
        Route("/api/categories", categories_list),
        Route("/api/categories", categories_save, methods=["POST"]),
        Route("/api/categories/assign", categories_assign, methods=["POST"]),
        Route("/api/categories/{id}", categories_save, methods=["PATCH"]),
        Route("/api/suppliers", suppliers_list),
        Route("/api/suppliers", suppliers_create, methods=["POST"]),
        Route("/api/suppliers/all", suppliers_all),
        Route("/api/suppliers/statements", supplier_statements),
        Route("/api/suppliers/{id}", supplier_account, methods=["GET", "PATCH"]),
        Route("/api/suppliers/{id}/pay", supplier_pay, methods=["POST"]),
        Route("/api/suppliers/{id}/statement", supplier_statement),
        Route("/api/export/xlsx", export_xlsx, methods=["POST"]),
        Route("/api/shortages", shortages_list),
        Route("/api/shortage-book", shortage_book_view, methods=["GET", "POST"]),
        Route("/api/shortage-book/settings", shortage_book_settings),
        Route("/api/shortage-book/switch", shortage_book_switch, methods=["POST"]),
        Route("/api/shortage-book/seen", shortage_book_seen, methods=["POST"]),
        Route("/api/shortage-book/{id}/check", shortage_book_check, methods=["POST"]),
        Route("/api/shortage-book/{id}/convert", shortage_book_convert, methods=["POST"]),
        Route("/api/shortage-book/{id}/conversions/{cid}/mark", shortage_book_mark, methods=["POST"]),
        Route("/api/shortage-book/images/{id}", shortage_book_image),
        Route("/api/staff-messages", staff_messages_view, methods=["GET", "POST"]),
        Route("/api/staff-messages/people", staff_messages_people),
        Route("/api/staff-messages/summary", staff_messages_summary),
        Route("/api/staff-messages/{id}/seen", staff_messages_seen, methods=["POST"]),
        Route("/api/staff-messages/{id}/state", staff_messages_state, methods=["POST"]),
        Route("/api/purchases", purchases_list),
        Route("/api/purchases", purchases_manual, methods=["POST"]),
        Route("/api/purchases/import", purchases_import, methods=["POST"]),
        Route("/api/purchases/{id}", purchase_get),
        Route("/api/purchases/{id}/scan", purchase_scan),
        Route("/api/purchases/{id}/last-discount", purchase_last_discount),
        Route("/api/purchases/{id}", purchase_header, methods=["PATCH"]),
        Route("/api/purchases/{id}/lines", line_add, methods=["POST"]),
        Route("/api/purchases/{id}/lines/{line_id}", line_update, methods=["PATCH"]),
        Route("/api/purchases/{id}/lines/{line_id}", line_delete, methods=["DELETE"]),
        Route("/api/purchases/{id}/lines/{line_id}/new-item", line_new_item, methods=["POST"]),
        Route("/api/purchases/{id}/lines/{line_id}/merge", line_merge, methods=["POST"]),
        Route("/api/purchases/{id}/lines/{line_id}/split", line_split, methods=["POST"]),
        Route("/api/purchases/{id}/acknowledge", purchase_ack, methods=["POST"]),
        Route("/api/purchases/{id}/discount-reading", purchase_discount_reading, methods=["POST"]),
        Route("/api/settings/purchase-price", purchase_price_default, methods=["GET", "PUT"]),
        Route("/api/settings/purchase-entry", purchase_entry_settings, methods=["GET", "PUT"]),
        Route("/api/purchases/{id}/vat", purchase_vat, methods=["GET", "POST"]),
        Route("/api/purchases/{id}/vat/undo", purchase_vat_undo, methods=["POST"]),
        Route("/api/settings/purchase-vat", purchase_vat_setting, methods=["GET", "PUT"]),
        Route("/api/settings/stock-price", stock_price_settings, methods=["GET", "PUT"]),
        Route("/api/settings/discount-ceiling", discount_ceiling_setting, methods=["GET", "PUT"]),
        Route("/api/settings/month-only-expiry", month_only_expiry_setting, methods=["GET", "PUT"]),
        Route("/api/purchases/{id}/approve", purchase_approve, methods=["GET", "POST"]),
        Route("/api/purchases/{id}/cancel", purchase_cancel, methods=["POST"]),
        Route("/api/files/{id}", file_get),
        Route("/api/imports", import_analyze, methods=["POST"]),
        Route("/api/imports/templates/{kind}.xlsx", import_template),
        Route("/api/imports/jobs/{id}", import_job),
        Route("/api/imports/{id}", import_get),
        Route("/api/imports/{id}/decide", import_decide, methods=["POST"]),
        Route("/api/imports/{id}/apply", import_apply, methods=["POST"]),
        Route("/api/imports/{id}/discard", import_discard, methods=["POST"]),
        Route("/api/export/items.xlsx", export_items),
        Route("/api/safety/check", safety_check, methods=["POST"]),
        Route("/api/items/{id}/ingredients", safety_ingredients, methods=["PUT"]),
        Route("/api/safety/rules", safety_rules_list),
        Route("/api/safety/rules", safety_rule_create, methods=["POST"]),
        Route("/api/safety/rules/{id}/approve", safety_rule_approve, methods=["POST"]),
        Route("/api/safety/rules/{id}/disable", safety_rule_disable, methods=["POST"]),
        Route("/api/safety/sources", safety_source_add, methods=["POST"]),
        Route("/api/procurement/suggestions", proc_suggest),
        Route("/api/procurement/suggestions.xlsx", proc_suggest_xlsx),
        Route("/api/procurement/orders/{id}/line/receipt", proc_order_receipt, methods=["POST"]),
        Route("/api/procurement/health", proc_health),
        Route("/api/procurement/plan", proc_plan),
        Route("/api/procurement/plan.xlsx", proc_plan_xlsx, methods=["POST"]),
        Route("/api/procurement/orders", proc_orders, methods=["GET", "POST"]),
        Route("/api/procurement/draft", proc_draft, methods=["GET", "PUT"]),
        Route("/api/procurement/draft/approve", proc_draft_approve, methods=["POST"]),
        Route("/api/procurement/orders/{id}/line", proc_order_line, methods=["POST"]),
        Route("/api/procurement/supplier-name", proc_supplier_name, methods=["POST"]),
        Route("/api/procurement/message", proc_message, methods=["POST"]),
        Route("/api/procurement/suppliers/{id}", proc_supplier_costs),
        Route("/api/procurement/offer", proc_offer, methods=["POST"]),
        Route("/api/procurement/keep-box", proc_keep_box, methods=["POST"]),
        Route("/api/procurement/sold-out", proc_sold_out, methods=["POST"]),
        Route("/api/procurement/clearance", clearance_offer),
        Route("/api/procurement/clearance/price", clearance_price, methods=["POST"]),
        Route("/api/procurement/clearance.xlsx", clearance_xlsx, methods=["POST"]),
        Route("/api/procurement/lists", suplist_all, methods=["GET", "POST"]),
        Route("/api/procurement/lists/read", suplist_read, methods=["POST"]),
        Route("/api/procurement/lists/switch", suplist_switch, methods=["POST"]),
        Route("/api/procurement/lists/compare", suplist_compare),
        Route("/api/procurement/lists/{id}/lines", suplist_lines),
        Route("/api/procurement/lists/{id}/lines/{line_id}", suplist_decide, methods=["POST"]),
        Route("/api/procurement/lists/{id}/match", suplist_match, methods=["POST"]),
        Route("/api/procurement/lists/{id}/remove", suplist_remove, methods=["POST"]),
        Route("/api/procurement/consumption", proc_consumption, methods=["POST"]),
        Route("/api/reports/deadstock", deadstock_program),
        Route("/api/procurement/deadstock", proc_deadstock, methods=["POST"]),
        Route("/api/procurement/order-cost", proc_order_cost, methods=["POST"]),
        Route("/api/sales/change-fill", sales_change_fill),
        Route("/api/sales", sales_create, methods=["POST"]),
        Route("/api/sales", sales_list),
        Route("/api/sales/summary", sales_summary),
        Route("/api/sales/drafts", sales_drafts),
        Route("/api/deliveries", deliveries_open),
        Route("/api/payment-channels", channels_list),
        Route("/api/payment-channels", channels_save, methods=["POST"]),
        Route("/api/payment-channels/{id}", channels_save, methods=["PATCH"]),
        Route("/api/sales/{id}", sales_details, methods=["PATCH"]),
        Route("/api/sales/{id}/discard", sales_discard, methods=["POST"]),
        Route("/api/sales/{id}/delivery", sales_delivery, methods=["POST"]),
        Route("/api/sales/{id}/delivery/to-credit", sales_delivery_to_credit, methods=["POST"]),
        Route("/api/sales/{id}/lines/{line_id}", sales_update_line, methods=["PATCH"]),
        Route("/api/sales/{id}/lines/{line_id}/lots", sales_line_lots),
        Route("/api/sales/{id}/invoice-discount", sales_invoice_discount, methods=["PUT"]),
        Route("/api/sales/{id}", sales_get),
        Route("/api/sales/{id}/lines", sales_add_line, methods=["POST"]),
        Route("/api/sales/{id}/lines/{line_id}", sales_remove_line, methods=["DELETE"]),
        Route("/api/sales/{id}/check", sales_check, methods=["POST"]),
        Route("/api/sales/{id}/complete", sales_complete, methods=["POST"]),
        Route("/api/sales/{id}/devices", sales_devices),
        Route("/api/sales/{id}/return", sales_return, methods=["POST"]),
        Route("/api/sales/{id}/exchange", sales_exchange, methods=["POST"]),
        Route("/api/returns/find", returns_find),
        Route("/api/sales/{id}/void", sales_void, methods=["POST"]),
        Route("/api/estock/move", estock_move_status),
        Route("/api/estock/move", estock_move_start, methods=["POST"]),
        Route("/api/estock/available", estock_available),
        Route("/api/estock/invoices", estock_invoices),
        Route("/api/estock/period", estock_period),
        Route("/api/estock/invoices/{kind}/{id}", estock_invoice),
        Route("/api/estock/pack-review", move_pack_review),
        Route("/api/estock/pack-review/{id}", move_apply_pack_review, methods=["POST"]),
        Route("/api/estock/customer-name-review", move_customer_name_review),
        Route("/api/estock/customer-name-review/{id}", move_apply_customer_name, methods=["POST"]),
        Route("/api/estock/customers/{id}/items", estock_customer_items),
        Route("/api/estock/items/{id}/history", estock_item_history),
        Route("/api/estock/statement/{kind}/{id}", estock_statement),
        Route("/api/estock/sales/{id}/return-lines", estock_return_lines),
        Route("/api/estock/sales/{id}/return", estock_return, methods=["POST"]),
        Route("/api/customers", customers_list),
        Route("/api/customers", customers_create, methods=["POST"]),
        Route("/api/customers/{id}/payments", customers_pay, methods=["POST"]),
        Route("/api/customers/all", customers_all),
        Route("/api/customers/phone-doubles", customers_phone_doubles),
        Route("/api/customers/{id}", customer_profile, methods=["GET", "PATCH"]),
        Route("/api/customers/{id}/refills", customer_refill, methods=["POST"]),
        Route("/api/customers/{id}/usual", customer_usual),
        Route("/receipt/{id}", receipt),
        Route("/return-receipt/{id}", return_receipt),
        Route("/labels", labels_page),
        Route("/labels/page.css", labels_css),
        Route("/api/settings/receipt", receipt_settings, methods=["GET", "PUT"]),
        Route("/api/settings/receipt/logo", receipt_logo),
        Route("/api/print/receipt/{id}", print_receipt, methods=["POST"]),
        Route("/api/print/return-receipt/{id}", print_return_receipt, methods=["POST"]),
        Route("/api/print/shift-report/{id}", print_shift_report, methods=["POST"]),
        Route("/api/print/shift-slip/{id}", print_shift_slip, methods=["POST"]),
        Route("/api/print/supplier-return/{id}", print_supplier_return, methods=["POST"]),
        Route("/api/print/drawer", print_drawer, methods=["POST"]),
        Route("/api/print/printers", print_printers),
        Route("/api/print/test", print_test, methods=["POST"]),
        Route("/api/print/labels", print_labels_api, methods=["POST"]),
        Route("/api/print/label-preview", label_preview, methods=["POST"]),
        Route("/api/print/label-test", print_label_test, methods=["POST"]),
        Route("/api/settings/device-restore/sources", device_restore_sources),
        Route("/api/settings/device-restore/preview", device_restore_preview, methods=["POST"]),
        Route("/api/settings/device-restore/apply", device_restore_apply, methods=["POST"]),
        Route("/api/print/label-calibrate", print_label_calibrate, methods=["POST"]),
        Route("/api/settings/registers", register_settings, methods=["GET", "POST"]),
        Route("/api/settings/registers/bind", register_bind, methods=["POST"]),
        Route("/api/settings/registers/{id}", register_update, methods=["PATCH"]),
        Route("/api/cash/open", cash_open, methods=["POST"]),
        Route("/api/cash/current", cash_current),
        Route("/api/cash/movements", cash_move, methods=["POST"]),
        Route("/api/cash/close", cash_close, methods=["POST"]),
        Route("/api/cash/shifts", cash_shifts),
        Route("/api/system/slow-requests", slow_requests),
        Route("/api/system/tls/root-ca", tls_root_ca),
        Route("/api/reports/day-review", day_review_api),
        Route("/api/reports/hikma-claim", hikma_claim_api),
        Route("/api/reports/hikma-claim/issue", hikma_claim_issue_api, methods=["POST"]),
        Route("/api/reports/hikma-claim/issued", hikma_claim_issued_api),
        Route("/api/settings/hikma-claim", hikma_settings_api, methods=["GET", "PUT"]),
        Route("/api/settings/hikma-claim/counter-line", hikma_counter_line_api, methods=["GET", "PUT"]),
        Route("/api/settings/hospital-store", hospital_store_settings_api, methods=["GET", "PUT"]),
        Route("/api/expired-returns", expired_returns_api, methods=["GET", "POST", "PUT"]),
        Route("/api/expired-returns/{id}/undo", expired_returns_undo, methods=["POST"]),
        Route("/api/expired-requests", expired_request_api, methods=["POST"]),
        Route("/api/expired-requests/{id}/{action}", expired_request_api, methods=["POST"]),
        Route("/expired-request/{id}", expired_request_page),
        Route("/expired-register", expired_register_page),
        Route("/early-request", early_request_page),
        Route("/api/settings/expired-bulk-zero", expired_bulk_settings_api, methods=["GET", "PUT"]),
        Route("/api/stock/expired-bulk-zero", expired_bulk_api, methods=["GET", "POST"]),
        Route("/api/stock/expired-bulk-zero/preview", expired_bulk_preview_api, methods=["POST"]),
        Route("/api/hospital-store/stock", hospital_store_stock_api),
        Route("/api/hospital-store/opening", hospital_store_opening_api, methods=["POST"]),
        Route("/api/hospital-store/import", hospital_store_import_api, methods=["POST"]),
        Route("/api/cash/shifts/{id}", cash_report),
        Route("/api/cash/shifts/{id}/owner-summary", shift_owner_summary),
        Route("/api/cash/shifts/{id}/hunt", cash_hunt),
        Route("/api/cash/float-target", cash_float_target, methods=["GET", "POST"]),
        Route("/api/cash/float-preview", cash_float_preview, methods=["POST"]),
        Route("/api/cash/change-count", cash_change_count, methods=["GET", "POST"]),
        Route("/api/cash/change-count/days", cash_change_count_days, methods=["POST"]),
        Route("/api/money/accounts", money_accounts_view, methods=["GET", "POST"]),
        Route("/api/money/accounts/{id}", money_account_one, methods=["GET", "PATCH"]),
        Route("/api/money/accounts/{id}/statement", money_statement_view),
        Route("/api/money/accounts/{id}/count", money_count_view, methods=["POST"]),
        Route("/api/money/accounts/{id}/adjust", money_adjust_view, methods=["POST"]),
        Route("/api/money/movements", money_movements_view),
        Route("/api/money/summary", money_summary_view),
        Route("/api/money/transfer", money_transfer_view, methods=["POST"]),
        Route("/api/money/owner", money_owner_view, methods=["POST"]),
        Route("/api/money/routes", money_routes_view, methods=["GET", "PUT"]),
        Route("/api/reconcile/parties", reconcile_parties_view),
        Route("/api/reconcile", reconcile_record_view, methods=["POST"]),
        Route("/api/reconcile/{party}/{id}", reconcile_history_view),
        Route("/api/opening-balances/{kind}", opening_corrections_view),
        Route("/api/opening-balances/{kind}/{id}", opening_correct_view, methods=["GET", "POST"]),
        Route("/shift-report/{id}", shift_report_page),
        Route("/shift-slip/{id}", shift_slip_page),
        Route("/api/counts", counts_list),
        Route("/api/counts/daily-pick", counts_daily_pick),
        Route("/api/counts", counts_create, methods=["POST"]),
        Route("/api/counts/{id}/entries", counts_entry, methods=["POST"]),
        Route("/api/counts/{id}/lines/batch", counts_line_batch, methods=["POST"]),
        Route("/api/counts/{id}/variances", counts_variances),
        Route("/api/counts/{id}/precheck", counts_precheck, methods=["POST"]),
        Route("/api/counts/{id}/items", counts_items),
        Route("/api/counts/{id}/next", counts_next),
        Route("/api/counts/{id}/approve", counts_approve, methods=["POST"]),
        Route("/api/counts/{id}/cancel", counts_cancel, methods=["POST"]),
        Route("/api/recalls/extract", recall_extract, methods=["POST"]),
        Route("/api/recalls", recall_add, methods=["POST"]),
        Route("/api/recalls/alerts", recall_alerts),
        Route("/api/recalls/alerts/{id}", recall_decide, methods=["POST"]),
        Route("/sw.js", sw),
        Route("/", index),
        Mount("/static", StaticFiles(directory=WEB_DIR), name="static"),
    ]
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def lifespan(_app):
        from ..core.daily import DailyChecks
        daily = DailyChecks(db)
        refusals = login_attempts.RefusalFlusher(db)
        if auto_backup:
            autob.start()
            daily.start()
            refusals.start()
            from ..catalog import matching
            threading.Thread(target=matching.prewarm, args=(db,), daemon=True, name="catalog-search").start()
            # #202: stock integrity check on every start, in the background so the screens open at once
            from ..inventory import integrity
            threading.Thread(target=integrity.check_all, args=(db, "startup"), daemon=True,
                             name="stock-integrity").start()
        try:
            yield
        finally:
            if auto_backup:
                daily.stop()
                refusals.stop()
                await run_in_threadpool(autob.stop)

    from .hostcheck import HostAllowlist
    from ..core.smart_update import InFlight
    own_name = phone_link.local_name()            # the PC's own name on the shop network, where Windows answers for it
    stack = [Middleware(HostAllowlist, extra_hosts=s.allowed_hosts, lan_hosts=(own_name,) if own_name else ())]
    if mobile_https is not None:
        stack.append(Middleware(MobileHttpsRedirect, mobile=mobile_https, link=phone))
    stack += [Middleware(SecurityHeaders), Middleware(InFlight)]
    app = Starlette(routes=routes, middleware=stack, lifespan=lifespan)
    app.state.mobile_https = mobile_https
    app.state.db = db
    app.state.autobackup = autob
    return app
