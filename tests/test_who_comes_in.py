"""Who comes in, and until when. One small mistake at a time was put into the sign-in, the sessions and the page of the people, and the tests that
run those lines were asked (24/12/2026): these are the checks that could have been lost with every test still green. All of them stand in the
program. Synthetic people only."""
import json
from dataclasses import replace
from datetime import timedelta
from unittest import mock

from app.core import accounts, people
from app.core.errors import Conflict, Forbidden, NotFound, Unauthorized, ValidationFailed
from app.core.messages import msg
from app.core.permissions import ROLES_VERSION
from app.db import new_id
from tests.helpers import OWNER_PW, DBTestCase

PW, PIN = "Seller-Pass-2026", "7391"


class People(DBTestCase):
    def setUp(self):
        super().setUp()
        self.uid = people.add_user(self.db, self.ctx, username="seller", full_name="بائع تجربة", password=PW, role_code="assistant", pin=PIN)

    def sessions(self) -> list[bool]:
        """His sessions, in the order he opened them: is each still open?"""
        return [r["revoked_at"] is None for r in self.db.all("SELECT revoked_at FROM sessions WHERE user_id=? ORDER BY rowid", (self.uid,))]

    def turned_away(self, kind, words, call, code=None):
        before = self.db.one("SELECT count(*) n FROM sessions")["n"]
        with self.assertRaises(kind) as e:
            call()
        self.assertEqual(e.exception.message, words)
        if code:
            self.assertEqual(e.exception.code, code)
        self.assertEqual(self.db.one("SELECT count(*) n FROM sessions")["n"], before, "a session was opened")
        return e.exception

    def set(self, sql, *args):
        with self.db.transaction():
            self.db.execute(sql, args)


class TestAPersonWhoLeft(People):
    def test_he_is_out_at_once_and_stays_out(self):
        """Stopped while he works: the session of his password and that of his PIN are closed there and then, and neither opens again."""
        here = accounts.login(self.db, "seller", PW)["token"]
        till = people.pin_login(self.db, self.ctx.org_id, self.uid, PIN)["token"]
        self.assertEqual(self.sessions(), [True, True])
        people.set_active(self.db, self.ctx, self.uid, False)
        self.assertEqual(self.sessions(), [False, False])
        for token in (here, till):
            self.turned_away(Unauthorized, msg("auth.session_expired"), lambda: accounts.resolve_session(self.db, token), code="session_expired")
        self.turned_away(Forbidden, "المستخدم غير مرتبط بأي صيدلية فعالة", lambda: accounts.login(self.db, "seller", PW))
        self.turned_away(Unauthorized, msg("auth.invalid_pin"), lambda: people.pin_login(self.db, self.ctx.org_id, self.uid, PIN))
        self.assertNotIn(self.uid, [u["id"] for u in people.quick_users(self.db)])
        people.set_active(self.db, self.ctx, self.uid, True)              # he is back: he signs in again, the old sessions stay closed
        self.assertEqual(self.sessions(), [False, False])
        self.assertEqual(accounts.resolve_session(self.db, accounts.login(self.db, "seller", PW)["token"]).user_id, self.uid)

    def test_stopping_one_closes_nobody_else(self):
        people.set_active(self.db, self.ctx, self.uid, False)
        self.assertTrue(self.db.one("SELECT 1 FROM sessions WHERE user_id=? AND revoked_at IS NULL", (self.ctx.user_id,)))

    def test_an_account_closed_everywhere(self):
        """The account itself is closed, not only his place in this pharmacy: the answer is the one a wrong password gets."""
        token = accounts.login(self.db, "seller", PW)["token"]
        self.set("UPDATE users SET is_active=0 WHERE id=?", self.uid)
        self.turned_away(Unauthorized, msg("auth.invalid_credentials"), lambda: accounts.login(self.db, "seller", PW), code="invalid_credentials")
        self.turned_away(Unauthorized, msg("auth.session_expired"), lambda: accounts.resolve_session(self.db, token))

    def test_a_new_pin_closes_what_the_old_one_opened(self):
        accounts.login(self.db, "seller", PW)
        people.pin_login(self.db, self.ctx.org_id, self.uid, PIN)
        people.set_pin(self.db, self.ctx, self.uid, "8264")
        self.assertEqual(self.sessions(), [True, False], "only what the PIN opened")


