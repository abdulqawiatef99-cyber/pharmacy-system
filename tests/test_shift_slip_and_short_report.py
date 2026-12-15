"""Owner 14/12/2026: «التقرير كبير اوي — ده للمالك بس؟ المفروض تقرير الموظفين العاديين ميكونش فيه التفاصيل دي كلها».

Two papers, two readers:
- the closing report (`/shift-report/{id}`) stays the owner's and the manager's (`cash.see_expected`): expected
  cash, difference, refunds by channel, drawer openings, credit sales, discounts per seller;
- the hand-over slip (`/shift-slip/{id}`) is for whoever closes the shift: what he counted, the float he left and
  what he is handing in — no expected, no difference, no breakdown, so a blind count stays blind.
Synthetic data only."""
import unittest

from app.core import people
from tests.helpers import OWNER_PW
from tests.test_api import APICase, H
from app.sales.cash import CashDrawer

PW = "Staff-Pass-2026"


class TestShiftPapers(APICase):
    def setUp(self):
        super().setUp()
        self.cd = CashDrawer(self.db)
        self.shift = self.cd.open(self.ctx, 10000)

    def cashier(self):
        """A cashier who may close a shift but may not see the drawer's expected figures."""
        people.add_user(self.db, self.ctx, username="cashier1", full_name="كاشير", password=PW, role_code="assistant")
        self.http_login("cashier1", PW)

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
                      float_ack=True, float_left=5000)
        self.cashier()
        r = self.c.get(f"/shift-slip/{self.shift}")
        self.assertIn("بيتسلّم", r.text)
        self.assertIn("الفكة اللي فضلت", r.text)


if __name__ == "__main__":
    unittest.main()
