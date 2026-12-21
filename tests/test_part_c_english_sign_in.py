"""English mode on the sign-in screen and the session (daily review 21/12, part C).

The program is sold to other pharmacies, and the first screen a buyer sees is sign-in. Its refusals used to be
typed inline in Arabic, so the translation hook (app/api/app.py:836) could not find them, and the screen's own
dictionary translated half of the sentence and left the rest: the base answered «Username أو Password غير صحيحة»,
worse than plain Arabic.

Every refusal below is driven through the route that produces it, in both languages, so a new inline sentence, or a
key that stops being used, fails here instead of reaching the counter.
"""
from dataclasses import replace
from unittest import mock

from starlette.testclient import TestClient

from app import config
from app.api.app import COOKIE, create_app
from app.core import accounts, people
from app.purchasing.service import Purchasing
from tests.helpers import DBTestCase

H = {"X-Requested-With": "pharm"}
EN = {**H, "X-UI-Lang": "en"}


class TestEnglishSignIn(DBTestCase):
    def setUp(self):
        super().setUp()
        self.s = replace(config.load(), upload_dir=self.tmp / "up", anthropic_api_key=None,
                         data_dir=self.tmp, backup_dir=self.tmp / "backups")
        (self.tmp / "up").mkdir(exist_ok=True)
        (self.tmp / "backups").mkdir(exist_ok=True)
        self.app = create_app(self.db, self.s, Purchasing(self.db, self.s))
        self.c = TestClient(self.app)

    def _message(self, method, path, *, headers=EN, json=None, client=None):
        r = (client or self.c).request(method, path, json=json, headers=headers)
        return r.status_code, (r.json().get("error") or {}).get("message")

    def test_every_registered_key_answers_in_the_chosen_language_on_its_own_route(self):
        """The guard: each key is checked through the route that uses it, English and Arabic."""
        people.add_user(self.db, self.ctx, username="cashier", full_name="Cashier",
                        password="Cashier-Pass-2026", role_code="assistant", pin="4826")
        cashier = next(u for u in people.quick_users(self.db) if u["full_name"] == "Cashier")
        def fresh_owner():
            # a new app per case: the sign-in and re-auth budgets belong to the app, and one cashier typing
            # several wrong passwords in a row is exactly what they are for
            app = create_app(self.db, self.s, Purchasing(self.db, self.s))
            c = TestClient(app)
            c.post("/api/auth/login", json={"username": "owner", "password": "Owner-Pass-2026"}, headers=H)
            return c
        no_cookie = TestClient(self.app)
        cases = [
            # (label, call, english, arabic)
            ("login: wrong password",
             lambda c, h: self._message("POST", "/api/auth/login", headers=h,
                                        json={"username": "owner", "password": "wrong-one"}, client=c),
             "Wrong username or password", "اسم المستخدم أو كلمة المرور غير صحيحة"),
            ("login: unknown name",
             lambda c, h: self._message("POST", "/api/auth/login", headers=h,
                                        json={"username": "nobody", "password": "wrong-one"}, client=c),
             "Wrong username or password", "اسم المستخدم أو كلمة المرور غير صحيحة"),
            ("session: no cookie at all",
             lambda c, h: self._message("GET", "/api/me", headers=h, client=no_cookie),
             "Sign in first", "سجّل الدخول أولًا"),
            ("session: expired",
             lambda c, h: self._expired(fresh_owner(), h),
             "Your session has ended: sign in again", "انتهت الجلسة، سجّل الدخول مرة أخرى"),
            ("pin: wrong pin",
             lambda c, h: self._message("POST", "/api/auth/pin", headers=h,
                                        json={"user_id": cashier["id"], "pin": "9999"}),
             "Wrong PIN", "الرقم السري غير صحيح"),
            ("pin: too short",
             lambda c, h: self._set_pin(c, h, "123"),
             "The PIN is 4 to 6 digits", "الرقم السري من 4 إلى 6 أرقام"),
            ("pin: too easy",
             lambda c, h: self._set_pin(c, h, "1234"),
             "That PIN is too easy to guess: choose another", "هذا الرقم السري سهل التخمين، اختر غيره"),
            ("password: wrong current password",
             lambda c, h: self._message("POST", "/api/me/password", headers=h, client=c,
                                        json={"current_password": "nope", "password": "Another-Pass-2026"}),
             "The current password is not correct", "كلمة المرور الحالية غير صحيحة"),
        ]
        for label, call, english, arabic in cases:
            with self.subTest(label):
                en_status, en_message = call(fresh_owner(), EN)
                self.assertGreaterEqual(en_status, 400, label)
                self.assertEqual(en_message, english, label)
                ar_status, ar_message = call(fresh_owner(), H)
                self.assertGreaterEqual(ar_status, 400, label)
                self.assertEqual(ar_message, arabic, label)

    def _expired(self, client, headers):
        c = TestClient(create_app(self.db, self.s, Purchasing(self.db, self.s)))
        c.cookies.set(COOKIE, "not-a-session")
        return self._message("GET", "/api/me", headers=headers, client=c)

    def _set_pin(self, client, headers, pin):
        return self._message("POST", "/api/me/pin", headers=headers,
                             json={"password": "Owner-Pass-2026", "pin": pin}, client=client)

    def test_internal_error_answers_english_on_the_real_500(self):
        """The 500 body is written by the handler itself, not by the refusal hook: measure the response."""
        self.c.post("/api/auth/login", json={"username": "owner", "password": "Owner-Pass-2026"}, headers=H)
        with mock.patch("app.core.unified_search.search", side_effect=RuntimeError("boom")):
            r = self.c.get("/api/search?q=panadol", headers=EN)
        self.assertEqual(r.status_code, 500, r.text)
        self.assertEqual(r.json()["error"]["message"], "Something went wrong")
        with mock.patch("app.core.unified_search.search", side_effect=RuntimeError("boom")):
            r = self.c.get("/api/search?q=panadol", headers=H)
        self.assertEqual(r.status_code, 500, r.text)
        self.assertEqual(r.json()["error"]["message"], "حدث خطأ غير متوقع")
