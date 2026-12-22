"""The count's pre-approval check (owner 08/12/2026, request ج).

Before the money step, one list says what stops the approval and what would leave its money or its shelf
unclear: every problem on its own line, with where that line is fixed — never one vague sentence. The check
reads only and changes no approval rule: what it calls an error is exactly a line approve() refuses today,
and everything else is a note the approval accepts.
"""
from datetime import timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.core import accounts
from app.core.clock import local_today
from app.core.errors import Conflict, Forbidden, ValidationFailed
from app.inventory import service as inv
from app.inventory.counting import Counting
from tests.helpers import DBTestCase


class CountCase(DBTestCase):
    def setUp(self):
        super().setUp()
        self.cnt = Counting(self.db)
        self.a = cat.create_item(self.db, self.ctx, {"name_en": "Panadol 500mg 24 tab", "location": "A1"})
        self.b = cat.create_item(self.db, self.ctx, {"name_en": "Cataflam 50mg 20 tab", "location": "B2"})
        self.n = cat.create_item(self.db, self.ctx, {"name_en": "NoCost 10 tab", "location": "C3"})
        with self.db.transaction():
            self.ba1 = inv.get_or_create_batch(self.db, self.ctx, self.a, "OLD", (local_today() + timedelta(days=60)).isoformat())
            self.ba2 = inv.get_or_create_batch(self.db, self.ctx, self.a, "NEW", (local_today() + timedelta(days=400)).isoformat())
            # an expired lot with nothing in it: a surplus counted at item level then has no lot to belong to
            self.gone = inv.get_or_create_batch(self.db, self.ctx, self.b, "GONE", "2020-01-31")
            for item, batch, q in ((self.a, self.ba1, 10), (self.a, self.ba2, 10), (self.b, None, 5)):
                inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=q, batch_id=batch,
                                  movement_type="opening", unit_cost=Decimal("2"))
            inv.post_movement(self.db, self.ctx, item_id=self.n, qty_delta=4, movement_type="opening")
        accounts.add_user(self.db, self.ctx, username="asst", full_name="a",
                          password="Assist-Pass-2026", role_code="assistant")
        self.actx = self.login("asst", "Assist-Pass-2026")


