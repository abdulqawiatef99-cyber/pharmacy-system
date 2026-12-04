"""M-011: approving a count never touches a hospital-owned lot and never blocks on it. Synthetic data only."""
from datetime import timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.core.errors import Conflict, ValidationFailed
from app.inventory import service as inv
from app.inventory.counting import Counting
from app.sales.service import local_today
from tests.helpers import DBTestCase


class TestM011(DBTestCase):
    def setUp(self):
        super().setUp()
        self.cnt = Counting(self.db)
        self.i = cat.create_item(self.db, self.ctx, {"name_en": "Zetafen 100mg 20 tab", "pack_size": 1, "public_price": 1000})

    def lot(self, no, qty, owner=None):
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, self.i, no, (local_today() + timedelta(days=300)).isoformat())
            if owner:
                self.db.execute("UPDATE batches SET owner=? WHERE id=?", (owner, b))
            inv.post_movement(self.db, self.ctx, item_id=self.i, qty_delta=qty, batch_id=b,
                              movement_type="opening", unit_cost=Decimal("2"))
        return b

    def qty(self, b):
        return inv.batch_qty(self.db, self.ctx.org_id, self.ctx.branch_id, self.i, b)

    def one(self, qty_h=0, extra=None):
        h = self.lot("H1", 10, owner="hospital")
        sid = self.cnt.create(self.ctx, title="جرد", scope="items", item_ids=[self.i])
        self.cnt.record(self.ctx, sid, item_id=self.i, qty=qty_h, batch_id=h)   # recording stays allowed (rv_b7 pins it)
        return h, sid

    def test_count_by_batch_never_writes_off_hospital_lot(self):
        h, sid = self.one(0)
        self.cnt.approve(self.ctx, sid, shortage_reason="lost")
        self.assertEqual(self.qty(h), 10, "hospital lot written off as lost by a batch count")

    def test_hospital_line_skipped_not_blocking_and_reported(self):
        h, sid = self.one(0)
        p = self.lot("P1", 10)
        self.cnt.record(self.ctx, sid, item_id=self.i, qty=7, batch_id=p)
        rep = self.cnt.approve(self.ctx, sid, shortage_reason="lost")
        self.assertEqual(self.qty(h), 10)
        self.assertEqual(self.qty(p), 7)
        self.assertEqual(rep["adjustment_lines"], 1)
        self.assertEqual(len(rep["skipped_hospital_lines"]), 1)
        self.assertEqual(rep["skipped_hospital_lines"][0]["item_id"], self.i)
        self.assertEqual(rep["skipped_hospital_lines"][0]["batch_key"], h)
        self.assertIn("المستشفى", rep["skipped_hospital_message"])

    def test_hospital_surplus_not_posted(self):
        h, sid = self.one(15)
        rep = self.cnt.approve(self.ctx, sid, shortage_reason="lost")
        self.assertEqual(self.qty(h), 10)
        self.assertEqual(rep["adjustment_lines"], 0)

    def test_exact_count_of_hospital_lot_fine(self):
        h, sid = self.one(10)
        p = self.lot("P1", 10)
        self.cnt.record(self.ctx, sid, item_id=self.i, qty=10, batch_id=p)
        rep = self.cnt.approve(self.ctx, sid, shortage_reason="lost")
        self.assertEqual(self.qty(h), 10)
        self.assertEqual(self.qty(p), 10)
        self.assertEqual(len(rep["skipped_hospital_lines"]), 1)

    def test_recount_of_hospital_lot_fine(self):
        h, sid = self.one(0)
        self.cnt.record(self.ctx, sid, item_id=self.i, qty=10, batch_id=h, recount=True)
        self.cnt.approve(self.ctx, sid, shortage_reason="lost")
        self.assertEqual(self.qty(h), 10)

    def test_pharmacy_lot_count_still_works(self):
        p = self.lot("P1", 10)
        sid = self.cnt.create(self.ctx, title="جرد", scope="items", item_ids=[self.i])
        self.cnt.record(self.ctx, sid, item_id=self.i, qty=7, batch_id=p)
        rep = self.cnt.approve(self.ctx, sid, shortage_reason="lost")
        self.assertEqual(self.qty(p), 7)
        self.assertEqual(rep["skipped_hospital_lines"], [])
