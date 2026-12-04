"""M-058 (review full-2026-12-04): a money transfer, an owner withdrawal and an account count are protected
from a double submit even when the client sends no Idempotency-Key, as cash payouts and supplier returns are."""
from app.sales.cash import CashDrawer
from tests.test_api import APICase, H


class TestMoneyOnce(APICase):
    def _accounts(self):
        r = self.c.get("/api/money/accounts", headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        return [a["id"] for a in r.json()["accounts"]]

    def test_two_identical_transfers_without_a_key_move_the_money_once(self):
        self.http_login()
        CashDrawer(self.db).open(self.ctx, 10000)             # a cash transfer needs the drawer's open shift
        ids = self._accounts()                                # [drawer, treasury, ...]
        body = {"from": ids[0], "to": ids[1], "amount": 500, "note": "اختبار"}
        first = self.c.post("/api/money/transfer", json=body, headers=H)
        self.assertEqual(first.status_code, 201, first.text)
        again = self.c.post("/api/money/transfer", json=body, headers=H)
        self.assertEqual(again.status_code, 201, again.text)  # the recorded answer, not a second move
        self.assertEqual(CashDrawer(self.db).summary(self.ctx)["expected_cash"], 9500)

    def test_two_identical_owner_withdrawals_move_the_money_once(self):
        self.http_login()
        CashDrawer(self.db).open(self.ctx, 10000)
        body = {"account": "drawer", "amount": 300, "kind": "owner_withdrawal", "note": "سحب تجربة"}
        self.assertEqual(self.c.post("/api/money/owner", json=body, headers=H).status_code, 201)
        self.assertEqual(self.c.post("/api/money/owner", json=body, headers=H).status_code, 201)
        self.assertEqual(CashDrawer(self.db).summary(self.ctx)["expected_cash"], 9700)

    def test_two_identical_account_counts_are_recorded_once(self):
        self.http_login()
        created = self.c.post("/api/money/accounts", json={"name": "حساب تجربة", "kind": "bank"}, headers=H)
        self.assertEqual(created.status_code, 201, created.text)
        aid = created.json()["id"]
        body = {"counted": 1000, "reason": "جرد"}
        self.assertEqual(self.c.post(f"/api/money/accounts/{aid}/count", json=body, headers=H).status_code, 201)
        self.assertEqual(self.c.post(f"/api/money/accounts/{aid}/count", json=body, headers=H).status_code, 201)
        n = self.db.one("SELECT count(*) n FROM money_counts WHERE account_id=?", (aid,))["n"]
        self.assertEqual(n, 1)
