"""The approval box (the owner's or a manager's PIN typed on someone else's screen): what it lends, how many wrong
PINs it takes, who it offers and who the discount refusal names.

1. Settings, people, staff rights and payroll are opened by signing in with a password, never by a PIN in the box:
   the server answers 403 with that sentence and hands no challenge, so the screen shows the sentence and no box. The
   owner's own decision on a money action (an amount over the manager's limit, money from outside the accounts) stays
   his PIN on the manager's screen, and lends none of his rights.
2. After 20 wrong PINs typed for one approver in the pharmacy's day, the box stays closed for him until he signs in
   with his password. Kept in the audit log, so a restart changes nothing. His account and his sign-in are never
   locked (owner decision 02/12), and nobody else's approval is touched.
3. The box offers only who really holds what is asked, and says so when that is the owner alone.
4. The discount refusal names only who can really approve the rate.

Synthetic data only."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from unittest import mock

from starlette.testclient import TestClient

from app.api.app import COOKIE, RateLimiter, create_app
from app.core import accounts, approvals, notify, people
from app.core.clock import local_day_bounds, local_today
from app.core.errors import DomainError, Forbidden, Unauthorized
from app.core.messages import translate
from app.core.permissions import PASSWORD_SESSION_PERMISSIONS
from app.db import new_id
from app.finance import expenses, money
from app.purchasing.service import Purchasing
from tests.helpers import needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase, H, approval_headers
from tests.test_cashier_acceptance import Base

PW = "Staff-Pass-2026"
OWNER_PIN, MANAGER_PIN = "573914", "482917"
ENGLISH = (Path(__file__).resolve().parents[1] / "app" / "web" / "i18n-en.js").read_text(encoding="utf-8")


class BoxCase(APICase):
    """An owner and a manager with a PIN, and an assistant signed in with his password."""

    def setUp(self):
        super().setUp()
        approvals.clear()
        self.owner = self.ctx.user_id
        people.set_pin(self.db, self.ctx, self.owner, OWNER_PIN)
        self.mgr = people.add_user(self.db, self.ctx, username="mgr", full_name="مدير تجربة", password=PW,
                                   role_code="manager", pin=MANAGER_PIN)
        self.asst_id = people.add_user(self.db, self.ctx, username="asst", full_name="مساعد تجربة", password=PW,
                                       role_code="assistant")
        self.a = TestClient(self.app)
        self.http_login("asst", PW, client=self.a)

    def count(self, sql, *params):
        return self.db.one(f"SELECT count(*) n FROM {sql}", params)["n"]

    def no_pin(self, who):
        with self.db.transaction():
            self.db.execute("UPDATE users SET pin_hash=NULL WHERE id=?", (who,))


# ------------------------------------------------------------------ 1. what a PIN never lends
class TestPasswordRightsAreNeverLent(BoxCase):
    def asks(self):
        return (("settings.manage", "PUT", "/api/settings/sales", {"return_window_days": 30}),
                ("settings.manage", "PUT", "/api/backup", {"keep_last": 3}),
                ("users.manage", "POST", "/api/users", {"username": "new1", "full_name": "شخص جديد", "password": PW,
                                                        "role": "manager"}),
                ("users.permissions", "POST", f"/api/users/{self.asst_id}/permission",
                 {"permission": "costs.read", "mode": "grant"}),
                ("payroll.manage", "GET", "/api/staff", None))

    def send(self, method, path, body, **headers):
        if method == "GET":
            return self.a.get(path, headers={**H, **headers})
        return self.a.request(method, path, json=body, headers={**H, "Idempotency-Key": "ask-1", **headers})

    def test_the_refusal_says_to_sign_in_with_the_password_and_offers_no_box(self):
        self.assertEqual({a[0] for a in self.asks()}, set(PASSWORD_SESSION_PERMISSIONS))     # each of the four
        for perm, method, path, body in self.asks():
            with self.subTest(path=path):
                r = self.send(method, path, body)
                self.assertEqual(r.status_code, 403, r.text)
                error = r.json()["error"]
                self.assertEqual((error["code"], error["details"]["permission"]), ("password_sign_in_required", perm))
                self.assertIn("سجّل الدخول بكلمة المرور", error["message"])
                self.assertNotIn("challenge", error["details"])          # no challenge: the screen has no box to open
                english = self.send(method, path, body, **{"X-UI-Lang": "en"}).json()["error"]["message"]
                self.assertIn("sign in with the password", english)

    def test_the_right_pin_of_the_owner_opens_none_of_them(self):
        session = self.a.cookies.get(COOKIE)
        asst = accounts.resolve_session(self.db, session)
        users = self.count("users")
        for perm, method, path, body in self.asks():
            with self.subTest(path=path):
                intent = None if method == "GET" else approvals.Intent("ask-1", "made-by-the-test")
                challenge = approvals.challenge(asst, session, f"{method} {path}", perm, intent)
                right, wrong = (self.a.post(
                    "/api/approvals/check", headers={**H, "X-Approver": self.owner, "X-Approver-Pin": pin},
                    json={"permission": perm, "path": path, "method": method, "challenge": challenge})
                    for pin in (OWNER_PIN, "999888"))
                self.assertEqual(right.status_code, 403, right.text)
                self.assertEqual(right.json()["error"]["code"], "password_sign_in_required")
                self.assertNotIn("token", right.text)
                self.assertEqual(right.json(), wrong.json())              # the PIN is not even looked at
                self.assertEqual(self.send(method, path, body).status_code, 403)
        self.assertEqual(self.count("audit_log WHERE action='auth.pin_failed'"), 0)
        self.assertEqual(self.count("users"), users)
        self.assertEqual(self.count("memberships WHERE user_id=? AND perm_grants<>'[]'", self.asst_id), 0)
        self.assertEqual(self.count("org_settings WHERE key='return_window_days'"), 0)

    def test_an_approval_already_in_hand_opens_none_of_them(self):
        session = self.a.cookies.get(COOKIE)
        asst = accounts.resolve_session(self.db, session)
        challenge = approvals.challenge(asst, session, "GET /api/staff", "payroll.manage", None)
        token, _ = approvals.issue(asst, session, self.owner, "GET /api/staff", "payroll.manage", challenge_token=challenge)
        r = self.a.get("/api/staff", headers={**H, "X-Approval": token})
        self.assertEqual(r.status_code, 403, r.text)
        self.assertEqual(r.json()["error"]["code"], "approver_invalid")


class TestTheOwnersMoneyDecision(BoxCase):
    """An amount over the manager's limit, or money from outside the accounts, is the owner's to decide. The refusal
    used to ask for his «people» right as a stand-in for «the owner»; that right is never lent now, so the box asks for
    the decision itself, and it works exactly as before."""

    def setUp(self):
        super().setUp()
        self.m = TestClient(self.app)
        self.http_login("mgr", PW, client=self.m)

    def test_his_pin_on_the_managers_screen_still_approves_a_large_expense(self):
        category = expenses.categories(self.db, self.ctx)[0]["id"]
        spent = expenses.record(self.db, self.login("asst", PW), category_id=category, paid_from="outside",
                                amount=expenses.MANAGER_LIMIT_DEFAULT + 100, note="من جيب المساعد")
        self.assertEqual(spent["status"], "pending")
        path, body = f"/api/expenses/{spent['id']}/decide", {"approve": True}
        refused = self.m.post(path, json=body, headers={**H, "Idempotency-Key": "decide-1"}).json()["error"]
        self.assertEqual((refused["code"], refused["details"]["permission"]), ("approval_required", "owner"))
        other = people.add_user(self.db, self.ctx, username="mgr2", full_name="مدير آخر", password=PW,
                                role_code="manager", pin="615243")
        by_manager = approval_headers(self.m, other, "615243", "owner", path, "POST", payload=body, key="decide-1")
        self.assertNotIn("X-Approval", by_manager)                        # a manager's PIN is not the owner's
        by_owner = approval_headers(self.m, self.owner, OWNER_PIN, "owner", path, "POST", payload=body, key="decide-1")
        r = self.m.post(path, json=body, headers=by_owner)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual((r.json()["status"], r.json()["decided_by"]), ("approved", self.owner))

    def test_it_lends_the_decision_and_none_of_his_rights(self):
        session, action = self.m.cookies.get(COOKIE), "POST /api/expenses/x/decide"
        mgr, intent = accounts.resolve_session(self.db, session), approvals.Intent("k", "f")

        def approved_by(who):
            challenge = approvals.challenge(mgr, session, action, "owner", intent)
            token, _ = approvals.issue(mgr, session, who, action, "owner", challenge_token=challenge)
            return approvals.apply(mgr, session, token, action, lambda w: accounts.effective_access(
                self.db, self.ctx.org_id, w), intent=intent)[0]
        lent = approved_by(self.owner)
        self.assertTrue(money.is_owner(lent))
        self.assertFalse(money.is_owner(mgr))
        self.assertEqual((lent.is_owner, lent.approver_permissions), (False, frozenset({"owner"})))
        with self.assertRaises(Forbidden):
            approved_by(self.mgr)
        self.assertFalse(approvals.eligible(replace(mgr, auth_method="pin"), "owner"))    # as before: password sessions


# ------------------------------------------------------------------ 2. twenty wrong PINs
class Clock:
    """One clock for the per-minute budget, the sessions and the day the wrong PINs are counted in. It starts at the
    pharmacy's noon, so a run near midnight counts one day like any other."""

    def __init__(self, case):
        self.now = accounts.parse_iso(local_day_bounds(local_today())[0]) + timedelta(hours=12)
        for patch in (mock.patch.object(RateLimiter, "_now", lambda _: self.now.timestamp()),
                      mock.patch.object(accounts, "utcnow", lambda: self.now)):
            patch.start()
            case.addCleanup(patch.stop)

    def minutes(self, n):
        self.now += timedelta(minutes=n)