class TestPrecheck(CountCase):
    def test_every_line_that_stops_the_approval_is_named_with_where_it_is_fixed(self):
        sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.ctx, sid, item_id=self.b, qty=6)                 # surplus, an expired lot exists
        self.cnt.record(self.ctx, sid, item_id=self.a, batch_id=self.ba1, qty=10)
        self.cnt.record(self.ctx, sid, item_id=self.a, qty=20)                # the same item with and without its lot
        p = self.cnt.precheck(self.ctx, sid)
        self.assertFalse(p["can_approve"])
        self.assertEqual({i["code"] for i in p["blocking"]}, {"surplus_requires_batch", "mixed_levels"})
        self.assertEqual({i["label"] for i in p["blocking"]},
                         {"Cataflam 50mg 20 tab", "Panadol 500mg 24 tab"})
        self.assertEqual(len(p["blocking"]), 3)          # one problem per counted line, not one per item
        for i in p["blocking"]:
            self.assertEqual(i["level"], "error")
            self.assertTrue(i["message"] or i["code"])       # a code with no message is worded by the screen
            self.assertTrue(i["fix"] and i["fix_where"])     # each problem says how and where it is fixed
        self.assertEqual(p["summary"]["blocking"], 3)
        self.assertFalse(self.db.one("SELECT 1 FROM stock_movements WHERE ref_id=?", (sid,)))
        # the same lines fixed: nothing blocks, and the approval posts what the check previewed
        self.cnt.cancel(self.ctx, sid)
        sid2 = self.cnt.create(self.ctx, title="جرد تاني")
        self.cnt.record(self.ctx, sid2, item_id=self.a, qty=20)
        self.cnt.record(self.ctx, sid2, item_id=self.b, batch_id=self.gone, qty=6, reason="العلب المنتهية اتعدت على الرف")
        p2 = self.cnt.precheck(self.ctx, sid2)
        self.assertEqual(p2["blocking"], [])
        self.assertTrue(p2["can_approve"])
        self.assertEqual(self.cnt.approve(self.ctx, sid2)["adjustment_lines"], 1)

    def test_the_refusal_keeps_its_own_words_and_every_line_travels_with_it(self):
        # the request was a check before the money step, not new wording: the refusal says what it always said
        sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.ctx, sid, item_id=self.b, qty=6)                 # surplus, an expired lot exists
        self.cnt.record(self.ctx, sid, item_id=self.a, batch_id=self.ba1, qty=10)
        self.cnt.record(self.ctx, sid, item_id=self.a, qty=20)                # with and without its lot
        with self.assertRaises(Conflict) as e:
            self.cnt.approve(self.ctx, sid)
        self.assertEqual(e.exception.code, "count_problems")
        self.assertEqual(len(e.exception.details["lines"]), 3)      # every line travels with the refusal
        self.assertTrue(e.exception.message.startswith("لا يمكن اعتماد الجرد: "))
        first = next(r["problem_message"] for r in e.exception.details["lines"] if r.get("problem_message"))
        self.assertIn(first, e.exception.message)

    def test_a_line_with_no_place_is_flagged_when_the_same_item_has_one(self):
        sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.ctx, sid, item_id=self.a, batch_id=self.ba1, qty=10, location="A1")
        self.cnt.record(self.ctx, sid, item_id=self.a, batch_id=self.ba2, qty=10, location="")
        p = self.cnt.precheck(self.ctx, sid)
        self.assertEqual(p["blocking"], [])                    # the check never blocks approval by itself
        flagged = [i for i in p["warnings"] if i["code"] == "missing_location"]
        self.assertEqual(len(flagged), 1)
        self.assertEqual(flagged[0]["batch_key"], self.ba2)     # the line with no place, not the one in A1
        self.assertEqual(flagged[0]["places"], [""])
        self.assertIn("A1", flagged[0]["message"])
        self.assertTrue(flagged[0]["fix"] and flagged[0]["fix_where"])
        # today's rules stay: the approval accepts it, and the check changes none of that
        self.assertTrue(p["can_approve"])
        self.cnt.approve(self.ctx, sid)
        self.assertEqual(inv.stock_for_item(self.db, self.ctx, self.a)["total_qty"], 20)

    def test_money_notes_are_warnings_that_do_not_stop_the_approval(self):
        sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.ctx, sid, item_id=self.n, qty=30)     # +26 units with no recorded cost
        p = self.cnt.precheck(self.ctx, sid)
        self.assertEqual(p["blocking"], [])
        self.assertTrue(p["can_approve"])
        codes = {i["code"] for i in p["warnings"]}
        self.assertIn("uncosted_line", codes)
        self.assertIn("large_difference", codes)
        for i in p["warnings"]:
            self.assertEqual(i["level"], "warning")
            self.assertTrue(i["fix"] and i["fix_where"])
        self.assertTrue(p["summary"]["values_visible"])      # the owner sees the money
        self.assertEqual(self.cnt.approve(self.ctx, sid)["adjustment_lines"], 1)

    def test_a_shortage_without_a_reason_is_listed_and_clears_when_the_reason_is_chosen(self):
        sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.ctx, sid, item_id=self.b, qty=4)      # 1 missing
        p = self.cnt.precheck(self.ctx, sid)
        self.assertEqual([i["code"] for i in p["blocking"]], ["shortage_reason_required"])
        self.assertEqual(p["blocking"][0]["item_id"], self.b)
        self.assertEqual(self.cnt.precheck(self.ctx, sid, shortage_reason="lost")["blocking"], [])
        # a reason approve() would refuse is reported before the press, not after it
        bad = self.cnt.precheck(self.ctx, sid, reasons={f"{self.b}|": "found"})["blocking"]
        self.assertEqual([i["code"] for i in bad], ["validation_failed"])    # the code approve() raises
        self.assertIn("زيادة", bad[0]["message"])
        with self.assertRaises(ValidationFailed):
            self.cnt.approve(self.ctx, sid, reasons={f"{self.b}|": "found"})
        self.assertEqual(self.cnt.approve(self.ctx, sid, shortage_reason="lost")["adjustment_lines"], 1)

    def test_a_shortage_bigger_than_the_expired_stock_is_reported_before_the_press(self):
        # independent review 08/12/2026: the approval refuses «expired» when the expired stock cannot cover the
        # shortage; the check used to call the same count approvable. Both now read the same rule.
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=self.b, qty_delta=1, batch_id=self.gone,
                              movement_type="opening", unit_cost=Decimal("2"))
        sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.ctx, sid, item_id=self.b, qty=2)        # 6 in the books, 2 counted, 1 of them expired
        p = self.cnt.precheck(self.ctx, sid, shortage_reason="expired")
        self.assertEqual([i["code"] for i in p["blocking"]], ["expired_exceeds_expired_stock"])
        self.assertFalse(p["can_approve"])
        self.assertTrue(p["blocking"][0]["fix"] and p["blocking"][0]["fix_where"])
        with self.assertRaises(Conflict) as e:
            self.cnt.approve(self.ctx, sid, shortage_reason="expired")
        self.assertEqual(e.exception.code, "expired_exceeds_expired_stock")
        self.assertFalse(self.db.one("SELECT 1 FROM stock_movements WHERE ref_id=?", (sid,)))
        # a reason that may take healthy stock: the check agrees, and the approval posts
        self.assertTrue(self.cnt.precheck(self.ctx, sid, shortage_reason="lost")["can_approve"])
        self.assertEqual(self.cnt.approve(self.ctx, sid, shortage_reason="lost")["adjustment_lines"], 1)

    def test_zeroing_what_was_not_counted_as_expired_is_refused_before_the_press(self):
        # independent review 08/12/2026, the same rule on the other path: zeroing what was not counted with
        # «expired» asks how much is really expired. The check called the count approvable and the approval
        # refused it after the press, so the two read the one rule here too.
        sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.ctx, sid, item_id=self.a, qty=20)        # counted, no difference
        self.cnt.record(self.ctx, sid, item_id=self.n, qty=4)
        v = self.cnt.variances(self.ctx, sid)
        ids = [u["item_id"] for u in v["uncounted_with_stock"]]
        self.assertEqual(ids, [self.b])          # 5 units on the shelf, and no expired lot holding any of them
        zero = dict(zero_uncounted=True, reason="مش على الرف خالص", zero_reason="expired",
                    uncounted_item_ids=ids, uncounted_confirmation=v["uncounted_confirmation"])
        self.assertEqual(self.cnt.precheck(self.ctx, sid)["blocking"], [])     # the count itself is fine
        p = self.cnt.precheck(self.ctx, sid, **zero)
        self.assertEqual([i["code"] for i in p["blocking"]], ["expired_exceeds_expired_stock"])
        self.assertFalse(p["can_approve"])
        self.assertEqual(p["blocking"][0]["item_id"], self.b)
        self.assertTrue(p["blocking"][0]["fix"] and p["blocking"][0]["fix_where"])
        with self.assertRaises(Conflict) as e:
            self.cnt.approve(self.ctx, sid, **zero)
        self.assertEqual(e.exception.code, "expired_exceeds_expired_stock")
        self.assertEqual(p["blocking"][0]["message"], e.exception.message)    # one refusal, one wording
        self.assertFalse(self.db.one("SELECT 1 FROM stock_movements WHERE ref_id=?", (sid,)))
        # a reason that may take healthy stock: the check agrees, and the approval posts the zeroing
        ok = dict(zero, zero_reason="lost")
        self.assertEqual(self.cnt.precheck(self.ctx, sid, **ok)["blocking"], [])
        self.assertTrue(self.cnt.precheck(self.ctx, sid, **ok)["can_approve"])
        self.assertEqual(self.cnt.approve(self.ctx, sid, **ok)["adjustment_lines"], 1)

    def test_a_reason_the_approval_refuses_is_reported_on_any_line(self):
        sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.ctx, sid, item_id=self.n, qty=5)        # +1 surplus, no reason needed by default
        p = self.cnt.precheck(self.ctx, sid, reasons={f"{self.n}|": "bogus"})
        self.assertEqual([i["code"] for i in p["blocking"]], ["validation_failed"])   # the code approve() raises
        self.assertIn("سبب غير معروف", p["blocking"][0]["message"])
        # «lost» is a decrease reason: the approval refuses it on a surplus, and so does the check
        p = self.cnt.precheck(self.ctx, sid, reasons={f"{self.n}|": "lost"})
        self.assertEqual([i["code"] for i in p["blocking"]], ["validation_failed"])   # the code approve() raises
        self.assertTrue(p["blocking"][0]["fix_where"])
        with self.assertRaises(ValidationFailed):
            self.cnt.approve(self.ctx, sid, reasons={f"{self.n}|": "lost"})
        self.assertEqual(self.cnt.approve(self.ctx, sid, reasons={f"{self.n}|": "found"})["adjustment_lines"], 1)

    def test_the_session_blocks_are_reported_too(self):
        sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.ctx, sid, item_id=self.a, qty=20)
        # zeroing what was not counted without its written note and reason: approve() refuses both
        v = self.cnt.variances(self.ctx, sid)          # the list and revision the screen echoes back
        ids = [u["item_id"] for u in v["uncounted_with_stock"]]
        p = self.cnt.precheck(self.ctx, sid, zero_uncounted=True, uncounted_item_ids=ids,
                              uncounted_confirmation=v["uncounted_confirmation"])
        self.assertEqual([i["code"] for i in p["blocking"]], ["validation_failed", "zero_reason_required"])
        # the same zeroing, complete: nothing blocks
        self.assertEqual(self.cnt.precheck(self.ctx, sid, zero_uncounted=True, reason="مش على الرف خالص",
                                           zero_reason="lost", uncounted_item_ids=ids,
                                           uncounted_confirmation=v["uncounted_confirmation"])["blocking"], [])
        with self.assertRaises(ValidationFailed):
            self.cnt.approve(self.ctx, sid, zero_uncounted=True, uncounted_item_ids=[], reason="مش على الرف")
        self.cnt.cancel(self.ctx, sid)
        self.assertEqual([i["code"] for i in self.cnt.precheck(self.ctx, sid)["blocking"]], ["session_closed"])

    def test_the_check_writes_nothing_and_needs_the_approval_permission(self):
        sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.ctx, sid, item_id=self.a, qty=17)     # 3 missing, no reason yet
        moves = self.db.one("SELECT count(*) c FROM stock_movements")["c"]
        audits = self.db.one("SELECT count(*) c FROM audit_log")["c"]
        self.assertTrue(self.cnt.precheck(self.ctx, sid)["blocking"])
        self.assertEqual(self.db.one("SELECT count(*) c FROM stock_movements")["c"], moves)
        self.assertEqual(self.db.one("SELECT count(*) c FROM audit_log")["c"], audits)
        with self.assertRaises(Forbidden):
            self.cnt.precheck(self.actx, sid)      # counting is not approving


class TestPrecheckRoute(CountCase):
    def test_the_screen_reads_the_check_before_the_approval(self):
        from dataclasses import replace
        from starlette.testclient import TestClient
        from app import config
        from app.api.app import create_app
        from app.purchasing.service import Purchasing
        from tests.test_api import H

        s = replace(config.load(), upload_dir=self.tmp / "up", anthropic_api_key=None, data_dir=self.tmp,
                    backup_dir=self.tmp / "backups")
        client = TestClient(create_app(self.db, s, Purchasing(self.db, s)))
        r = client.post("/api/auth/login", json={"username": "owner", "password": "Owner-Pass-2026"}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.ctx, sid, item_id=self.a, qty=17)     # 3 missing
        r = client.post(f"/api/counts/{sid}/precheck", json={}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual([i["code"] for i in body["blocking"]], ["shortage_reason_required"])
        self.assertEqual(body["session"]["id"], sid)
        r = client.post(f"/api/counts/{sid}/precheck", json={"shortage_reason": "lost"}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["blocking"], [])
        self.assertTrue(r.json()["can_approve"])
