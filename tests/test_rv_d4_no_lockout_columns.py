"""Review d-security 4: no account lock exists, by the owner's decision (02/12). Many wrong passwords or PINs never
lock an account, and the leftover users columns failed_logins/locked_until/pin_failed/pin_locked_until are neither
set nor read by sign-in: nothing in the code may look like a lock."""
import unittest

from app.core import accounts, people
from app.core.errors import Unauthorized
from tests.helpers import OWNER_PW
from tests.test_people import People, PW

FUTURE = "2099-01-01T00:00:00.000000Z"


class TestNoLockout(People):
    def _cols(self, uid):
        r = self.db.one("SELECT failed_logins, locked_until, pin_failed, pin_locked_until FROM users WHERE id=?", (uid,))
        return tuple(r)

    def test_many_wrong_passwords_never_lock_and_touch_no_column(self):
        for n in range(25):
            with self.assertRaises(Unauthorized):
                accounts.login(self.db, "owner", "wrong-password-1", ip=f"10.0.0.{n % 3}")
        self.assertEqual(self._cols(self.ctx.user_id), (0, None, 0, None))
        self.assertTrue(accounts.login(self.db, "owner", OWNER_PW, ip="10.0.0.1")["token"])

    def test_many_wrong_pins_never_lock_and_touch_no_column(self):
        uid = self.ids["assistant"]
        for _ in range(25):
            with self.assertRaises(Unauthorized):
                people.verify_pin(self.db, uid, "0000", org_id=self.ctx.org_id)
        self.assertEqual(self._cols(uid), (0, None, 0, None))
        self.assertTrue(people.pin_login(self.db, self.ctx.org_id, uid, "8642")["token"])

    def test_leftover_lock_values_are_ignored_not_used(self):
        """Even values in the leftover columns neither block sign-in nor get rewritten by it: the code never uses them."""
        uid = self.ids["assistant"]
        with self.db.transaction():
            self.db.execute("UPDATE users SET failed_logins=9, locked_until=?, pin_failed=9, pin_locked_until=?"
                            " WHERE id=?", (FUTURE, FUTURE, uid))
        self.assertTrue(accounts.login(self.db, "assistant", PW)["token"])
        self.assertTrue(people.pin_login(self.db, self.ctx.org_id, uid, "8642")["token"])
        people.set_pin(self.db, self.ctx, uid, "5791")
        self.assertEqual(self._cols(uid), (9, FUTURE, 9, FUTURE))

    def test_no_lock_named_settings(self):
        for name in ("MAX_FAILED_LOGINS", "FAILED_LOGIN_WINDOW", "LOCKOUT", "LOCK_MINUTES"):
            self.assertFalse(hasattr(accounts, name), name)
        self.assertEqual(accounts.FAILED_SIGN_IN_WARN_AT, 5)        # a warning to the owner, not a lock


if __name__ == "__main__":
    unittest.main()
