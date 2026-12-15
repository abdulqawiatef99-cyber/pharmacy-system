"""Codex's two findings on 4fba5a3 (15/12/2026), each a case that was wrong before this patch.

1. The difference between the invoice's share before this period's returns and after them is a signed figure: a
   return can make the claim charge MORE. Two 19.00 items at 10.00 and 18.00, 19.00 paid at the counter and 19.00 on
   the account: the claim carries 16.50, the 10.00-cost item comes back for 19.00 cash, the counter's money goes back
   with it and the 18.00-cost item is left owing 18.50 - so the reversal is -2.00, not zero.
2. A return the claim leaves out of its measurement goes back into the lots that return actually took, replayed from
   the invoice's return history. The hospital's own lots carry their own cost (`hospital_lot_cost`), so putting the
   units back into whichever lot has room costs the reversal at another lot's cost.

Synthetic data only.
"""
from datetime import date

from app.inventory import hospital_store as hs
from app.sales.service import Sales
from tests.test_hikma_claim_reversal_method import DEC, ClaimCase, stamp


class TestAReturnCanMakeTheClaimChargeMore(ClaimCase):
    def test_the_cheap_item_back_for_cash_leaves_more_owed_and_the_reversal_is_negative(self):
        a = self.sold([{"method": "cash", "amount": 1900}, {"method": "credit", "amount": 1900}],
                      lines=[(self.cheap, 1), (self.dear, 1)])
        october = self.issued()
        self.assertEqual(october["due"], 1650)                 # 19.00 charged, its half margin 2.50
        self.refunded(a, 1, "cash", line=0)                    # the 10.00-cost item, 19.00 handed back at the counter
        nov = self.next_claim()
        # the 19.00 the counter gave back is no longer paid on the invoice, and the 18.00-cost item is what is left:
        # 19.00 - half of its 1.00 margin is 18.50, two pounds more than the claim carried
        self.assertEqual(nov["previous_returns"]["due"], -200)
        self.assertEqual(october["due"] - nov["previous_returns"]["due"], 1850)


class TestAnOldReturnGoesBackToItsOwnLots(ClaimCase):
    """The hospital's own lots carry their own cost, so one line can hold two costs: W1 at 10.00 and W2 at 18.00.
    Returns take the newest lot first, so the November return (which no claim reversed) took W2 and the December one
    took W1. Putting November's unit back into W1 - the lot with room - costs the reversal at 10.00 instead of 18.00."""

    def setUp(self):
        super().setUp()
        hs.set_enabled(self.db, self.ctx, True)
        hs.post_opening(self.db, self.ctx, [{"item_id": self.ward, "units": 2, "batch_no": "W1",
                                             "expiry_date": date(2027, 1, 1).isoformat(), "unit_cost": "10"}],
                        hs.new_ref())
        hs.post_opening(self.db, self.ctx, [{"item_id": self.ward, "units": 1, "batch_no": "W2",
                                             "expiry_date": date(2027, 6, 1).isoformat(), "unit_cost": "18"}],
                        hs.new_ref())

    def test_the_reversal_is_costed_from_the_lots_the_return_took(self):
        sid = self.draft(self.cust)
        Sales(self.db).set_details(self.ctx, sid, {"stock_owner": "hospital", "hikma_branch": "shibin"})
        self.line(sid, self.ward, units=3)
        ward = self.complete(sid, [{"method": "credit", "amount": 5700}])
        with self.db.transaction():
            self.db.execute("UPDATE sales SET completed_at=? WHERE id=?", (stamp("2026-10-11"), ward["id"]))
        self.assertEqual([(a["qty"], a["cost"]) for a in
                          self.db.all("SELECT a.qty_base qty, a.unit_cost cost FROM sale_allocations a"
                                      " JOIN sale_lines l ON l.id=a.sale_line_id WHERE l.sale_id=?"
                                      " ORDER BY a.rowid", (ward["id"],))],
                         [(2, "10.000000"), (1, "18.000000")])
        october = self.issued()
        self.assertEqual(october["hospital"]["due"], 950)      # 57.00 - 38.00 = 19.00 margin, its half
        self.refunded(ward, 1, "credit", day="2026-11-10")     # W2, the newest lot: no November claim reverses it
        self.refunded(ward, 1, "credit", day="2026-12-10")     # W1
        dec = self.next_claim(DEC)
        # what is left is one W1 unit at 10.00 and the November W2 unit at 18.00: 38.00 value, 28.00 cost, 5.00 due
        self.assertEqual(dec["previous_returns"]["due"], 450)
