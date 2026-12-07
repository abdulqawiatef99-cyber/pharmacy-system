"""Review full-2026-12-04, M-038 (P2): one supplier's statement did not add up. An early-payment discount is
stored with kind 'discount', which the statement's totals did not count as an adjustment, so the closing
balance included it while the adjustments line said 0: opening + purchases - payments + adjustments was
10,000 short of the closing balance. statements() (the monthly screen) already counted it.
Synthetic data only; fails on develop 3670561."""
from app.finance import reconcile
from app.procurement import suppliers as sup
from app.sales.service import local_today
from tests.test_suppliers import TestSuppliers


class TestStatementAddsUp(TestSuppliers):
    def test_an_early_discount_is_in_the_adjustments_line(self):
        self.buy()                                                  # 150.00 owed to the supplier
        self.cd.open(self.ctx, 20000)
        sup.pay(self.db, self.ctx, self.sid, 5000, "drawer")
        lid = self.db.one("SELECT id FROM supplier_ledger WHERE org_id=? AND supplier_id=? AND kind='payment'"
                          " ORDER BY rowid DESC LIMIT 1", (self.ctx.org_id, self.sid))["id"]
        reconcile.supplier_discount(self.db, self.ctx, self.sid, 1000, payment_id=lid)
        today = local_today().isoformat()
        st = sup.statement(self.db, self.ctx, self.sid, today, today)
        self.assertEqual((st["opening"], st["purchases"], st["payments"], st["adjustments"], st["closing"]),
                         (0, 15000, 5000, -1000, 9000))
        self.assertEqual(st["opening"] + st["purchases"] - st["payments"] + st["adjustments"], st["closing"])
        all_ = sup.statements(self.db, self.ctx, today, today)
        row = next(r for r in all_["rows"] if r["supplier_id"] == self.sid)
        self.assertEqual(row["adjustments"], -1000)                  # the monthly screen already counted it
        self.assertEqual(row["closing"], st["closing"])