class TestTwentyWrongPins(BoxCase):
    def setUp(self):
        super().setUp()
        self.clock = Clock(self)
        self.http_login("asst", PW, client=self.a)                       # his session belongs to this clock too

    def pin(self, who, pin, client=None, **headers):
        return (client or self.a).post("/api/approvals/check", json={"permission": "audit.read"},
                                       headers={**H, "X-Approver": who, "X-Approver-Pin": pin, **headers})

    def wrong(self, n, who):
        """n wrong PINs for one approver, ten a minute (inside the per-minute budget); returns the answers' codes."""
        codes = []
        for i in range(n):
            if i % 10 == 0:
                self.clock.minutes(1.1)
            codes.append(self.pin(who, f"{100100 + i}").status_code)
        self.clock.minutes(1.1)
        return codes

    def test_try_twenty_one_on_the_next_minute_is_refused_and_does_not_say_which_pin_was_right(self):
        self.assertEqual(self.wrong(20, self.mgr), [401] * 20)
        wrong, right = self.pin(self.mgr, "123987"), self.pin(self.mgr, MANAGER_PIN)
        self.assertEqual((wrong.status_code, right.status_code), (429, 429), right.text)
        self.assertEqual(wrong.json(), right.json())
        self.assertIn("يسجّل الدخول بكلمة المرور", right.json()["error"]["message"])
        self.assertIn("signs in with his password",
                      self.pin(self.mgr, MANAGER_PIN, **{"X-UI-Lang": "en"}).json()["error"]["message"])
        self.assertEqual(self.count("audit_log WHERE action='auth.pin_failed'"), 20)      # the rest were not checked

    def test_the_message_is_the_same_in_the_minute_it_closes(self):
        for i in range(20):                                     # the whole per-minute budget: «انتظر دقيقة» would be wrong
            self.assertEqual(self.pin(self.mgr, f"{200200 + i}").status_code, 401)
        self.assertIn("يسجّل الدخول بكلمة المرور", self.pin(self.mgr, MANAGER_PIN).json()["error"]["message"])

    def test_a_restart_and_a_new_day_leave_it_closed(self):
        self.wrong(20, self.mgr)
        restarted = TestClient(create_app(self.db, self.s, Purchasing(self.db, self.s)))
        self.http_login("asst", PW, client=restarted)
        self.assertEqual(self.pin(self.mgr, MANAGER_PIN, restarted).status_code, 429)
        self.clock.minutes(3 * 24 * 60)
        self.http_login("asst", PW, client=restarted)
        self.assertEqual(self.pin(self.mgr, MANAGER_PIN, restarted).status_code, 429)

    def test_only_his_own_password_sign_in_opens_it_and_the_twenty_start_again(self):
        self.wrong(20, self.mgr)
        self.http_login("asst", PW, client=TestClient(self.app))                          # somebody else's sign-in
        r = TestClient(self.app).post("/api/auth/login", json={"username": "mgr", "password": "Wrong-Pass-2026"}, headers=H)
        self.assertEqual(r.status_code, 401)                                                # a wrong password
        self.assertEqual(self.pin(self.mgr, MANAGER_PIN).status_code, 429)
        self.http_login("mgr", PW, client=TestClient(self.app))                           # his account was never locked
        ok = self.pin(self.mgr, MANAGER_PIN)
        self.assertEqual((ok.status_code, ok.json().get("ok")), (200, True), ok.text)
        self.assertEqual(self.wrong(19, self.mgr), [401] * 19)
        self.assertEqual(self.pin(self.mgr, MANAGER_PIN).status_code, 200)
        self.assertEqual(self.wrong(1, self.mgr), [401])
        self.assertEqual(self.pin(self.mgr, MANAGER_PIN).status_code, 429)

    def test_the_other_approvers_are_not_affected(self):
        self.wrong(20, self.mgr)
        self.assertEqual(self.pin(self.mgr, MANAGER_PIN).status_code, 429)
        self.assertEqual(self.pin(self.owner, OWNER_PIN).json().get("ok"), True)

    def test_the_quick_pin_sign_in_is_neither_locked_nor_counted(self):
        self.wrong(20, self.mgr)
        self.assertEqual(self.pin(self.mgr, MANAGER_PIN).status_code, 429)
        people.set_role(self.db, self.ctx, self.mgr, "pharmacist")                         # a role that signs in by PIN
        for i in range(25):
            with self.assertRaises(Unauthorized):
                people.pin_login(self.db, self.ctx.org_id, self.mgr, f"{300300 + i}")
        self.assertTrue(people.pin_login(self.db, self.ctx.org_id, self.mgr, MANAGER_PIN)["token"])
        # a pharmacist's own wrong sign-ins are not wrong approvals when he becomes a manager
        ph = people.add_user(self.db, self.ctx, username="pharm", full_name="صيدلي تجربة", password=PW,
                             role_code="pharmacist", pin="246813")
        for i in range(25):
            with self.assertRaises(Unauthorized):
                people.pin_login(self.db, self.ctx.org_id, ph, f"{300300 + i}")
        people.set_role(self.db, self.ctx, ph, "manager")
        self.assertEqual(self.wrong(1, ph), [401])
        self.assertEqual(self.pin(ph, "246813").json().get("ok"), True)

    def test_one_notice_when_it_closes_and_the_log_says_where_the_pins_were_typed(self):
        self.wrong(20, self.mgr)
        for _ in range(3):
            self.pin(self.mgr, MANAGER_PIN)                                                 # refused tries add nothing
        for reader in (self.ctx, self.login("mgr", PW)):                                     # the owner and the managers
            seen = [n for n in notify.listing(self.db, reader)["items"] if n["kind"] == "approval_closed"]
            self.assertEqual(len(seen), 1)
            self.assertIn("20", seen[0]["title"])
            self.assertIn("مدير تجربة", seen[0]["body"])
            self.assertEqual(seen[0]["actor"], "مساعد تجربة")                               # on whose screen
        for text in (seen[0]["title"], seen[0]["body"].removeprefix("مدير تجربة: ")):        # the English screen's keys
            self.assertIn(f'"{text}": "', ENGLISH)
        def rows(action):                                                   # whose PIN, on whose screen, where
            return [tuple(r) for r in self.db.all("SELECT entity_id, user_id, org_id, after_json FROM audit_log"
                                                  " WHERE action=?", (action,))]
        one = (self.mgr, self.asst_id, self.ctx.org_id, '{"username": "mgr"}')
        self.assertEqual((rows("auth.approval_closed"), rows("auth.pin_failed")), ([one], [one] * 20))

    def test_the_day_is_the_pharmacys_own(self):
        asst = self.login("asst", PW)

        def wrong(n):
            for i in range(n):
                with self.assertRaises(Unauthorized):
                    accounts.with_approval(self.db, asst, self.mgr, f"{400400 + i}")
        midnight = accounts.parse_iso(local_day_bounds(local_today() + timedelta(days=2))[1])
        self.clock.now = midnight - timedelta(minutes=30)
        wrong(19)
        self.clock.now = midnight + timedelta(minutes=30)                                  # another day in Cairo
        wrong(19)
        self.assertTrue(accounts.with_approval(self.db, asst, self.mgr, MANAGER_PIN).approver_id)
        wrong(1)
        with self.assertRaises(DomainError) as e:
            accounts.with_approval(self.db, asst, self.mgr, MANAGER_PIN)
        self.assertEqual(e.exception.code, "rate_limited")

    def test_parallel_tries_stop_at_twenty_too(self):
        asst = self.login("asst", PW)

        def one(i):
            try:
                accounts.with_approval(self.db, asst, self.mgr, f"{500500 + i}")
            except DomainError as e:
                return e.code
        with ThreadPoolExecutor(12) as pool:
            codes = list(pool.map(one, range(36)))
        self.assertEqual((codes.count("invalid_pin"), codes.count("rate_limited")), (20, 16), codes)

    def test_the_count_and_the_closed_box_belong_to_one_pharmacy(self):
        _, other = self.second_tenant()
        role = self.db.one("SELECT id FROM roles WHERE org_id=? AND code='manager'", (other.org_id,))["id"]
        with self.db.transaction():
            self.db.execute("INSERT INTO memberships (id, user_id, org_id, role_id) VALUES (?,?,?,?)",
                            (new_id(), self.mgr, other.org_id, role))
        self.wrong(20, self.mgr)
        self.assertEqual(self.pin(self.mgr, MANAGER_PIN).status_code, 429)
        self.assertEqual(accounts.with_approval(self.db, other, self.mgr, MANAGER_PIN).approver_id, self.mgr)
        accounts.login(self.db, "mgr", PW, org_id=other.org_id)                            # signs in there, not here
        self.assertEqual(self.pin(self.mgr, MANAGER_PIN).status_code, 429)


