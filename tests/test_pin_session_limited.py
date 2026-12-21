"""UI P1-3 (full review 15/12/2026): a quick PIN sign-in shows only the screens it can open, and a screen the
person may open with his own password answers «sign in with your password» (code pin_session_limited) instead
of sending him to the owner for an approval. The approval stays possible as a second choice."""
from starlette.testclient import TestClient

from app.core import people
from tests.helpers import needs_browser
from tests.pos_browser import run_node
from tests.test_api import H, APICase

PW = "Pharmacist-Pass-2026"
PIN = "8642"


class PinCase(APICase):
    def setUp(self):
        super().setUp()
        self.uid = people.add_user(self.db, self.ctx, username="ph1", full_name="صيدلي", password=PW,
                                   role_code="pharmacist", pin=PIN)

    def pin_client(self):
        c = TestClient(self.app)
        r = c.post("/api/auth/pin", json={"user_id": self.uid, "pin": PIN}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        return c


class TestPinSessionLimited(PinCase):
    def test_pin_session_is_told_to_sign_in_with_password(self):
        c = self.pin_client()
        r = c.get("/api/suppliers", headers=H)
        self.assertEqual(r.status_code, 403, r.text)
        err = r.json()["error"]
        self.assertEqual(err["code"], "pin_session_limited")
        self.assertIn("كلمة المرور", err["message"])
        self.assertTrue(err["details"]["pin_session"])
        self.assertTrue(err["details"].get("challenge"), "the approval stays possible as a second choice")
        # the same person with his password opens it with no approval
        pw = TestClient(self.app)
        self.http_login("ph1", PW, client=pw)
        self.assertEqual(pw.get("/api/suppliers", headers=H).status_code, 200)

    def test_a_right_the_role_never_had_still_asks_for_an_approval(self):
        c = self.pin_client()
        r = c.get("/api/audit", headers=H)                       # audit.read: not a pharmacist's right at all
        self.assertEqual(r.status_code, 403, r.text)
        self.assertEqual(r.json()["error"]["code"], "approval_required")

    def test_the_password_session_is_unchanged(self):
        pw = TestClient(self.app)
        self.http_login("ph1", PW, client=pw)
        r = pw.get("/api/audit", headers=H)
        self.assertEqual(r.json()["error"]["code"], "approval_required")


SCRIPT_MENU = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, uid, pin, user, pw] = process.argv.slice(1);
  const b = await chromium.launch();
  const p = await b.newPage({ viewport: { width: 1366, height: 768 } });
  await p.goto(base + '/');
  await p.waitForSelector('#loginForm');
  await p.evaluate(async ([u, n]) => fetch('/api/auth/pin', { method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ user_id: u, pin: n }) }), [uid, pin]);
  await p.goto(base + '/#/home');
  await p.waitForSelector('#topbar:not([hidden])');
  await p.waitForTimeout(300);
  const shown = async (k) => p.locator(`#topbar nav a[data-nav="${k}"]`).evaluate((a) => !a.hidden).catch(() => null);
  const out = { purchases: await shown('purchases'), counts: await shown('counts'), expenses: await shown('expenses'),
                suppliers: await shown('suppliers'), pos: await shown('pos'), sales: await shown('sales') };
  // a box another screen left open (the new-customer box at the sale screen in the review): it must not stay
  // over the login form
  await p.evaluate(() => { const d = document.createElement('dialog'); d.id = 'leftOpen'; d.textContent = 'x';
    document.body.append(d); d.showModal(); });
  // a screen behind the cut, opened by its address: the honest box, then «ادخل بكلمة المرور»
  await p.goto(base + '/#/suppliers');
  await p.waitForSelector('#pinLimitedDlg[open]', { timeout: 10000 });
  out.box = await p.locator('#pinLimitedDlg').innerText();
  await p.locator('#pinLimitedDlg button[value="password"]').click();
  await p.waitForSelector('#loginForm', { timeout: 10000 });
  out.prefilled = await p.locator('#loginForm input[name="username"]').inputValue();
  out.openDialogs = await p.locator('dialog[open]').count();
  await p.locator('#loginForm input[name="password"]').fill(pw, { timeout: 5000 });
  await p.locator('#loginForm button[type="submit"]').click();
  await p.waitForFunction(() => location.hash !== '#/login', null, { timeout: 10000 });
  out.after = await p.evaluate(() => location.hash);
  await b.close();
  console.log(JSON.stringify(out));
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestPinMenuOnScreen(PinCase):
    def test_pin_sign_in_shows_no_purchases_and_offers_the_password(self):
        out = run_node(self, SCRIPT_MENU, self.uid, PIN, "ph1", PW)
        self.assertFalse(out["purchases"], out)
        self.assertFalse(out["counts"], out)
        self.assertFalse(out["expenses"], out)
        self.assertFalse(out["suppliers"], out)
        self.assertTrue(out["pos"], out)
        self.assertTrue(out["sales"], out)
        self.assertIn("كلمة المرور", out["box"])
        self.assertEqual(out["prefilled"], "ph1")
        self.assertEqual(out["openDialogs"], 0, out)           # nothing left over the login form (review P1)
        self.assertEqual(out["after"], "#/suppliers", out)     # back to the screen he asked for
