"""Review full-2026-12-04 M-028, re-cut: the rule review #324 M3 set is kept - anyone with sales.create may
settle another cashier's delivery, and the answer is a success - but the settlement is no longer silent. The
audit row names who settled and whose sale it was, and the owner is told when they differ. Synthetic data."""
from app.core import notify
from tests.test_api import H
from tests.test_review_324_money import _TwoUsers, _sell


class TestAnotherCashiersDeliveryIsRecorded(_TwoUsers):
    def delivery_alerts(self):
        return [n for n in notify.listing(self.db, self.ctx)["items"] if n["kind"] == "delivery"]

    def test_it_settles_and_the_owner_is_told_who_handed_the_cash(self):
        sale = _sell(self.s, self.ctx, self.pan, 2, kind="delivery", delivery={"phone": "0100"})
        _, c = self.staff("asst", "assistant")
        r = c.post(f"/api/sales/{sale['id']}/delivery", json={"status": "settled"},
                   headers={**H, "Idempotency-Key": "m028-1"})
        self.assertEqual(r.status_code, 200, r.text)              # #324 M3: the rule does not change
        alerts = self.delivery_alerts()
        self.assertEqual(len(alerts), 1)
        self.assertIn(str(sale["sale_no"]), str(alerts[0]))
        row = self.db.one("SELECT after_json FROM audit_log WHERE action='delivery.settled'"
                          " ORDER BY at DESC, rowid DESC LIMIT 1")
        self.assertIn('"settled_by_another": true', row["after_json"])
        self.assertIn('"sale_created_by"', row["after_json"])

    def test_settling_your_own_delivery_raises_no_alert(self):
        sale = _sell(self.s, self.ctx, self.pan, 2, kind="delivery", delivery={"phone": "0100"})
        self.http_login()                                    # the owner's own client, the sale's own cashier
        r = self.c.post(f"/api/sales/{sale['id']}/delivery", json={"status": "settled"},
                        headers={**H, "Idempotency-Key": "m028-2"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.delivery_alerts(), [])
