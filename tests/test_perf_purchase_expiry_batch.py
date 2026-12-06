"""M-036: the near-expiry check of a purchase invoice asks the database a fixed number of questions, however
many items the invoice has, and gives the figures the one-item functions give."""
import uuid
from datetime import date, timedelta

from app.catalog import service as cat
from app.db import new_id
from app.inventory import service as inv
from app.procurement.service import Procurement
from tests.test_u2_purchase_base import PurchaseBase


class ExpiryBatch(PurchaseBase):
    def setUp(self):
        super().setUp()
        self.items = []
        for k in range(12):
            it = cat.create_item(self.db, self.ctx, {"name_en": f"Batch Item {k}", "public_price": 1000})
            with self.db.transaction():
                inv.post_movement(self.db, self.ctx, item_id=it, qty_delta=5 + k, movement_type="opening")
                if k % 2:
                    inv.post_movement(self.db, self.ctx, item_id=it, qty_delta=-3 * k, movement_type="sale",
                                      ref_type="sale", ref_id=new_id(), allow_negative=True)
            self.items.append(it)
        self.proc = Procurement(self.db)

    def test_many_equals_one_by_one(self):
        ids = self.items + ["no-such-item"]
        many = self.proc._usage_many(self.ctx, ids, 90)
        shelf = self.proc._sellable_many(self.ctx, ids)
        for i in ids:
            self.assertEqual(many[i], self.proc._usage(self.ctx, i, 90), i)
            self.assertEqual(shelf[i], self.proc._sellable(self.ctx, i), i)

    def test_question_count_does_not_grow_with_items(self):
        exp = (date.today() + timedelta(days=300)).isoformat()
        inv_id = self.draft(qty=1, expiry=exp)
        for it in self.items[:-1]:
            self.p.add_line(self.ctx, inv_id, {"item_id": it, "qty": 4, "public_price": "10", "discount_pct": "20",
                                               "unit_net_price": "8", "batch_no": "B1", "expiry_date": exp}, None)
        d = self.p.get(self.ctx, inv_id)
        seen = []
        self.db.conn.set_trace_callback(seen.append)
        out = self.p._slow_before_expiry(self.ctx, d["invoice"], d["lines"])
        self.db.conn.set_trace_callback(None)
        self.assertGreaterEqual(len(d["lines"]), 12)
        self.assertLessEqual(len([q for q in seen if q.lstrip().upper().startswith("SELECT")]), 8, len(seen))
        self.assertIsInstance(out, list)
