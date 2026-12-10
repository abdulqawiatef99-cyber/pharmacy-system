"""Codex audit 10/12/2026, S3 (P1): a count approval posts a recount the approver never saw.

The approver opens «تقرير الجرد والفروق» and reads the counted figures. If a counter records a new figure for a
line before the press (a recount, a correction), approve() re-reads the live entries and posts the new figure,
which the approver never saw and never agreed to. The uncounted list already carries a revision that the
approval checks (uncounted_confirmation); the counted lines carried none.

Synthetic data only."""
import uuid
from decimal import Decimal

from app.inventory import service as inv
from tests.test_api import APICase, H


class CountCase(APICase):
    def setUp(self):
        super().setUp()
        self.http_login()
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=self.pan, qty_delta=10, batch_id=None,
                              movement_type="opening", unit_cost=Decimal("2"))

    def post(self, path, body=None):
        return self.c.post(path, json=body or {}, headers={**H, "Idempotency-Key": uuid.uuid4().hex})

    def new_count(self):
        r = self.post("/api/counts", {"title": "جرد تجربة", "scope": "full"})
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()["id"]

    def stock(self):
        return self.db.one("SELECT coalesce(sum(qty),0) q FROM stock_balances WHERE item_id=?", (self.pan,))["q"]

    def status(self, sid):
        return self.db.one("SELECT status FROM count_sessions WHERE id=?", (sid,))["status"]

    def report(self, sid):
        r = self.c.get(f"/api/counts/{sid}/variances", headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()


class TestRecountAfterTheReport(CountCase):
    def test_a_recount_after_the_report_is_not_approved_unseen(self):
        sid = self.new_count()
        self.assertEqual(self.post(f"/api/counts/{sid}/entries", {"item_id": self.pan, "qty": 7}).status_code, 200)
        seen = self.report(sid)                      # the approver's preview: shortage of 3
        self.assertEqual(seen["lines"][0]["counted"], 7)
        self.assertIn("lines_confirmation", seen)
        # the counter corrects the figure after the approver opened the report: 2 counted, 8 missing
        self.assertEqual(self.post(f"/api/counts/{sid}/entries", {"item_id": self.pan, "qty": 2}).status_code, 200)
        refused = self.post(f"/api/counts/{sid}/approve",
                            {"shortage_reason": "lost", "lines_confirmation": seen["lines_confirmation"]})
        self.assertEqual((refused.status_code, refused.json()["error"]["code"]), (409, "count_changed"), refused.text)
        self.assertEqual(self.stock(), 10)           # nothing was written off on a figure nobody saw
        self.assertEqual(self.status(sid), "open")
        # the report read again shows the new figure, and its own revision approves it
        now = self.report(sid)
        self.assertEqual(now["lines"][0]["counted"], 2)
        ok = self.post(f"/api/counts/{sid}/approve",
                       {"shortage_reason": "lost", "lines_confirmation": now["lines_confirmation"]})
        self.assertEqual(ok.status_code, 200, ok.text)
        self.assertEqual(self.stock(), 2)

    def test_an_approval_that_names_no_report_is_refused(self):
        """Over HTTP the approver must name the report he read: the route is the only door to the count."""
        sid = self.new_count()
        self.assertEqual(self.post(f"/api/counts/{sid}/entries", {"item_id": self.pan, "qty": 7}).status_code, 200)
        refused = self.post(f"/api/counts/{sid}/approve", {"shortage_reason": "lost"})
        self.assertEqual((refused.status_code, refused.json()["error"]["code"]),
                         (422, "count_preview_required"), refused.text)
        self.assertEqual(self.stock(), 10)

    def test_the_check_lists_the_same_refusal_before_the_press(self):
        sid = self.new_count()
        self.assertEqual(self.post(f"/api/counts/{sid}/entries", {"item_id": self.pan, "qty": 7}).status_code, 200)
        seen = self.report(sid)
        self.assertEqual(self.post(f"/api/counts/{sid}/entries", {"item_id": self.pan, "qty": 2}).status_code, 200)
        r = self.post(f"/api/counts/{sid}/precheck",
                      {"shortage_reason": "lost", "lines_confirmation": seen["lines_confirmation"]})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertFalse(r.json()["can_approve"])
        self.assertIn("count_changed", [b["code"] for b in r.json()["blocking"]])
