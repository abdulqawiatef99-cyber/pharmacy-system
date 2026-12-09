"""A drawer amount above 1,000,000 EGP is refused at every drawer entry point (OWNER_RULES 7: an impossible
money entry is refused, not warned about; ADR-018).

Before: `CashDrawer.open` took any non-negative whole number. A scanner sends the barcode and Enter, so a pack
read while the opening-balance box had the focus opened the shift with 6221234567890.00 EGP: a shift cannot be
un-opened, its expected cash was wrong by that much and the close reported the whole of it as a shortage. The
deposit and the counted amount had no ceiling either."""
from app.core.errors import ValidationFailed
from app.sales.cash import CashDrawer
from tests.helpers import DBTestCase

BARCODE_AS_MONEY = 6221234567890 * 100        # the screen turns the pounds typed into piasters
DRAWER_MAX = 100_000_000                      # 1,000,000 EGP, as app.sales.cash.DRAWER_MAX


class TestDrawerAmountCeiling(DBTestCase):
    def setUp(self):
        super().setUp()
        self.cd = CashDrawer(self.db)

    def shifts(self) -> int:
        return self.db.one("SELECT count(*) n FROM cash_shifts WHERE org_id=?", (self.ctx.org_id,))["n"]

    def refused(self, fn, *a, **kw):
        with self.assertRaises(ValidationFailed) as e:
            fn(*a, **kw)
        self.assertEqual(e.exception.code, "amount_too_large")
        self.assertEqual(e.exception.details["limit"], DRAWER_MAX)
        self.assertIn("1,000,000", str(e.exception))                 # the sentence names the ceiling in pounds

    def test_opening_balance_above_the_ceiling_opens_no_shift(self):
        self.refused(self.cd.open, self.ctx, BARCODE_AS_MONEY)
        self.refused(self.cd.open, self.ctx, DRAWER_MAX + 1)
        self.assertEqual(self.shifts(), 0)
        sid = self.cd.open(self.ctx, DRAWER_MAX)                     # the ceiling itself is still a number
        self.assertEqual(self.cd.summary(self.ctx, sid)["expected_cash"], DRAWER_MAX)

    def test_opening_balance_true_is_not_one_piaster(self):
        with self.assertRaises(ValidationFailed):
            self.cd.open(self.ctx, True)
        self.assertEqual(self.shifts(), 0)

    def test_deposit_and_payout_above_the_ceiling_move_nothing(self):
        self.cd.open(self.ctx, 50000)
        for kind in ("deposit", "payout"):
            self.refused(self.cd.movement, self.ctx, DRAWER_MAX + 1, kind, "سبب للتجربة")
        self.assertEqual(self.db.one("SELECT count(*) n FROM cash_movements")["n"], 0)
        self.cd.movement(self.ctx, 20000, "deposit", "فكة من الخزينة الرئيسية")
        self.assertEqual(self.cd.summary(self.ctx)["expected_cash"], 70000)

    def test_counted_cash_above_the_ceiling_leaves_the_shift_open(self):
        sid = self.cd.open(self.ctx, 50000)
        self.refused(self.cd.close, self.ctx, counted_cash=DRAWER_MAX + 1, float_left=0, handover=False)
        # the note counts on the screen: 100,000 notes of 200 is 20,000,000 EGP
        self.refused(self.cd.close, self.ctx, denominations={"20000": 100000}, float_left=0, handover=False)
        self.assertEqual(self.db.one("SELECT status FROM cash_shifts WHERE id=?", (sid,))["status"], "open")
        self.assertIsNone(self.db.one("SELECT 1 FROM audit_log WHERE action='cash.shift_close'"))

    def test_counted_cash_true_or_false_closes_nothing(self):
        sid = self.cd.open(self.ctx, 0)
        for value in (True, False):                                  # true is not 1 piaster, false is not an empty drawer
            with self.assertRaises(ValidationFailed):
                self.cd.close(self.ctx, counted_cash=value, float_left=0, handover=False, float_ack=True,
                              note="تجربة قفل")
        self.assertEqual(self.db.one("SELECT status FROM cash_shifts WHERE id=?", (sid,))["status"], "open")
        self.assertIsNone(self.db.one("SELECT 1 FROM audit_log WHERE action IN ('cash.shift_close','money.shift_close')"))
        self.assertIsNone(self.db.one("SELECT 1 FROM money_movements WHERE kind='shift_close'"))


if __name__ == "__main__":
    import unittest
    unittest.main()
