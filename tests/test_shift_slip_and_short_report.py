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

from tests.test_api import APICase, H, approval_headers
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

    def cashier_closes(self, float_left=5000, client=None):
        """The cashier closes the shift himself, at this till, the way the screen does: the cash he moves out is
        received by the owner, who types his PIN (the existing approval for «استلام نقدية الشيفت»)."""
        c = client or self.c
        body = {"shift_id": self.shift, "counted_cash": 10000, "note": "تقفيل", "float_ack": True,
                "float_left": float_left}
        people.set_pin(self.db, self.ctx, self.ctx.user_id, "9753")
        headers = approval_headers(c, self.ctx.user_id, "9753", "cash.manage", "/api/cash/close", "POST",
                                   payload=body)
        r = c.post("/api/cash/close", json=body, headers=headers)
        self.assertIn(r.status_code, (200, 201), r.text)

    def test_the_cashier_gets_a_short_slip_without_the_expected_figures(self):
        self.cashier()
        self.cashier_closes()
        r = self.c.get(f"/shift-slip/{self.shift}")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("إيصال تسليم خزينة", r.text)
        self.assertIn("ما عُدّ في الخزينة", r.text)
        for hidden in ("المتوقع", "الفرق", "عجز", "المعدود"):
            self.assertNotIn(hidden, r.text)            # nothing the blind count hides

    def test_the_full_report_stays_for_the_owner_and_the_manager(self):
        self.cashier()
        r = self.c.get(f"/shift-report/{self.shift}")
        self.assertEqual(r.status_code, 403, r.text)     # the refusal that already existed stays
        self.http_login()
        self.assertEqual(self.c.get(f"/shift-report/{self.shift}").status_code, 200)

    def test_the_slip_names_what_is_handed_in(self):
        self.cashier()
        self.cashier_closes(float_left=3000)
        r = self.c.get(f"/shift-slip/{self.shift}")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("المبلغ المسلَّم", r.text)
        self.assertIn("70.00", r.text)                  # 100.00 counted − 30.00 float = 70.00 handed in
        self.assertIn("30.00", r.text)
        self.assertIn("الفكة المتروكة", r.text)


    def test_the_slip_is_framed_for_printing_and_loads_print_js(self):
        self.cd.close(self.ctx, counted_cash=10000, note="تقفيل", shift_id=self.shift,
                      float_ack=True, float_left=5000)
        self.http_login()
        r = self.c.get(f"/shift-slip/{self.shift}")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("frame-ancestors 'self'", r.headers["content-security-policy"])
        self.assertIn('<script src="/static/print.js"></script>', r.text)

    def test_a_colleague_at_the_same_till_does_not_read_the_closers_slip(self):
        self.cd.close(self.ctx, counted_cash=10000, note="تقفيل", shift_id=self.shift,
                      float_ack=True, float_left=5000)    # the owner closed it
        self.cashier()                                    # same till, may not see the drawer's figures
        r = self.c.get(f"/shift-slip/{self.shift}")
        self.assertEqual(r.status_code, 403, r.text)
        self.assertNotIn("ما عُدّ", r.text)

    def test_a_cashier_whose_sales_read_is_closed_gets_no_slip(self):
        self.cashier()
        self.cashier_closes()                             # his own close: allowed with sales.read
        self.assertEqual(self.c.get(f"/shift-slip/{self.shift}").status_code, 200)
        uid = self.db.one("SELECT id FROM users WHERE username='cashier1'")["id"]
        people.set_exception(self.db, self.ctx, uid, "sales.read", "deny")
        self.cashier()
        r = self.c.get(f"/shift-slip/{self.shift}")
        self.assertEqual(r.status_code, 403, r.text)      # the same refusal as /shift-report/
        self.assertNotIn("ما عُدّ", r.text)

    def test_a_cashier_at_another_bound_till_gets_no_slip(self):
        from dataclasses import replace
        from app.api.app import create_app
        from app.purchasing.service import Purchasing
        self.cd.close(self.ctx, counted_cash=10000, note="تقفيل", shift_id=self.shift,
                      float_ack=True, float_left=5000)
        settings = replace(self.s, allowed_hosts=("main-fixture",))
        app = create_app(self.db, settings, Purchasing(self.db, settings))
        main = TestClient(app, client=("127.0.0.1", 41000), base_url="http://127.0.0.1")
        sub = TestClient(app, base_url="http://main-fixture:8765", client=("192.0.2.2", 41001))
        self.http_login(client=main)
        self.http_login(client=sub)
        r = main.post("/api/settings/registers", json={"name": "الجهاز الفرعي"}, headers=H)
        self.assertEqual(r.status_code, 201, r.text)
        b = sub.post("/api/settings/registers/bind", json={"register_id": r.json()["id"]}, headers=H)
        self.assertEqual(b.status_code, 200, b.text)
        self.cashier(sub)                                 # the cashier at the other, bound till
        got = sub.get(f"/shift-slip/{self.shift}")
        self.assertEqual(got.status_code, 403, got.text)
        self.assertNotIn("ما عُدّ", got.text)

    def test_no_recorded_float_prints_no_made_up_zero(self):
        from app.api.app import shift_slip_rows
        old = shift_slip_rows(10000, None)                # a shift closed before the float was recorded
        self.assertIn("100.00", old)
        self.assertNotIn("الفكة المتروكة", old)
        self.assertNotIn("المبلغ المسلَّم", old)
        self.assertNotIn("0.00<", old.replace("100.00<", ""))
        now = shift_slip_rows(10000, 3000)
        self.assertIn("30.00", now)
        self.assertIn("70.00", now)
        self.assertIn("ما زال مفتوحًا", shift_slip_rows(None, None))

    def test_the_close_screen_wires_the_slip_and_prints_it_for_a_blind_cashier(self):
        from pathlib import Path
        js = Path("app/web/app.js").read_text(encoding="utf-8")
        fn = js[js.index("const showClosed = (r) =>"):]
        fn = fn[:fn.index("const body = { shift_id: sh.id")]
        self.assertIn('app.querySelector("[data-slip]").addEventListener("click"', fn)
        self.assertIn('if (ME.permissions.includes("cash.see_expected")) printDoc("shift", r.id);', fn)
        self.assertIn("else printDoc(\"shift-slip\", r.id);", fn)      # owner 20/12: on the printer, not a page


if __name__ == "__main__":
    unittest.main()