class TestASession(People):
    def test_with_no_ticket_there_is_no_entry(self):
        for token in ("", None):
            self.turned_away(Unauthorized, msg("auth.sign_in_first"), lambda: accounts.resolve_session(self.db, token))

    def test_who_works_is_not_put_out_and_who_left_the_screen_is(self):
        """Two hours without a touch close it. A touch every ninety minutes keeps it open, because each one is written down; twice in one
        minute is written once."""
        token, start = accounts.login(self.db, "seller", PW)["token"], accounts.utcnow()
        seen = lambda: self.db.one("SELECT last_seen_at s FROM sessions WHERE user_id=?", (self.uid,))["s"]      # noqa: E731

        def at(minutes):
            with mock.patch.object(accounts, "utcnow", return_value=start + timedelta(minutes=minutes)):
                return accounts.resolve_session(self.db, token)
        first = seen()
        at(0.5)
        self.assertEqual(seen(), first)
        for minutes in (90, 180, 270):
            at(minutes)
            self.assertEqual(seen(), accounts.iso(start + timedelta(minutes=minutes)))
        self.turned_away(Unauthorized, msg("auth.session_expired"), lambda: at(270 + 121))

    def test_a_pin_opens_only_for_who_sells(self):
        """He was made a manager after he signed in with his PIN: a manager signs in with his password."""
        token = people.pin_login(self.db, self.ctx.org_id, self.uid, PIN)["token"]
        role = self.db.one("SELECT id FROM roles WHERE org_id=? AND code='manager'", (self.ctx.org_id,))["id"]
        self.set("UPDATE memberships SET role_id=? WHERE user_id=?", role, self.uid)
        self.turned_away(Unauthorized, msg("auth.password_sign_in"), lambda: accounts.resolve_session(self.db, token), code="session_expired")

    def test_each_entry_is_in_the_log(self):
        mark = self.db.one("SELECT max(seq) n FROM audit_log")["n"]
        accounts.login(self.db, "seller", PW, ip="10.0.0.9")
        people.pin_login(self.db, self.ctx.org_id, self.uid, PIN, ip="10.0.0.9")
        with self.assertRaises(Unauthorized):
            accounts.login(self.db, "seller", "Wrong-Pass-2026", ip="10.0.0.9")
        rows = self.db.all("SELECT action, user_id, entity_id, after_json, ip FROM audit_log WHERE seq>? ORDER BY seq", (mark,))
        self.assertEqual([(r["action"], r["entity_id"]) for r in rows], [("auth.login", self.uid), ("auth.pin_login", self.uid), ("auth.login_failed", self.uid)])
        self.assertEqual([json.loads(r["after_json"]) for r in rows[:2]], [{"ip": "10.0.0.9"}] * 2)
        self.assertEqual(rows[2]["ip"], "10.0.0.9")

    def test_a_wrong_password_of_who_has_no_pharmacy_is_in_the_log_too(self):
        people.set_active(self.db, self.ctx, self.uid, False)
        with self.assertRaises(Unauthorized):
            accounts.login(self.db, "seller", "Wrong-Pass-2026", ip="10.0.0.9")
        r = self.db.one("SELECT entity_id, org_id, after_json FROM audit_log WHERE action='auth.login_failed'")
        self.assertEqual((r["entity_id"], r["org_id"], json.loads(r["after_json"])), (self.uid, None, {"ip": "10.0.0.9"}))


class TestTwoPharmacies(People):
    def setUp(self):
        super().setUp()
        self.theirs, self.other = self.second_tenant()
        role = self.db.one("SELECT id FROM roles WHERE org_id=? AND code='assistant'", (self.other.org_id,))["id"]
        self.set("INSERT INTO memberships (id, user_id, org_id, role_id) VALUES (?,?,?,?)", new_id(), self.uid, self.other.org_id, role)

    def test_who_works_in_two_says_which(self):
        e = self.turned_away(ValidationFailed, "اختر الصيدلية", lambda: accounts.login(self.db, "seller", PW), code="org_required")
        self.assertEqual(sorted(e.details["orgs"]), sorted([self.ctx.org_id, self.other.org_id]))
        for org in (self.ctx.org_id, self.other.org_id):
            self.assertEqual(accounts.resolve_session(self.db, accounts.login(self.db, "seller", PW, org_id=org)["token"]).org_id, org)

    def test_a_pharmacy_that_is_not_his_answers_as_a_wrong_password(self):
        self.turned_away(Unauthorized, msg("auth.invalid_credentials"), lambda: accounts.login(self.db, "owner", OWNER_PW, org_id=self.other.org_id), code="invalid_credentials")

    def test_the_names_to_press_are_for_one_pharmacy_only(self):
        self.assertEqual(people.quick_users(self.db), [], "the names of one pharmacy's people were shown at the other's door")

    def test_stopped_in_one_he_still_works_in_the_other(self):
        there = accounts.login(self.db, "seller", PW, org_id=self.other.org_id)["token"]
        people.set_active(self.db, self.ctx, self.uid, False)
        self.assertEqual(accounts.resolve_session(self.db, there).org_id, self.other.org_id)
        self.assertEqual(accounts.resolve_session(self.db, accounts.login(self.db, "seller", PW)["token"]).org_id, self.other.org_id)


