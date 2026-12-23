"""A PIN is a number: typed on a phone that writes Arabic digits, it is the same PIN on the till's keyboard."""
import unittest

from app.core import people, security
from app.core.errors import Unauthorized
from tests.helpers import OWNER_PW
from tests.test_api import APICase, H

WAYS = ("7391", "٧٣٩١", "۷۳۹۱")


class TestPinDigits(APICase):
    def setUp(self):
        super().setUp()
        self.uid = people.add_user(self.db, self.ctx, username="ph1", full_name="صيدلي", password=OWNER_PW, role_code="pharmacist", pin="8642")

    def right(self, typed):
        try:
            return people.verify_pin(self.db, self.uid, typed, org_id=self.ctx.org_id, asked_by=self.ctx)["id"] == self.uid
        except Unauthorized:
            return False

    def test_one_pin_whichever_digits_it_is_typed_with(self):
        for k, chosen in enumerate(WAYS):
            people.set_pin(self.db, self.ctx, self.uid, chosen)
            self.assertEqual([self.right(typed) for typed in WAYS], [True] * 3, chosen)
            r = self.c.post("/api/auth/pin", headers=H, json={"user_id": self.uid, "pin": WAYS[k - 1]})
            self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.db.one("SELECT count(*) n FROM audit_log WHERE action='auth.pin_failed'")["n"], 0)       # none counts as a wrong one
        self.assertEqual([self.right(typed) for typed in ("7392", "٧٣٩٢")], [False] * 2)

    def test_one_kept_with_arabic_digits_before_still_opens(self):
        with self.db.transaction():
            self.db.execute("UPDATE users SET pin_hash=? WHERE id=?", (security.hash_password("٧٣٩١"), self.uid))
        self.assertEqual([self.right(typed) for typed in ("٧٣٩١", "٧٣٩٢")], [True, False])


if __name__ == "__main__":
    unittest.main()
