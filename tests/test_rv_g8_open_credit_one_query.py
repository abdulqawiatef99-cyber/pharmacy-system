"""Review g-speed 8: the item health report counts open credit invoices for every item with a pack problem in one
grouped query (it ran one query per such item), with the same numbers as the per-item count."""
import unittest

from app.catalog import service as cat
from app.db import new_id
from app.reports import item_health as ih
from tests.helpers import DBTestCase


class TestOpenCreditOneQuery(DBTestCase):
    def setUp(self):
        super().setUp()
        self.bad = [cat.create_item(self.db, self.ctx, {"name_en": f"Credcheck {i} 10mg 21 tab", "pack_size": 6,
                                                         "base_unit_name": "شريط", "public_price": 6000 + i})
                    for i in range(6)]
        with self.db.transaction():
            self.owes, self.paid, self.no_ledger, self.minus = (self._customer(n) for n in "ABCD")
            self._ledger(self.owes, 500); self._ledger(self.owes, -200)            # still owes 300
            self._ledger(self.paid, 400); self._ledger(self.paid, -400)            # settled: 0
            self._ledger(self.minus, -50)                                          # in credit: -50
            b0, b1, b2, b3, b4, b5 = self.bad
            self._sale(self.owes, [b0, b1])                       # counted for b0 and b1
            self._sale(self.owes, [b0, b0])                       # two lines, same item: one invoice
            self._sale(self.owes, [b2], on_credit=0)              # not on credit
            self._sale(self.owes, [b2], status="draft")           # not completed
            self._sale(self.owes, [b2], status="voided")
            self._sale(self.paid, [b3])                           # customer owes nothing
            self._sale(self.no_ledger, [b3])                      # no ledger rows at all
            self._sale(self.minus, [b4])
            self._sale(None, [b4])                                # no customer
            self._sale(self.owes, [b5]); self._sale(self.owes, [b5]); self._sale(self.owes, [b5, b1])

    def _customer(self, name):
        cid = new_id()
        self.db.execute("INSERT INTO customers (id, org_id, name, credit_limit) VALUES (?,?,?,?)",
                        (cid, self.ctx.org_id, f"عميل {name}", 1000000))
        return cid

    def _ledger(self, cid, amount):
        self.db.execute("INSERT INTO customer_ledger (id, org_id, customer_id, amount, kind) VALUES (?,?,?,?,?)",
                        (new_id(), self.ctx.org_id, cid, amount, "credit_sale" if amount > 0 else "payment"))

    def _sale(self, cid, items, *, on_credit=100, status="completed"):
        sid = new_id()
        self.db.execute("INSERT INTO sales (id, org_id, branch_id, status, customer_id, on_credit, created_by)"
                        " VALUES (?,?,?,?,?,?,?)", (sid, self.ctx.org_id, self.ctx.branch_id, status, cid, on_credit,
                                                    self.ctx.user_id))
        for n, it in enumerate(items, 1):
            self.db.execute("INSERT INTO sale_lines (id, sale_id, org_id, line_no, item_id, qty_base)"
                            " VALUES (?,?,?,?,?,1)", (new_id(), sid, self.ctx.org_id, n, it))

    def _report(self):
        seen = []
        self.db.conn.set_trace_callback(seen.append)
        try:
            r = ih.item_health(self.db, self.ctx, key="pack_vs_name")
        finally:
            self.db.conn.set_trace_callback(None)
        return {x["item_id"]: x["open_credit"] for x in r["rows"]}, [q for q in seen if "customer_ledger" in q]

    def test_same_numbers_as_the_per_item_count(self):
        got, _ = self._report()
        self.assertEqual(set(got), set(self.bad))
        self.assertEqual(got, {i: ih.open_credit_sales(self.db, self.ctx, i) for i in self.bad})
        b0, b1, b2, b3, b4, b5 = self.bad
        self.assertEqual(got, {b0: 2, b1: 2, b2: 0, b3: 0, b4: 0, b5: 3})

    def test_one_query_for_all_items(self):
        _, ledger_queries = self._report()
        self.assertEqual(len(ledger_queries), 1, ledger_queries)


if __name__ == "__main__":
    unittest.main()