# ------------------------------------------------------------------ 3. who the box offers
class TestWhoIsOffered(BoxCase):
    def offered(self, client=None, **asked):
        query = "&".join(f"{k}={v}" for k, v in asked.items())
        r = (client or self.a).get(f"/api/approvers?{query}", headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        return [a["id"] for a in r.json()["approvers"]], r.json()["owner_only"]

    def test_approvers_offered_hold_the_permission(self):
        for perm in ("sales.void", "sales.return_others", "sales.return_late", "audit.read", "customers.manage"):
            with self.subTest(perm=perm):
                offered = people.approvers(self.db, self.login("asst", PW), permission=perm)
                holders = [a for a in people.approvers(self.db, self.ctx, include_self=True)
                           if perm in accounts.effective_access(self.db, self.ctx.org_id, a["id"])["permissions"]]
                self.assertEqual([a["id"] for a in offered], [a["id"] for a in holders])
        self.assertEqual(self.offered(permission="sales.void"), ([self.owner], True))
        self.assertEqual(self.offered(permission="audit.read"), ([self.owner, self.mgr], False))

    def test_a_persons_own_exceptions_count(self):
        people.set_exception(self.db, self.ctx, self.mgr, "sales.void", "grant")
        people.set_exception(self.db, self.ctx, self.mgr, "audit.read", "deny")
        self.assertEqual(self.offered(permission="sales.void"), ([self.owner, self.mgr], False))
        self.assertEqual(self.offered(permission="audit.read"), ([self.owner], True))

    def test_a_discount_offers_only_a_limit_that_covers_it(self):
        self.assertEqual(self.offered(permission="discount", discount_bp=500), ([self.owner], True))
        people.set_discount(self.db, self.ctx, self.mgr, 1500)
        self.assertEqual(self.offered(permission="discount", discount_bp=1500), ([self.owner, self.mgr], False))
        self.assertEqual(self.offered(permission="discount", discount_bp=1501), ([self.owner], True))

    def test_a_manager_who_holds_it_but_has_no_pin_is_not_called_the_owner_alone(self):
        self.no_pin(self.mgr)
        self.assertEqual(self.offered(permission="audit.read"), ([self.owner], False))
        people.set_active(self.db, self.ctx, self.mgr, False)
        self.assertEqual(self.offered(permission="audit.read"), ([self.owner], True))

    def test_the_owners_decision_and_the_password_rights(self):
        self.assertEqual(self.offered(permission="owner"), ([self.owner], True))
        for perm in PASSWORD_SESSION_PERMISSIONS:
            self.assertEqual(self.offered(permission=perm), ([], False), perm)            # nobody's PIN opens these

    def test_the_courier_cash_box_offers_who_may_close(self):
        # its two boxes send no question: the list follows the refusal this session was just given
        people.set_exception(self.db, self.ctx, self.mgr, "cash.close", "deny")
        session = self.a.cookies.get(COOKIE)
        approvals.challenge(accounts.resolve_session(self.db, session), session, "POST /api/cash/close", "cash.close",
                            approvals.Intent("k", "f"))
        self.assertEqual(self.offered(), ([self.owner], True))


# ------------------------------------------------------------------ 4. who the discount refusal names
class TestDiscountRefusalNames(Base):
    def setUp(self):
        super().setUp()
        self.cd.open(self.ctx, 0)
        people.set_pin(self.db, self.ctx, self.ctx.user_id, OWNER_PIN)
        self.mgr = people.add_user(self.db, self.ctx, username="mgr", full_name="مدير", password=PW,
                                   role_code="manager", pin=MANAGER_PIN)
        people.add_user(self.db, self.ctx, username="asst", full_name="مساعد", password=PW, role_code="assistant")
        self.asst = self.login("asst", PW)
        self.sid = self.s.create(self.asst)

    def refusal(self, bp):
        with self.assertRaises(Forbidden) as e:
            self.s.add_line(self.asst, self.sid, self.pan, units=2, discount_bp=bp)
        self.assertEqual((e.exception.code, e.exception.details["permission"], e.exception.details["requested_bp"]),
                         ("approval_required", "discount", bp))
        return e.exception.message

    def test_only_the_owner_is_named_when_the_managers_limit_is_lower(self):
        said = self.refusal(500)                                   # a manager's limit is 0% by default
        self.assertEqual(said, "الخصم المسموح لك 0% فقط والمطلوب 5%: اطلب من المالك الموافقة برقمه السري")
        self.assertEqual(translate(said), "Your discount limit is 0% and 5% was requested: ask the owner to approve with his PIN")

    def test_the_manager_is_named_when_his_limit_covers_the_rate(self):
        people.set_discount(self.db, self.ctx, self.mgr, 1000)
        self.assertIn("اطلب من المالك أو المدير", self.refusal(1000))
        self.assertNotIn("المدير", self.refusal(1100))
        with self.db.transaction():
            self.db.execute("UPDATE users SET pin_hash=NULL WHERE id=?", (self.mgr,))
        self.assertNotIn("المدير", self.refusal(1000))              # no PIN: he cannot approve it here


# ------------------------------------------------------------------ the screen
SCREEN = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, lang] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = { checks: 0 };
  p.on('request', (r) => { if (r.url().includes('/api/approvals/check')) out.checks++; });
  if (lang === 'en') {
    await p.evaluate(async () => fetch('/api/me/prefs', { method: 'PUT',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ lang: 'en' }) }));
    await p.goto(base + '/#/home');
    await p.waitForFunction(() => document.documentElement.lang === 'en');
  }
  const settle = async (hash) => {
    await p.goto(base + '/#/' + hash);
    await p.waitForFunction(() => document.querySelector('#approveDlg[open]') || !document.querySelector('#toast').hidden
      || (!document.querySelector('#loginForm') && /كلمة المرور|the password/.test(document.querySelector('#app').innerText)),
      null, { timeout: 15000 });
    await p.waitForTimeout(300);
    const seen = await p.evaluate(() => ({ box: document.querySelector('#approveDlg[open]')?.innerText || null,
      who: [...document.querySelectorAll('#approveDlg[open] [name=who] option')].map((o) => o.value),
      said: (document.querySelector('#toast:not([hidden])')?.textContent || '') + ' ' + (document.querySelector('#app')?.innerText || '') }));
    await p.evaluate(() => { const d = document.querySelector('#approveDlg[open]'); if (d) { d.dispatchEvent(new Event('cancel')); d.close(); }
      document.querySelector('#toast').hidden = true; });
    return seen;
  };
  out.staff = await settle('staff');                       // payroll: a password right
  out.profit = await settle('profit');                     // costs: the owner alone by default
  out.audit = await settle('audit');                       // the audit log: the owner and the managers
  await b.close();
  console.log(JSON.stringify(out));
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestTheScreen(BoxCase):
    def test_a_password_right_shows_the_sentence_and_the_box_offers_only_who_can_approve(self):
        out = run_node(self, SCREEN, "asst", PW, "ar")
        self.assertIsNone(out["staff"]["box"], out)
        self.assertIn("سجّل الدخول بكلمة المرور", out["staff"]["said"])
        self.assertEqual(out["profit"]["who"], [self.owner])
        self.assertIn("المالك فقط يستطيع الموافقة على هذا", out["profit"]["box"])
        self.assertEqual(out["audit"]["who"], [self.owner, self.mgr])
        self.assertNotIn("المالك فقط", out["audit"]["box"])
        self.assertEqual(out["checks"], 0)

    def test_an_owner_with_no_pin_is_named_and_no_box_opens(self):
        self.no_pin(self.owner)
        out = run_node(self, SCREEN, "asst", PW, "ar")
        self.assertIsNone(out["profit"]["box"], out)
        self.assertIn("المالك فقط يستطيع الموافقة على هذا", out["profit"]["said"])
        self.assertEqual(out["audit"]["who"], [self.mgr])

    def test_the_english_screen_reads_english(self):
        out = run_node(self, SCREEN, "asst", PW, "en")
        self.assertIn("sign in with the password", out["staff"]["said"])
        self.assertIn("Only the owner can approve this", out["profit"]["box"])
