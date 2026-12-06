"""M-022: finding a sale to return from by item code, barcode, customer phone or name starts from the item or the
customer, never from every completed sale of the pharmacy. Same answers as before, no full scan of a growing table."""
from app.sales.service import local_today  # noqa: F401  (keeps the import order of the sibling perf tests)
from tests.test_perf_queries import QueryRecorder
from tests.test_sales import SalesCase


class TestFindForReturnPlan(SalesCase):
    def setUp(self):
        super().setUp()
        self.cust = self.s.create_customer(self.ctx, name="عميل مرتجع", phone="01099990000", credit_limit=100000)
        self.sold = []
        for k in range(3):
            sid = self.s.create(self.ctx, self.cust if k == 2 else None)
            d = self.s.add_line(self.ctx, sid, self.pan, units=1)
            self.sold.append(self.s.complete(self.ctx, sid, paid_cash=d["total"],
                                             safety_decisions=self.ack_all(sid))["id"])
        self.code = self.db.one("SELECT code FROM items WHERE id=?", (self.pan,))["code"]
        with self.db.transaction():
            self.db.execute("INSERT INTO item_barcodes (org_id, barcode, item_id) VALUES (?,?,?)",
                            (self.ctx.org_id, "6221234567890", self.pan))

    def found(self, q):
        return {s["id"] for s in self.s.find_for_return(self.ctx, q)}

    def test_same_answers(self):
        if self.code:
            self.assertEqual(self.found(self.code), set(self.sold))
        self.assertEqual(self.found("6221234567890"), set(self.sold))
        self.assertEqual(self.found("01099990000"), {self.sold[2]})
        self.assertEqual(self.found("مرتجع"), {self.sold[2]})
        self.assertEqual(self.found("لا يوجد هذا"), set())

    def test_newest_first_and_limit(self):
        got = [s["id"] for s in self.s.find_for_return(self.ctx, "6221234567890", limit=2)]
        self.assertEqual(len(got), 2)
        self.assertEqual(got, [s["id"] for s in self.s.find_for_return(self.ctx, "6221234567890")][:2])

    def test_no_scan_of_every_sale(self):
        for q in ("6221234567890", "01099990000", "مرتجع"):
            with QueryRecorder(self.db) as rec:
                self.s.find_for_return(self.ctx, q)
            self.assertEqual([p for p, _ in rec.full_scans()], [], (q, rec.full_scans()))

    def test_sales_with_the_same_completed_at_keep_a_fixed_order(self):
        sid = self.s.create(self.ctx, self.cust)
        d = self.s.add_line(self.ctx, sid, self.pan, units=1)
        self.sold.append(self.s.complete(self.ctx, sid, paid_cash=d["total"],
                                         safety_decisions=self.ack_all(sid))["id"])
        with self.db.transaction():
            self.db.execute("UPDATE sales SET completed_at='2026-01-01T10:00:00.000Z' WHERE id IN (?,?,?,?)",
                            tuple(self.sold))
        want = sorted(self.sold, reverse=True)
        for q in ("6221234567890", "01099990000"):
            got = [s["id"] for s in self.s.find_for_return(self.ctx, q)]
            self.assertEqual(got, [i for i in want if i in got], q)
            top = self.s.find_for_return(self.ctx, q, limit=1)
            self.assertEqual([s["id"] for s in top], [got[0]], q)
        self.assertEqual([s["id"] for s in self.s.find_for_return(self.ctx, "6221234567890")], want)
        self.assertEqual([s["id"] for s in self.s.find_for_return(self.ctx, "01099990000")],
                         [i for i in want if i in (self.sold[2], self.sold[3])])
