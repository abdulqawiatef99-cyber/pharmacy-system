"""The large-quantity notice after a stocktake is approved: one line per ITEM, not per count line.

The reason for a large quantity is demanded for the item's total across its batches and places (review v12), so the
warning the owner and the managers get must speak the same figure. Two batches of 8,000 each are 16,000 of one item
and used to pass with nobody told, because each count line on its own is below the threshold.
"""
import uuid
from decimal import Decimal

from app.core import accounts
from tests.test_api import APICase, H

BIG = 8000


class TheLargeQuantityNotice(APICase):
    def setUp(self):
        super().setUp()
        accounts.add_user(self.db, self.ctx, username="asst", full_name="a", password="Assist-Pass-2026",
                          role_code="assistant")
        self.http_login()

    def post(self, path, body=None):
        return self.c.post(path, json=body or {}, headers={**H, "Idempotency-Key": uuid.uuid4().hex})

    def counted_in_two_batches(self):
        from app.catalog import service as cat
        from app.inventory import service as inv
        from app.inventory.counting import Counting
        item = cat.create_item(self.db, self.ctx, {"name_en": "Two Lots Item", "pack_size": 1, "public_price": 500})
        batches = []
        with self.db.transaction():
            for no in ("A", "B"):
                b = inv.get_or_create_batch(self.db, self.ctx, item, no, "2031-01-01")
                batches.append(b)
                inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=1, batch_id=b, movement_type="purchase",
                                  unit_cost=Decimal("1"))
        sid = Counting(self.db).create(self.ctx, title="جرد كمية كبيرة", scope="items", item_ids=[item])
        for b in batches:
            r = self.post(f"/api/counts/{sid}/entries", {"item_id": item, "qty": BIG, "batch_id": b, "mode": "set",
                                                        "reason": "كمية كبيرة اتجردت في المخزن",
                                                        "confirm_big_difference": True})
            self.assertEqual(r.status_code, 200, r.text)
        r = self.post(f"/api/counts/{sid}/approve", {"zero_uncounted": False, "lines_confirmation": self.rev(sid)})
        self.assertEqual(r.status_code, 200, r.text)
        return item, sid

    def rev(self, sid):
        """The report's own revision, as the screen sends it with the approval (Codex audit 10/12/2026 S3)."""
        return self.c.get(f"/api/counts/{sid}/variances", headers=H).json()["lines_confirmation"]

    def notices(self):
        return self.db.all("SELECT kind, title, body FROM notifications WHERE org_id=? AND kind='count_large_accepted'",
                           (self.ctx.org_id,))

    def test_one_item_of_two_batches_tells_the_owner_once_with_its_total(self):
        item, sid = self.counted_in_two_batches()
        got = self.notices()
        self.assertEqual(len(got), 1, f"the item is {BIG * 2:,} units in two batches and the owner was told {len(got)} times")
        body = got[0]["body"] or ""
        self.assertIn("Two Lots Item", body, body)
        self.assertIn("16,000", body, body)

    def test_an_item_below_the_threshold_stays_quiet(self):
        from app.catalog import service as cat
        from app.inventory.counting import Counting
        item = cat.create_item(self.db, self.ctx, {"name_en": "Small Item", "pack_size": 1, "public_price": 500})
        sid = Counting(self.db).create(self.ctx, title="جرد صغير", scope="items", item_ids=[item])
        r = self.post(f"/api/counts/{sid}/entries", {"item_id": item, "qty": 5, "mode": "set"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.post(f"/api/counts/{sid}/approve",
                                   {"zero_uncounted": False, "lines_confirmation": self.rev(sid)}).status_code, 200)
        self.assertEqual(self.notices(), [], "a count of 5 units warned the owner about a large quantity")
