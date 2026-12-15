"""Owner 14/12/2026: «التقرير كبير اوي — ده للمالك بس؟ المفروض تقرير الموظفين العاديين ميكونش فيه التفاصيل دي كلها».

Two papers, two readers:
- the closing report (`/shift-report/{id}`) stays the owner's and the manager's (`cash.see_expected`): expected
  cash, difference, refunds by channel, drawer openings, credit sales, discounts per seller;
- the hand-over slip (`/shift-slip/{id}`) is for whoever closes the shift: what he counted, the float he left and
  what he is handing in — no expected, no difference, no breakdown, so a blind count stays blind.
Synthetic data only."""
import unittest

from app.core import people
from starlette.testclient import TestClient

from tests.test_api import APICase
from app.sales.cash import CashDrawer

PW = "Staff-Pass-2026"


class TestShiftPapers(APICase):
    def setUp(self):
        super().setUp()
        self.cd = CashDrawer(self.db)
        self.shift = self.cd.open(self.ctx, 10000)
        # the cashier sits at this shift's own till: the pharmacy PC itself (loopback, the legacy register)
        self.c = TestClient(self.app, client=("127.0.0.1", 41000), base_url="http://127.0.0.1")

    def cashier(self, client=None):
        """A cashier who may close a shift but may not see the drawer's expected figures."""
        if not self.db.one("SELECT 1 FROM users WHERE username='cashier1'"):
            people.add_user(self.db, self.ctx, username="cashier1", full_name="كاشير", password=PW,
                            role_code="assistant")
        self.http_login("cashier1", PW, client)

    def test_the_cashier_gets_a_short_slip_without_the_expected_figures(self):
        self.cd.close(self.ctx, counted_cash=10000, note="تقفيل", shift_id=self.shift,
                      float_ack=True, float_left=5000)
        self.cashier()
        r = self.c.get(f"/shift-slip/{self.shift}")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("إيصال تسليم خزينة", r.text)
        self.assertIn("اللي اتعده في الخزينة", r.text)
        for hidden in ("المتوقع", "الفرق", "عجز", "المعدود"):
            self.assertNotIn(hidden, r.text)            # nothing the blind count hides

    def test_the_full_report_stays_for_the_owner_and_the_manager(self):
        self.cashier()
        r = self.c.get(f"/shift-report/{self.shift}")
        self.assertEqual(r.status_code, 403, r.text)     # the refusal that already existed stays
        self.http_login()
        self.assertEqual(self.c.get(f"/shift-report/{self.shift}").status_code, 200)

    def test_the_slip_names_what_is_handed_in(self):
        self.cd.close(self.ctx, counted_cash=10000, note="تقفيل", shift_id=self.shift,
                      float_ack=True, float_left=3000)
        self.cashier()
        r = self.c.get(f"/shift-slip/{self.shift}")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("بيتسلّم", r.text)
        self.assertIn("70.00", r.text)                  # 100.00 counted − 30.00 float = 70.00 handed in
        self.assertIn("30.00", r.text)
        self.assertIn("الفكة اللي فضلت", r.text)


    def test_the_slip_opens_only_through_the_full_reports_door_and_prints_itself(self):
        # another till or branch is refused by the same rule as /shift-report/ (cash._report_access, tested with
        # bound devices in test_drawer_per_device); here: the slip calls it, can be framed and loads print.js
        from pathlib import Path
        src = Path("app/api/app.py").read_text(encoding="utf-8")
        body = src[src.index("async def shift_slip_page(req):"):]
        body = body[:body.index("return Response(page")]
        self.assertIn("cash_mod._report_access(db, ctx, row)", body)
        self.assertIn('ctx.require("sales.read")', body)
        self.assertIn('<script src="/static/print.js"></script>', body)
        self.cd.close(self.ctx, counted_cash=10000, note="تقفيل", shift_id=self.shift,
                      float_ack=True, float_left=5000)
        self.http_login()
        r = self.c.get(f"/shift-slip/{self.shift}")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("frame-ancestors 'self'", r.headers["content-security-policy"])

    def test_a_shift_with_no_recorded_float_prints_no_made_up_zero(self):
        self.cd.close(self.ctx, counted_cash=10000, note="تقفيل", shift_id=self.shift,
                      float_ack=True, float_left=5000)
        with self.db.transaction():
            self.db.execute("UPDATE cash_shifts SET float_left=NULL WHERE id=?", (self.shift,))
        self.http_login()
        r = self.c.get(f"/shift-slip/{self.shift}")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("اللي اتعده في الخزينة", r.text)
        self.assertNotIn("الفكة اللي فضلت", r.text)
        self.assertNotIn("بيتسلّم", r.text)

    def test_the_close_screen_wires_the_slip_and_prints_it_for_a_blind_cashier(self):
        from pathlib import Path
        js = Path("app/web/app.js").read_text(encoding="utf-8")
        fn = js[js.index("const showClosed = (r) =>"):]
        fn = fn[:fn.index("const body = { shift_id: sh.id")]
        self.assertIn('app.querySelector("[data-slip]").addEventListener("click"', fn)
        self.assertIn('if (ME.permissions.includes("cash.see_expected")) printDoc("shift", r.id);', fn)
        self.assertIn("else printInFrame(slipUrl);", fn)


if __name__ == "__main__":
    unittest.main()
