"""A paper of the receipt printer says what its page says. The closing report on the roll left out the line that explains a
shortage: a courier's cash recorded by mistake and corrected to credit after the shift was closed. The return slip wrote the
day of the sale the year first, its page the day first. Synthetic data."""
import html
import re
from datetime import timedelta
from decimal import Decimal

from app.inventory import service as inv
from app.printing import documents as docs, settings as rs
from app.sales import delivery_credit as dc
from app.sales.cash import CashDrawer
from app.sales.service import Sales, local_today
from tests.test_api import APICase


class TestThePaperSaysWhatItsPageSays(APICase):
    def setUp(self):
        super().setUp()
        self.sales, self.cd, self.cfg = Sales(self.db), CashDrawer(self.db), rs.get(self.db, self.ctx.org_id)
        with self.db.transaction():
            batch = inv.get_or_create_batch(self.db, self.ctx, self.pan, "B1", (local_today() + timedelta(days=400)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=self.pan, qty_delta=20, batch_id=batch, movement_type="purchase",
                              unit_cost=Decimal("15"))
        self.cd.open(self.ctx, 10000)
        self.http_login()

    def sell(self, customer=None, **details):
        sid = self.sales.create(self.ctx, customer)
        d = self.sales.add_line(self.ctx, sid, self.pan, units=2)
        if details:
            d = self.sales.set_details(self.ctx, sid, details)
        return self.sales.complete(self.ctx, sid, payments=[{"method": "cash", "amount": d["total"]}])

    @staticmethod
    def paper(rows):
        return "\n".join(f"{a} {b}" for _, a, b in rows)

    def test_a_shortage_that_a_corrected_delivery_explains(self):
        customer = self.sales.create_customer(self.ctx, name="Synthetic customer", credit_limit=1_000_000)
        d = self.sell(customer, kind="delivery", delivery={"phone": "0100", "courier": "Synthetic courier"})
        self.sales.delivery_status(self.ctx, d["id"], "settled")
        shift = self.open_shift_id()
        self.cd.close(self.ctx, 10000, "المبلغ لم يصل", float_ack=True)
        dc.to_credit(self.db, self.ctx, d["id"], "عميل آجل والفاتورة حُفظت نقدي بالخطأ")
        paper = self.paper(docs.shift_rows("Synthetic", self.cd.report(self.ctx, shift), self.cfg))
        said = [html.unescape(x).strip() for x in
                re.findall(r"<td>(?:<small>)?([^<]*[؀-ۿ][^<]*)", self.c.get(f"/shift-report/{shift}").text)]
        why = f"من الفرق: مبلغ توصيل الفاتورة {d['sale_no']} سُجّل بالخطأ ثم صُحّح إلى آجل"
        self.assertIn(why, said)
        self.assertEqual([x for x in said if x not in paper], [])
        self.assertIn(f"{why} 40.00", paper)

    def test_the_day_first_on_the_return_slip(self):
        d = self.sell()
        back = self.sales.return_items(self.ctx, d["id"], {d["lines"][0]["id"]: 1}, refund_method="cash", reason="تجربة")
        paper = self.paper(docs.return_rows("Synthetic", self.sales.return_receipt(self.ctx, back["return_id"]), self.cfg))
        day = re.search(r"بيعت <bdi dir='ltr'>([^<]+)</bdi>", self.c.get(f"/return-receipt/{back['return_id']}").text).group(1)
        self.assertRegex(day, r"^\d\d/\d\d/\d{4}$")
        self.assertIn(f"بيعت {day}", paper)

    def test_a_count_that_is_no_number_is_one_label(self):
        size = "&size=60x40"
        one = self.c.get(f"/labels?items={self.pan}:1{size}")
        self.assertEqual(one.status_code, 200)
        self.assertEqual(self.c.get(f"/labels?items={self.pan}:²{size}").text, one.text)       # it answered 500 (issue 293)


if __name__ == "__main__":
    import unittest
    unittest.main()
