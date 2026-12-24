"""Codex P2 (reviews/codex-audits-2026-12-10.md, section 4; app/api/app.py:142, 657, 1727): a supplier payment
sent by a client that sends no Idempotency-Key was posted twice, because the supplier-payment route was not in the
list of money POSTs that get a key made from their own content. Two identical submits now take the money once.
Synthetic data only."""
from tests.test_api import APICase, H


class TestUnkeyedSupplierPayment(APICase):
    def setUp(self):
        super().setUp()
        self.http_login()
        self.sup = self.db.one("SELECT id FROM suppliers WHERE org_id=?", (self.ctx.org_id,))["id"]
        self.body = {"amount": 5000, "method": "cash", "note": "دفعة مقدمة متفق عليها"}

    def post(self, **body):
        return self.c.post(f"/api/suppliers/{self.sup}/pay", json={**self.body, **body}, headers=H)

    def payments(self):
        return self.db.one("SELECT count(*) FROM supplier_ledger WHERE kind='payment'")[0]

    def test_two_quick_submits_take_the_money_once(self):
        first = self.post()
        self.assertEqual(first.status_code, 200, first.text)
        second = self.post()
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(second.headers.get("Idempotent-Replay"), "true", second.text)
        self.assertEqual(second.json(), first.json())
        self.assertEqual(self.payments(), 1)
        self.assertEqual(self.db.one("SELECT count(*) FROM audit_log WHERE action LIKE 'supplier.pay%'")[0], 1)

    def test_a_payment_with_another_reason_is_not_held_back(self):
        self.assertEqual(self.post().status_code, 200)
        asked = self.post(note="دفعة تانية متفق عليها")      # not answered as the first one sent again: the same sum within a day is asked about
        self.assertEqual((asked.status_code, asked.json()["error"]["code"]), (409, "payment_twice"), asked.text)
        self.assertEqual(self.post(second_of=asked.json()["error"]["details"]["payment_id"], second_why="دفعة تانية متفق عليها").status_code, 200)
        self.assertEqual(self.payments(), 2)
