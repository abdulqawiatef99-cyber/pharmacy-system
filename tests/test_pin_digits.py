"""A PIN is a number: typed on a phone that writes Arabic digits, it is the same PIN on the till's keyboard."""
import unittest

from app.core import approvals, people, security
from app.core.errors import Unauthorized, ValidationFailed
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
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

    def test_a_new_one_is_written_with_the_digits_of_a_keyboard_or_refused(self):
        for typed in ("７３９１", "७३९१", "73९1"):               # digits no keyboard of the pharmacy writes again
            with self.assertRaises(ValidationFailed, msg=typed):
                people.set_pin(self.db, self.ctx, self.uid, typed)
            with self.assertRaises(ValidationFailed, msg=typed):
                people.add_user(self.db, self.ctx, username="ph2", full_name="صيدلي ٢", password=OWNER_PW, role_code="pharmacist", pin=typed)
        self.assertIsNone(self.db.one("SELECT 1 FROM users WHERE username='ph2'"))        # refused whole, no half user
        self.uid = people.add_user(self.db, self.ctx, username="ph3", full_name="صيدلي ٣", password=OWNER_PW, role_code="pharmacist", pin=" ٧٣٩١ ")
        self.assertEqual([self.right(typed) for typed in WAYS], [True] * 3)


SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, letters, pin] = process.argv.slice(1);
""" + LOGIN + r"""
  const errors = []; p.on('pageerror', (e) => errors.push(String(e)));
  const type = async (what) => { await p.locator('#approveDlg [name=pin]').fill(what); await p.locator('#approveDlg button[value=ok]').click(); };
  await p.goto(base + '/#/audit');
  await p.waitForSelector('#approveDlg[open]');
  await type(letters);
  await p.waitForSelector('#approveDlg [data-err]:not([hidden])', { timeout: 8000 }).catch(() => {});
  const said = await p.locator('#approveDlg [data-err]').innerText();
  await p.route('**/api/approvals/check', (r) => r.abort());                  // the program is starting again
  await type(pin);
  await p.waitForFunction((was) => document.querySelector('#approveDlg [data-err]').innerText !== was, said, { timeout: 8000 }).catch(() => {});
  const silent = await p.locator('#approveDlg [data-err]').innerText();
  await p.unroute('**/api/approvals/check');
  await type(pin);
  const opened = await p.waitForSelector('#auBox table', { timeout: 8000 }).then(() => true, () => false);
  console.log(JSON.stringify({ said, silent, opened, errors }));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestInTheApprovalBox(APICase):
    def test_the_box_takes_arabic_digits_and_answers_whatever_is_typed(self):
        approvals.clear()
        people.set_pin(self.db, self.ctx, self.ctx.user_id, "9753")
        people.add_user(self.db, self.ctx, username="asst", full_name="مساعد", password=OWNER_PW, role_code="assistant")
        out = run_node(self, SCRIPT, "asst", OWNER_PW, "ضصثق", "٩٧٥٣")
        self.assertEqual((out["opened"], out["errors"]), (True, []), out)
        self.assertIn("الرقم السري", out["said"])                    # letters typed unseen: told it is wrong, not left waiting
        self.assertIn("لا يوجد اتصال بالخادم", out["silent"])
        self.assertEqual(self.db.one("SELECT count(*) n FROM audit_log WHERE action='auth.pin_failed'")["n"], 1)      # the letters alone


if __name__ == "__main__":
    unittest.main()
