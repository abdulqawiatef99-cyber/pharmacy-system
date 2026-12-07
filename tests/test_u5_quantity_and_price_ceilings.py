"""A mistyped extra zero must not reach stock or the supplier's account silently (sweep 05/12/2026, 30,000 items).

Purchase invoice: an item with no approved purchase history needs a written reason above 10,000 boxes and is
refused above 100,000. Stocktake: the same shape for a counted quantity (base units), plus a confirmation when the
counted figure is enormously far from the system's. Item card: a public price above 1,000,000 EGP, a negative one or
zero is accepted with a warning (owner 14:35). Synthetic data only."""
import json
from datetime import date, timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.core.errors import Conflict, ValidationFailed
from app.inventory import service as inv
from app.inventory.counting import Counting
from app.purchasing import validation
from app.purchasing.service import Purchasing
from tests.test_api import APICase, H
from tests.test_counting import CountCase

EXPIRY = (date.today() + timedelta(days=700)).isoformat()


class TestPurchaseQuantity(APICase):
    def setUp(self):
        super().setUp()
        self.http_login()
        self.purch = Purchasing(self.db, self.s)
        self.company = cat.create_supplier(self.db, self.ctx, name="Synthetic Company", supplier_type="company")
        self.inv = self.purch.create_manual(self.ctx, supplier_id=self.company)
        self.purch.update_header(self.ctx, self.inv, {"invoice_no": "SYN-Q1"}, None)

    def line(self, **changes):
        return {"item_id": self.pan, "qty": 2, "public_price": 4000, "discount_bp": 2500,
                "expiry_date": EXPIRY, **changes}

    def codes(self, state):
        return {i["code"] for i in state["issues"]}

    def test_no_history_above_10000_boxes_needs_a_recorded_reason(self):
        at_limit = self.purch.add_line(self.ctx, self.inv, self.line(qty=10000), None)
        self.assertNotIn("unusual_qty", self.codes(at_limit))
        state = self.purch.update_line(self.ctx, self.inv, at_limit["lines"][0]["id"], {"qty": 10001}, None)
        self.assertIn("unusual_qty", self.codes(state))
        self.assertFalse(state["can_approve"])
        refused = self.c.post(f"/api/purchases/{self.inv}/approve", json={"version": state["invoice"]["version"]},
                              headers=H)
        self.assertEqual(refused.status_code, 409, refused.text)
        line_id = state["lines"][0]["id"]
        state = self.purch.acknowledge(self.ctx, self.inv, "unusual_qty", "شحنة كبيرة متفق عليها مع المورد",
                                       line_id, None)
        self.assertTrue(state["can_approve"])
        stored = json.loads(self.db.one("SELECT acknowledged_issues a FROM purchase_invoices WHERE id=?",
                                        (self.inv,))["a"])
        self.assertEqual([(a["code"], a["reason"]) for a in stored],
                         [("unusual_qty", "شحنة كبيرة متفق عليها مع المورد")])
        self.assertTrue(self.db.one("SELECT 1 FROM audit_log WHERE action='purchase.issue_ack' AND entity_id=?",
                                    (self.inv,)))

    def test_changing_the_quantity_after_the_reason_needs_a_new_one(self):
        state = self.purch.add_line(self.ctx, self.inv, self.line(qty=10001), None)
        line_id = state["lines"][0]["id"]
        self.purch.acknowledge(self.ctx, self.inv, "unusual_qty", "شحنة كبيرة متفق عليها", line_id, None)
        state = self.purch.update_line(self.ctx, self.inv, line_id, {"qty": 20000}, None)
        self.assertFalse(state["can_approve"])

    def test_above_100000_boxes_is_refused_in_plain_arabic_and_nothing_is_saved(self):
        before = self.c.get(f"/api/purchases/{self.inv}").json()
        result = self.c.post(f"/api/purchases/{self.inv}/lines", json={"line": self.line(qty=100001)}, headers=H)
        self.assertEqual(result.status_code, 422, result.text)
        self.assertIn("100,000", result.json()["error"]["message"])
        self.assertEqual(self.c.get(f"/api/purchases/{self.inv}").json(), before)
        state = self.purch.add_line(self.ctx, self.inv, self.line(qty=100000), None)
        with self.assertRaises(ValidationFailed):
            self.purch.update_line(self.ctx, self.inv, state["lines"][0]["id"], {"qty": 1000000000}, None)
        self.assertEqual(self.purch.get(self.ctx, self.inv)["lines"][0]["qty"], 100000)

    def test_an_older_or_imported_line_above_the_ceiling_cannot_be_approved(self):
        state = self.purch.add_line(self.ctx, self.inv, self.line(qty=2), None)
        with self.db.transaction():
            self.db.execute("UPDATE purchase_invoice_lines SET qty=100001 WHERE invoice_id=?", (self.inv,))
        state = self.purch.get(self.ctx, self.inv)
        self.assertIn("qty_too_large", self.codes(state))
        self.assertFalse(state["can_approve"])
        self.assertNotIn("qty_too_large", validation.ACKNOWLEDGEABLE)      # a reason cannot lift the ceiling

    def test_item_with_history_behaves_as_before(self):
        opening = self.purch.add_line(self.ctx, self.inv, self.line(qty=20000), None)
        self.assertIn("unusual_qty", self.codes(opening))               # no history yet: above 10,000
        self.purch.acknowledge(self.ctx, self.inv, "unusual_qty", "شحنة كبيرة متفق عليها", opening["lines"][0]["id"],
                               None)
        self.purch.approve(self.ctx, self.inv, self.purch.get(self.ctx, self.inv)["invoice"]["version"])
        nxt = self.purch.create_manual(self.ctx, supplier_id=self.company)
        # history exists: the old rule decides (the recent total is 20,000; 5 times that is allowed)
        ok = self.purch.add_line(self.ctx, nxt, self.line(qty=10001), None)
        self.assertNotIn("unusual_qty", self.codes(ok))
        big = self.purch.update_line(self.ctx, nxt, ok["lines"][0]["id"], {"qty": 100000}, None)
        self.assertNotIn("unusual_qty", self.codes(big))                 # 100,000 = exactly 5 times 20,000
        self.assertNotIn("qty_too_large", self.codes(big))

    def test_small_history_still_flags_by_the_old_rule(self):
        opening = self.purch.add_line(self.ctx, self.inv, self.line(qty=2), None)
        self.purch.approve(self.ctx, self.inv, opening["invoice"]["version"])
        nxt = self.purch.create_manual(self.ctx, supplier_id=self.company)
        state = self.purch.add_line(self.ctx, nxt, self.line(qty=30), None)
        issue = next(i for i in state["issues"] if i["code"] == "unusual_qty")
        self.assertNotIn("no_history", issue["details"])


