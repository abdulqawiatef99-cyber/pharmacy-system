"""Review a-money 5: cash that leaves the drawer for an old E-Stock invoice's return, and the kept change given back
by the return that empties an invoice, show in the shift report's returns (count, total, lines); the drawer's
figures stay as they were. Synthetic data only."""
from app.sales.cash import CashDrawer
from tests.test_estock_returns import _Base
from tests.test_sales import SalesCase


def _cash_lines(rep):
    return [(p["method"], p["amount"], p.get("kind")) for p in rep["refund_payments"] if p["method"] == "cash"]


class TestEStockReturnInShift(_Base):
    def test_estock_cash_refund_is_a_return_of_the_shift(self):
        cd = CashDrawer(self.db)
        sid = cd.summary(self.ctx)["id"]
        before = cd.summary(self.ctx)["expected_cash"]
        r = self.ret({"2": 7})                                # 5.00 of it in cash from the drawer
        self.assertEqual(r["parts"]["cash"], 500)
        self.assertEqual(cd.summary(self.ctx)["expected_cash"], before - 500)       # amounts unchanged
        rep = cd.report(self.ctx, sid)
        self.assertEqual(rep["returns_count"], 1)
        self.assertEqual(rep["returns_by_method"]["cash"]["total"], 500)
        self.assertEqual(rep["returns_total"], 500)
        self.assertEqual(_cash_lines(rep), [("cash", 500, "estock_return")])
        line = rep["refund_payments"][0]
        self.assertEqual(line["return_id"], r["return_id"])
        self.assertIn("إي ستوك", line["note"])
        self.assertEqual(_cash_lines(cd.summary(self.ctx)), [("cash", 500, "estock_return")])


class TestKeptChangeBackInShift(SalesCase):
    def setUp(self):
        super().setUp()
        self.cust = self.s.create_customer(self.ctx, name="عميل تجربة", phone="01000000077")
        self.cd = CashDrawer(self.db)

    def keep(self, cust, kept=100):
        sid = self.s.create(self.ctx, cust)
        d = self.s.add_line(self.ctx, sid, self.pan, units=1)
        self.s.complete(self.ctx, sid, paid_cash=d["total"], safety_decisions=self.ack_all(sid), change_to_credit=kept)
        return sid, d

    def test_kept_change_given_back_shows_with_its_return(self):
        sid, d = self.keep(self.cust)                         # 19.00, 1.00 kept as his credit
        shift = self.cd.summary(self.ctx)["id"]
        before = self.cd.summary(self.ctx)["expected_cash"]
        r = self.s.return_items(self.ctx, sid, {d["lines"][0]["id"]: 1}, refund_method="cash", reason="test")
        self.assertEqual((r["refund"], r["change_back"]), (1900, 100))
        self.assertEqual(self.cd.summary(self.ctx)["expected_cash"], before - 2000)  # amounts unchanged
        rep = self.cd.report(self.ctx, shift)
        self.assertEqual(rep["returns_count"], 1)              # part of that return, not one more
        self.assertEqual(rep["returns_by_method"]["cash"]["count"], 1)
        self.assertEqual(rep["returns_by_method"]["cash"]["total"], 2000)   # all the cash that left for it
        self.assertEqual(sorted(_cash_lines(rep), key=str),
                         sorted([("cash", 1900, None), ("cash", 100, "kept_change_back")], key=str))
        back = next(p for p in rep["refund_payments"] if p.get("kind") == "kept_change_back")
        self.assertEqual((back["sale_id"], back["return_id"]), (sid, r["return_id"]))
