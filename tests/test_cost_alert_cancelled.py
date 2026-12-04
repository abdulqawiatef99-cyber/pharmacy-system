"""Review c-purchasing 6: the «سعر شراء زاد» alert compared with the last purchase even when that invoice was
cancelled. Synthetic data only."""
from datetime import date, timedelta

from app.core import notify
from tests.test_u2_purchase_base import PurchaseBase


class TestCostAlertSkipsCancelled(PurchaseBase):
    def approve(self, net):
        inv_id = self.draft(qty=5, expiry=(date.today() + timedelta(days=700)).isoformat())
        line = self.p.get(self.ctx, inv_id)["lines"][0]
        d = self.p.update_line(self.ctx, inv_id, line["id"], {"public_price": 1000, "unit_net_price": net}, None)
        self.p.approve(self.ctx, inv_id, d["invoice"]["version"])
        return inv_id

    def alerts(self):
        return [n for n in notify.listing(self.db, self.ctx)["items"] if n["kind"] == "cost_increase"]

    def test_a_cancelled_invoice_is_not_the_last_price(self):
        self.approve(800)                                  # the real last price: 8.00
        wrong = self.approve(950)                          # a wrong invoice: 9.50 (alerts, rightly)
        self.assertEqual(len(self.alerts()), 1)
        d = self.p.get(self.ctx, wrong)
        self.p.cancel(self.ctx, wrong, "فاتورة غلط اتلغت", d["invoice"]["version"])
        self.approve(900)                                  # 9.00: above the real 8.00, below the cancelled 9.50
        self.assertEqual(len(self.alerts()), 2)