class TestCountQuantity(CountCase):
    def setUp(self):
        super().setUp()
        self.sid = self.cnt.create(self.ctx, title="جرد")

    def entries(self):
        return self.db.one("SELECT count(*) n FROM count_entries WHERE session_id=?", (self.sid,))["n"]

    def stock_up(self, item, qty):
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=qty, movement_type="opening",
                              unit_cost=Decimal("2"))

    def test_above_100000_is_refused_and_nothing_is_recorded(self):
        for q in (100001, 10_000_000_000):
            with self.assertRaises(ValidationFailed) as e:
                self.cnt.record(self.actx, self.sid, item_id=self.b, qty=q, reason="عدد كبير فعلاً")
            self.assertIn("100,000", str(e.exception))
        self.assertEqual(self.entries(), 0)

    def test_above_10000_needs_a_recorded_reason(self):
        self.stock_up(self.b, 10000)
        with self.assertRaises(Conflict) as e:
            self.cnt.record(self.actx, self.sid, item_id=self.b, qty=10001)
        self.assertEqual(e.exception.code, "count_reason_required")
        self.assertEqual(self.entries(), 0)
        with self.assertRaises(Conflict):
            self.cnt.record(self.actx, self.sid, item_id=self.b, qty=10001, reason="abc")
        r = self.cnt.record(self.actx, self.sid, item_id=self.b, qty=10001, reason="جردنا المخزن كله مرتين")
        self.assertEqual(r["qty"], 10001)
        logged = [dict(x) for x in self.db.all("SELECT * FROM audit_log WHERE action='count.large_entry'")]
        self.assertEqual(len(logged), 1)
        self.assertIn("جردنا المخزن كله مرتين", json.dumps(logged[0], ensure_ascii=False))

    def test_exactly_10000_close_to_the_system_needs_nothing(self):
        self.stock_up(self.b, 10000)
        self.assertEqual(self.cnt.record(self.actx, self.sid, item_id=self.b, qty=10000)["qty"], 10000)

    def test_enormous_difference_needs_a_confirmation(self):
        self.stock_up(self.b, 50000)
        with self.assertRaises(Conflict) as e:
            self.cnt.record(self.actx, self.sid, item_id=self.b, qty=20)
        self.assertEqual(e.exception.code, "count_big_difference")
        self.assertNotIn("system_qty", e.exception.details)      # blind: the system figure is not revealed (v2)
        self.assertEqual(self.entries(), 0)
        r = self.cnt.record(self.actx, self.sid, item_id=self.b, qty=20, confirm_big_difference=True)
        self.assertEqual(r["qty"], 20)
        self.assertEqual(len(self.db.all("SELECT 1 FROM audit_log WHERE action='count.large_difference'")), 1)

    def test_reason_and_confirmation_are_both_needed_when_both_apply(self):
        with self.assertRaises(Conflict) as e:                         # system 5, counted 20,000
            self.cnt.record(self.actx, self.sid, item_id=self.b, qty=20000, reason="جردنا المخزن كله مرتين")
        self.assertEqual(e.exception.code, "count_big_difference")
        self.cnt.record(self.actx, self.sid, item_id=self.b, qty=20000, reason="جردنا المخزن كله مرتين",
                        confirm_big_difference=True)
        self.assertEqual(self.entries(), 1)

    def test_normal_counts_are_unchanged(self):
        self.assertEqual(self.cnt.record(self.actx, self.sid, item_id=self.a, qty=17)["qty"], 17)
        self.assertEqual(self.cnt.record(self.actx, self.sid, item_id=self.c, qty=0)["qty"], 0)
        self.assertEqual(self.db.one("SELECT count(*) n FROM audit_log WHERE action LIKE 'count.large%'")["n"], 0)

    def test_the_api_passes_reason_and_confirmation(self):
        from dataclasses import replace
        from starlette.testclient import TestClient
        from app.api.app import create_app
        from app import config
        from tests.helpers import OWNER_PW
        c = TestClient(create_app(self.db, replace(config.load(), upload_dir=self.tmp / "up", data_dir=self.tmp,
                                                   backup_dir=self.tmp / "b", anthropic_api_key=None)))
        self.assertEqual(c.post("/api/auth/login", json={"username": "owner", "password": OWNER_PW},
                                headers=H).status_code, 200)
        path = f"/api/counts/{self.sid}/entries"
        r = c.post(path, json={"item_id": self.b, "qty": 20000}, headers=H)
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (409, "count_reason_required"))
        r = c.post(path, json={"item_id": self.b, "qty": 20000, "reason": "جردنا المخزن كله مرتين"}, headers=H)
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (409, "count_big_difference"))
        r = c.post(path, json={"item_id": self.b, "qty": 20000, "reason": "جردنا المخزن كله مرتين",
                               "confirm_big_difference": True}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        r = c.post(path, json={"item_id": self.b, "qty": 100001, "recount": True}, headers=H)
        self.assertEqual(r.status_code, 422, r.text)


class TestItemPrice(APICase):
    def setUp(self):
        super().setUp()
        self.http_login()

    def test_above_one_million_egp_is_refused(self):
        item = cat.create_item(self.db, self.ctx, {"name_en": "Price Test A 10mg Tab", "public_price": 100_000_000})
        with self.assertRaises(ValidationFailed) as e:
            cat.update_item(self.db, self.ctx, item, {"public_price": 100_000_001})
        self.assertIn("1,000,000", str(e.exception))
        self.assertEqual(cat.get_item(self.db, self.ctx, item)["public_price"], 100_000_000)
        with self.assertRaises(ValidationFailed):
            cat.create_item(self.db, self.ctx, {"name_en": "Price Test B 10mg Tab", "public_price": 1_000_000_000_000})
        r = self.c.patch(f"/api/items/{item}", json={"public_price": 1_000_000_000_000}, headers=H)
        self.assertEqual(r.status_code, 422, r.text)

    def test_negative_is_still_refused_with_its_own_message(self):
        item = cat.create_item(self.db, self.ctx, {"name_en": "Price Test C 10mg Tab", "public_price": 500})
        with self.assertRaises(ValidationFailed) as e:
            cat.update_item(self.db, self.ctx, item, {"public_price": -1})
        self.assertIn("بالسالب", str(e.exception))

    def test_zero_price_is_accepted_with_the_warning(self):
        # owner 14:35: zero stays as before the patch (items with no price, samples): accepted, with the warning
        item = cat.create_item(self.db, self.ctx, {"name_en": "Price Test D 10mg Tab", "public_price": 500})
        r = self.c.patch(f"/api/items/{item}", json={"public_price": 0}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["warning"], cat.ZERO_PRICE_WARNING)
        self.assertEqual(cat.get_item(self.db, self.ctx, item)["public_price"], 0)
        made = cat.create_item(self.db, self.ctx, {"name_en": "Zyloran 75mg Cap", "public_price": 0})
        self.assertEqual(cat.get_item(self.db, self.ctx, made)["public_price"], 0)

    def test_a_normal_price_has_no_warning(self):
        item = cat.create_item(self.db, self.ctx, {"name_en": "Price Test F 10mg Tab", "public_price": 500})
        r = self.c.patch(f"/api/items/{item}", json={"public_price": 600}, headers=H)
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("warning", r.json())
        r = self.c.patch(f"/api/items/{item}", json={"location": "A1"}, headers=H)       # price untouched
        self.assertNotIn("warning", r.json())


if __name__ == "__main__":
    import unittest
    unittest.main()
