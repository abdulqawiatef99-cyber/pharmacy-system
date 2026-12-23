"""A new password or PIN that a colleague would try first is refused in words; one already in use still signs in."""
import time
import unittest

from app.core import accounts, people, security
from app.core.errors import ValidationFailed
from app.core.messages import msg
from starlette.testclient import TestClient
from tests.test_api import APICase, H
from tests.helpers import OWNER_PW, DBTestCase

EASY = ["1234567890", "0123456789", "01012345678", "2026-12-2312", "qwertyuiop", "asdfghjkl1", "abcdefghij", "password12", "Password2026!", "passwordpassword",
        "Pharmacy2026", "الصيدلية2026", "محمد1234567", "admin123456", "ضصثقفغعهخح", "z1234567890", "9876543210a",
        "P@ssw0rd123", "Welcom3-2026", "adm1n-2026-7", "الصيدليه2026", "أحمد1234567", "mohammed2026", "passadminword1", "qazwsxedc12"]
FINE = ["Good-Pass-2026", OWNER_PW, "kitchen-lamp-42", "5tar-Bridge-30", "قطر البحر 2026", "Nile7Paper3Cup", "x7Kq29vLm3", "نخلة وشمسية 51"]
EASY_PINS = ["1111", "0000", "1234", "0123", "7890", "0987", "٢٥٨٠", "١٢٣٤", "9876", "987654", "012345", "1212", "121212", "123123", "1122", "112233", "2580", "102030", "1990", "2026"]
FINE_PINS = ["4826", "2468", "1357", "5283", "615243", "573914", "90817", "2071", "1899"]


class TestPolicy(unittest.TestCase):
    def test_what_everybody_tries_first_is_refused(self):
        for pw in EASY:
            self.assertEqual(security.check_password_policy(pw), [msg("auth.password_easy")], pw)

    def test_the_sign_in_name_with_digits_is_refused_only_for_its_owner(self):
        for pw in ("owner12345", "Owner-2026!", "2026ownerowner", "0wner-2026-"):
            self.assertEqual(security.check_password_policy(pw, "owner"), [msg("auth.password_easy")], pw)
        self.assertEqual(security.check_password_policy("samira-2026", "owner"), [])
        self.assertEqual(security.check_password_policy("samira-2026", "Samira"), [msg("auth.password_easy")])

    def test_a_password_of_two_words_is_accepted(self):
        for pw in FINE:
            self.assertEqual(security.check_password_policy(pw, "owner"), [], pw)

    def test_a_page_of_text_is_answered_at_once(self):
        started = time.perf_counter()
        security.check_password_policy("p" * 100_000 + "password" + "assword" * 20_000, "owner")
        self.assertLess(time.perf_counter() - started, 1)

    def test_a_short_name_does_not_empty_a_good_password(self):
        self.assertEqual(security.check_password_policy("aaron-boat-31", "aa1"), [])

    def test_pins(self):
        for pin in EASY_PINS:
            with self.assertRaisesRegex(ValidationFailed, msg("auth.pin_weak"), msg=pin):
                people._check_pin_format(pin)
        for pin in FINE_PINS:
            people._check_pin_format(pin)
        for pin in ("²³¹²", "12a4", "123", "1234567", ""):
            with self.assertRaisesRegex(ValidationFailed, msg("auth.pin_length"), msg=pin):
                people._check_pin_format(pin)


class TestEveryDoor(APICase):
    def refused(self, r):
        self.assertEqual((r.status_code, r.json()["error"]["message"]), (422, msg("auth.password_easy")))

    def test_new_person_own_change_and_reset(self):
        self.http_login()
        new = {"username": "samira", "full_name": "S", "password": "samira12345", "role": "assistant"}
        self.refused(self.c.post("/api/users", json=new, headers=H))
        self.assertIsNone(self.db.one("SELECT 1 FROM users WHERE username='samira'"))
        r = self.c.post("/api/users", json={**new, "password": "Staff-Pass-2026", "pin": "1990"}, headers=H)
        self.assertEqual((r.status_code, r.json()["error"]["message"]), (422, msg("auth.pin_weak")))
        self.assertIsNone(self.db.one("SELECT 1 FROM users WHERE username='samira'"))
        uid = self.c.post("/api/users", json={**new, "password": "Staff-Pass-2026"}, headers=H).json()["user"]["id"]
        self.refused(self.c.post(f"/api/users/{uid}/password", json={"password": "Samira-2026"}, headers=H))
        self.refused(self.c.post("/api/me/password", json={"current_password": OWNER_PW, "password": "1234567890"}, headers=H))
        his = TestClient(self.app)
        self.http_login("samira", "Staff-Pass-2026", his)                      # nothing above changed his password

    def test_a_password_already_in_use_still_signs_in(self):
        with self.db.transaction():
            self.db.execute("UPDATE users SET password_hash=? WHERE id=?", (security.hash_password("1234567890"), self.ctx.user_id))
        self.http_login(password="1234567890")


class TestFirstOwner(DBTestCase):
    def test_the_first_password_of_a_new_pharmacy(self):
        with self.assertRaisesRegex(ValidationFailed, msg("auth.password_easy")):
            accounts.create_organization(self.db, name="ص", owner_username="hany", owner_full_name="H", owner_password="hany123456")
        self.assertIsNone(self.db.one("SELECT 1 FROM users WHERE username='hany'"))
