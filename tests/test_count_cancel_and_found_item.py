"""Stocktake (owner at the machine): (1) an open count can be cancelled from its screen; (2) an item found on the shelf
with no balance is counted with a lot and an expiry, shows in the differences as a new lot, and approval adds it as a
«found» surplus. Synthetic data only."""
import uuid
from decimal import Decimal

from app.core import accounts
from tests.helpers import OWNER_PW
from tests.test_api import APICase, H


class CountCase(APICase):
    def setUp(self):
        super().setUp()
        accounts.add_user(self.db, self.ctx, username="asst", full_name="a", password="Assist-Pass-2026",
                          role_code="assistant")
        self.http_login()

    def post(self, path, body=None, client=None):
        return (client or self.c).post(path, json=body or {}, headers={**H, "Idempotency-Key": uuid.uuid4().hex})

    def new_count(self):
        r = self.post("/api/counts", {"title": "جرد تجربة", "scope": "full"})
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()["id"]

    def status(self, sid):
        return self.db.one("SELECT status FROM count_sessions WHERE id=?", (sid,))["status"]

    def stock(self, item):
        return self.db.one("SELECT coalesce(sum(qty),0) q FROM stock_balances WHERE item_id=?", (item,))["q"]

    def rev(self, sid):
        """The revision of the report the approver is looking at (Codex audit 10/12/2026 S3): the approval
        carries it, so a recount recorded after the report is refused instead of posted unseen."""
        return self.c.get(f"/api/counts/{sid}/variances", headers=H).json()["lines_confirmation"]


class TestCancelOpenCount(CountCase):
    def test_an_open_count_is_cancelled_and_the_list_says_so(self):
        sid = self.new_count()
        r = self.post(f"/api/counts/{sid}/cancel")
        self.assertEqual((r.status_code, r.json()), (200, {"ok": True}))
        self.assertEqual(self.status(sid), "cancelled")

    def test_a_closed_count_cannot_be_cancelled_409(self):
        sid = self.new_count()
        self.post(f"/api/counts/{sid}/cancel")
        r = self.post(f"/api/counts/{sid}/cancel")
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (409, "session_closed"))

    def test_cancelling_after_counting_leaves_the_stock_alone(self):
        from app.inventory import service as inv
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=self.pan, qty_delta=10, batch_id=None, movement_type="opening",
                              unit_cost=Decimal("2"))
        sid = self.new_count()
        self.assertEqual(self.post(f"/api/counts/{sid}/entries", {"item_id": self.pan, "qty": 3}).status_code, 200)
        before = self.db.one("SELECT count(*) n FROM stock_movements")["n"]
        self.assertEqual(self.post(f"/api/counts/{sid}/cancel").status_code, 200)
        self.assertEqual((self.stock(self.pan), self.db.one("SELECT count(*) n FROM stock_movements")["n"]), (10, before))


class TestItemFoundWithNoBalance(CountCase):
    def found(self, sid, **kw):
        return self.post(f"/api/counts/{sid}/entries", {"item_id": self.pan, "qty": 4, "mode": "set",
                                                        "batch_no": "ab12", "expiry": "1128", **kw})

    def test_it_is_counted_with_a_lot_and_an_expiry_and_shows_in_the_differences_as_new(self):
        sid = self.new_count()
        r = self.found(sid)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["no_cost"])                          # no cost is recorded for it: told, not blocked
        b = self.db.one("SELECT batch_no, expiry_date, expiry_precision FROM batches WHERE item_id=?", (self.pan,))
        self.assertEqual((b["batch_no"], b["expiry_date"], b["expiry_precision"]), ("AB12", "2028-11-30", "month"))
        v = self.c.get(f"/api/counts/{sid}/variances").json()
        (line,) = [x for x in v["lines"] if x["item_id"] == self.pan]
        self.assertEqual((line["batch_no"], line["expiry_date"], line["is_new"], line["system_qty"], line["counted"],
                          line["difference"], line["value"]), ("AB12", "2028-11-30", True, 0, 4, 4, None))
        self.assertEqual(self.stock(self.pan), 0)                      # nothing is posted before approval

    def test_approval_adds_it_as_a_found_surplus(self):
        sid = self.new_count()
        self.assertEqual(self.found(sid).status_code, 200)
        r = self.post(f"/api/counts/{sid}/approve", {"zero_uncounted": False, "lines_confirmation": self.rev(sid)})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.stock(self.pan), 4)
        m = self.db.one("SELECT reason, qty_delta, batch_id FROM stock_movements WHERE ref_id=?", (sid,))
        self.assertEqual((m["reason"], m["qty_delta"]), ("found", 4))
        # owner: no cost is kept as UNKNOWN, never 0: no cost row is made and the movement carries no cost
        self.assertIsNone(self.db.one("SELECT unit_cost FROM stock_movements WHERE ref_id=?", (sid,))["unit_cost"])
        self.assertIsNone(self.db.one("SELECT 1 FROM item_costs WHERE item_id=?", (self.pan,)))
        self.assertEqual(self.db.one("SELECT batch_no FROM batches WHERE id=?", (m["batch_id"],))["batch_no"], "AB12")

    def test_cancelling_after_it_was_counted_leaves_no_stock(self):
        sid = self.new_count()
        self.assertEqual(self.found(sid).status_code, 200)
        self.assertEqual(self.post(f"/api/counts/{sid}/cancel").status_code, 200)
        self.assertEqual(self.stock(self.pan), 0)

    def test_an_unclear_expiry_is_refused_not_guessed(self):
        sid = self.new_count()
        r = self.found(sid, expiry="13/2028")
        self.assertEqual(r.status_code, 422, r.text)
        self.assertFalse(self.db.one("SELECT 1 FROM batches WHERE item_id=?", (self.pan,)))

    def test_counting_alone_cannot_make_a_lot(self):
        sid = self.new_count()
        ca = self.c.__class__(self.app)
        self.http_login("asst", "Assist-Pass-2026", client=ca)
        r = self.post(f"/api/counts/{sid}/entries", {"item_id": self.pan, "qty": 4,
                                                      "batch_no": "ZZ1", "expiry": "1128"}, client=ca)
        self.assertEqual(r.status_code, 403, r.text)
        self.assertFalse(self.db.one("SELECT 1 FROM batches WHERE item_id=?", (self.pan,)))
        plain = self.post(f"/api/counts/{sid}/entries", {"item_id": self.pan, "qty": 4}, client=ca)
        self.assertEqual(plain.status_code, 200, plain.text)           # plain counting is unchanged
