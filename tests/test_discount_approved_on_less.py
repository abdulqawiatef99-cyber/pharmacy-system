"""A percent approved on the whole invoice is approved on the invoice as it stood. Goods added after it: the payment asks once more,
as it does after a line is removed, and as more units of a discounted line do. Synthetic data only."""
from app.core import people
from tests.clockpin import pinned_day
from tests.test_approval_says_what import Box
from tests.test_cashier_acceptance import T

load_tests = pinned_day(T)


class Grown(Box):
    def setUp(self):
        super().setUp()
        self.small, self.dear = self.item("Small Syrup", 9000), self.item("Dear Syrup", 50000)
        self.sid = self.s.create(self.actx)
        self.add(self.small, 1)

    def add(self, item, units):
        r = self.send("POST", f"/api/sales/{self.sid}/lines", {"item_id": item, "units": units})
        self.assertEqual(r.status_code, 200, r.text)                       # the scan itself is never stopped
        return r.json()

    def approved(self, method, path, body, right="discount"):
        d = self.refused(self.send(method, path, body), right)
        r = self.send(method, path, body, key=f"k{self.n}", token=self.approve(d)["token"])
        self.assertEqual(r.status_code, 200, r.text)
        return d, r.json()

    def pay(self, draft):
        return "POST", f"/api/sales/{self.sid}/complete", {"payments": [{"method": "cash", "amount": draft["cash_total"]}], "version": draft["version"], "request_id": f"r{self.n}"}

    def discount(self, **body):
        return self.approved("PUT", f"/api/sales/{self.sid}/invoice-discount", body)[1]

    def test_goods_added_after_the_approval_ask_once_more_at_the_payment(self):
        self.discount(bp=2000)
        self.add(self.dear, 5)
        draft = self.add(self.dear, 5)                                      # the same item again, on its line
        self.assertEqual((draft["subtotal"], draft["discount_total"]), (509000, 101800))
        d, done = self.approved(*self.pay(draft))
        self.assertIn("1018.00", d["label"].replace(",", ""))             # what is given away now, in front of whoever types his PIN
        self.assertIn(("إجمالي الفاتورة", "4,072.00 ج"), self.said(d))
        self.assertEqual((done["status"], done["discount_total"]), ("completed", 101800))

    def test_nothing_is_asked_when_nothing_was_added(self):
        self.assertEqual(self.send(*self.pay(self.discount(bp=2000))).status_code, 200)

    def test_a_sum_in_pounds_gives_away_what_it_gave(self):
        self.discount(amount=1800)
        draft = self.add(self.dear, 10)
        self.assertEqual(draft["discount_total"], 1800)
        self.assertEqual(self.send(*self.pay(draft)).status_code, 200)

    def test_a_percent_within_his_own_limit_asks_for_nobody(self):
        people.set_discount(self.db, self.ctx, self.asst, 500)
        self.assertEqual(self.send("PUT", f"/api/sales/{self.sid}/invoice-discount", {"bp": 500}).status_code, 200)
        self.assertEqual(self.send(*self.pay(self.add(self.dear, 10))).status_code, 200)
