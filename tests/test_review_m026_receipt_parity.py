"""Review full-2026-12-04, M-026 (P2): the browser receipt (/receipt/<id>) and the direct thermal receipt
must read the same for the same sale. Two differences were left after the thermal half was fixed: the
wallet payment was «تحويل» on the page and «محفظة» on the paper, and an unsettled delivery's cash had no
«نقدي عند الاستلام» line on the page, so the printout read as if the cash had been paid.
Synthetic data only; fails on develop 3670561."""
from app.printing import escpos
from app.sales.service import Sales, return_window_days
from tests.test_owner_plan_priority_1_2 import PlanCase


def texts(lines):
    return "\n".join(f"{a} {b}" for _, a, b in lines)


class TestReceiptParity(PlanCase):
    def both(self, sale_id):
        page = self.c.get(f"/receipt/{sale_id}").text
        direct = texts(escpos.receipt_lines("صيدلية تجربة", Sales(self.db).get(self.ctx, sale_id), "اليوم",
                                            {"show_customer": True},
                                            return_days=return_window_days(self.db, self.ctx.org_id)))
        return page, direct

    def test_a_wallet_payment_has_the_same_name_on_both(self):
        self.call("POST", "/api/cash/open", 201, json={"opening_cash": 10000})
        sid = self.draft()
        d = self.line(sid, self.pan, units=2)
        done = self.complete(sid, [{"method": "transfer", "amount": d["total"],
                                    "channel_id": self.channel("transfer")}])
        page, direct = self.both(done["id"])
        self.assertIn("محفظة", direct)
        self.assertIn("محفظة", page)              # was «تحويل» on the page only

    def test_unsettled_delivery_cash_reads_the_same_on_both(self):
        self.call("POST", "/api/cash/open", 201, json={"opening_cash": 10000})
        sid = self.draft()
        self.call("PATCH", f"/api/sales/{sid}", json={"kind": "delivery",
                                                      "delivery": {"address": "شارع التجربة 7", "phone": "0100"}})
        d = self.line(sid, self.pan, units=2)
        done = self.complete(sid, [{"method": "cash", "amount": d["total"]}])
        self.assertEqual(done["delivery"]["status"], "out")          # the courier still carries the cash
        page, direct = self.both(done["id"])
        self.assertIn("نقدي عند الاستلام", direct)
        self.assertIn("نقدي عند الاستلام", page)  # the page used to print it as if it had been paid