class TestANewPerson(People):
    def new(self, **more):
        return lambda: people.add_user(self.db, self.ctx, **{"username": "second", "full_name": "x", "password": "Second-Pass-2026", "role_code": "assistant", **more})

    def test_who_cannot_be_added(self):
        for kind, words, more in ((ValidationFailed, "اسم المستخدم قصير", {"username": "ab"}), (ValidationFailed, "اسم المستخدم قصير", {"username": "   "}),
                                  (Conflict, "اسم المستخدم مستخدم بالفعل", {"username": "SELLER "}), (NotFound, "الدور غير موجود", {"role_code": "king"}),
                                  (Forbidden, "للصيدلية مالك واحد فقط", {"role_code": "owner"})):
            with self.subTest(more):
                people_before = self.db.one("SELECT count(*) n FROM users")["n"]
                self.turned_away(kind, words, self.new(**more))
                self.assertEqual(self.db.one("SELECT count(*) n FROM users")["n"], people_before)
        _, other = self.second_tenant()
        self.turned_away(NotFound, "الفرع غير موجود", lambda: accounts.add_user(self.db, self.ctx, username="second", full_name="x", password="Second-Pass-2026",
                                                                                role_code="assistant", branch_id=other.branch_id))

    def test_nothing_of_the_owners_is_changed_and_nobody_elses_is_found(self):
        """Five ways to change a person: none of them touches the owner, and none finds a person of another pharmacy."""
        _, other = self.second_tenant()
        ways = (("his rights", lambda uid: people.set_exception(self.db, self.ctx, uid, "costs.read", "deny")), ("back to his role", lambda uid: people.reset_to_role(self.db, self.ctx, uid)),
                ("his discount", lambda uid: people.set_discount(self.db, self.ctx, uid, 500)), ("his role", lambda uid: people.set_role(self.db, self.ctx, uid, "assistant")),
                ("stopped", lambda uid: people.set_active(self.db, self.ctx, uid, False)))
        for what, way in ways:
            with self.subTest(what):
                rows = lambda: [tuple(r) for r in self.db.all("SELECT * FROM memberships ORDER BY id")]      # noqa: E731
                before = rows()
                self.turned_away(Forbidden, "للمالك كل الصلاحيات ولا يستطيع أحد تغييرها", lambda: way(self.ctx.user_id), code="owner_locked")
                self.turned_away(NotFound, "المستخدم غير موجود", lambda: way(other.user_id))
                self.assertEqual(rows(), before)

    def test_nobody_changes_his_own_rights(self):
        """A manager who may change the rights of others: his own are the owner's to change, and so is a right that does not exist."""
        boss = people.add_user(self.db, self.ctx, username="manager", full_name="مدير", password="Manager-Pass-2026", role_code="manager")
        m = replace(self.login("manager", "Manager-Pass-2026"), user_id=boss)
        self.turned_away(Forbidden, "مينفعش تغيّر صلاحياتك بنفسك", lambda: people.set_exception(self.db, m, boss, "costs.read", "grant"), code="self_permissions")
        for perm, mode in (("no.such.right", "grant"), ("costs.read", "always")):
            self.turned_away(ValidationFailed, "بيانات غير صحيحة", lambda: people.set_exception(self.db, self.ctx, self.uid, perm, mode))


class TestThePharmacysOwn(People):
    def test_a_role_that_was_lost_comes_back_with_a_new_version(self):
        self.set("DELETE FROM memberships WHERE user_id=?", self.uid)
        self.set("DELETE FROM roles WHERE org_id=? AND code='assistant'", self.ctx.org_id)
        self.set("UPDATE org_settings SET value='0' WHERE org_id=? AND key='roles_version'", self.ctx.org_id)
        self.assertEqual(accounts.sync_system_roles(self.db), 1)
        self.assertTrue(self.db.one("SELECT is_system FROM roles WHERE org_id=? AND code='assistant'", (self.ctx.org_id,))["is_system"])
        said = self.db.one("SELECT after_json FROM audit_log WHERE action='roles.sync'")
        self.assertEqual(json.loads(said["after_json"]), {"version": ROLES_VERSION})
        self.assertEqual(accounts.sync_system_roles(self.db), 0, "once for each version")

    def test_a_paid_tool_stops_at_its_month(self):
        accounts.set_entitlement(self.db, self.ctx.org_id, "ai_extraction", limits={"monthly": 3})
        accounts.check_usage(self.db, self.ctx, "ai_extraction", 3)
        for used, asked in ((0, 4), (2, 2), (3, 1)):
            self.set("DELETE FROM usage_counters")
            if used:
                self.set("INSERT INTO usage_counters (org_id, feature, period, used) VALUES (?,?,?,?)", self.ctx.org_id, "ai_extraction", accounts.utcnow().strftime("%Y-%m"), used)
            with self.subTest(used=used, asked=asked):
                self.turned_away(Forbidden, "وصلت للحد الشهري لهذه الخدمة", lambda: accounts.check_usage(self.db, self.ctx, "ai_extraction", asked), code="usage_limit")
