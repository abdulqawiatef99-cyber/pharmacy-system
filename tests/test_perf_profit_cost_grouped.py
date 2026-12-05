"""M-054: the profit report adds the cost up per distinct unit cost in SQL, not per allocation row in Python.
The number must stay exactly what the row-by-row sum gave."""
from decimal import ROUND_HALF_UP, Decimal
from datetime import timedelta

from app.finance import expenses
from app.sales.service import local_today
from tests.test_sales import SalesCase


class ProfitCostGrouped(SalesCase):
    def _sell(self, n):
        for _ in range(n):
            sid = self.s.create(self.ctx, None)
            d = self.s.add_line(self.ctx, sid, self.pan, units=1)
            self.s.complete(self.ctx, sid, paid_cash=d["total"], safety_decisions=self.ack_all(sid))

    def test_cost_is_same_as_row_by_row_and_reads_fewer_rows(self):
        self._sell(6)
        today = local_today().isoformat()
        frm = (local_today() - timedelta(days=1)).isoformat()
        rows = self.db.all("SELECT a.unit_cost, a.qty_base - a.returned_qty q FROM sale_allocations a")
        self.assertGreaterEqual(len(rows), 6)
        ref = sum((Decimal(r["unit_cost"]) * r["q"] * 100 for r in rows if r["unit_cost"] is not None), Decimal(0))
        expected = int(ref.to_integral_value(ROUND_HALF_UP))
        seen = []
        real_all = self.db.all

        def spy(sql, params=()):
            out = real_all(sql, params)
            if "sale_allocations" in sql:
                seen.append(len(out))
            return out
        self.db.all = spy
        try:
            out = expenses.profit(self.db, self.ctx, frm, today)
        finally:
            del self.db.all
        self.assertEqual(out["cost"], expected)
        distinct = len({r["unit_cost"] for r in rows})
        self.assertLessEqual(max(seen), distinct, (seen, distinct))
