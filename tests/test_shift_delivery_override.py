"""حارس الشيفت من الشاشة: رفض 409 وفيه كاش مع المندوب يفتح صندوق السبب والرقم السري، والاستثناء بيقفل فعلاً.

Owner 10/12 (round 2): the service and the API already take the exception, but the screen opened the PIN box on 403
approval_required only, so a cashier refused with 409 deliveries_unsettled had no way to use it and the drawer stayed
shut in the one case the exception was made for. The refusal keeps its code, its 409 and its sentence; the screen
gets a challenge with it, so one box can take the written reason and the owner's or the manager's PIN, and the same
close goes again.

Two facts from the code shape the fix, and both are tested here:
1. approvals.issue() refuses to issue a grant without a challenge, and the challenge is made in the refusal hook in
   app/api/app.py, which used to accept approval_required only.
2. the grant is bound to the request body (method + path + idempotency-key + body), so the reason has to be IN the
   body before the PIN is checked: added after it, the retry comes back approval_mismatch.

Five tests on the screen (app.js) and two on the API. Synthetic data only.
"""
import json
import re
import unittest
from pathlib import Path

from starlette.testclient import TestClient

from app.core import approvals, notify, people
from app.core.messages import msg
from tests.test_api import H
from tests.test_owner_plan_priority_1_2 import PlanCase

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "app" / "web" / "app.js").read_text(encoding="utf-8")
EN = (ROOT / "app" / "web" / "i18n-en.js").read_text(encoding="utf-8")
PW = "Staff-Pass-2026"
MANAGER_PIN = "2468"


def screen_function(name):
    """One top-level function of app.js, from its `async function name(` to its closing brace."""
    start = JS.index(f"async function {name}(")
    return JS[start:JS.index("\n}\n", start)]


class TestTheScreen(unittest.TestCase):
    """٥) الشاشة: الـ409 بيفتح الصندوق، والإلغاء ما بيكتبش، والسبب قبل الرقم السري، ونفس المفتاح، والنص من الكتالوج."""

    def test_the_409_opens_the_override_box(self):
        i = JS.index('$("#shClose")?.addEventListener("submit"')
        handler = JS[i:JS.index("// The float for the next shift came up short", i)]
        self.assertIn('if (err.code === "deliveries_unsettled")', handler)
        self.assertIn("await closeWithDeliveryOverride(body, err.details, err.message, showClosed)", handler)
        box = screen_function("closeWithDeliveryOverride")
        self.assertIn("e1.details?.challenge", box)                     # the challenge rides the refusal
        self.assertIn('"/api/approvals/check"', box)
        self.assertIn('permission: details?.permission || "cash.close"', box)
        self.assertIn('method: "POST", path: "/api/cash/close"', box)    # bound to the action that was refused
        # the 403 box is untouched: the 409 has its own, with a reason in it
        self.assertIn("async function askApproval(details, message, method, path, operation)", JS)

    def test_leaving_the_box_writes_nothing(self):
        box = screen_function("closeWithDeliveryOverride")
        first_send = box.index('api("/api/cash/close"')
        cancel = box.index('if (e.submitter?.value === "cancel")')
        self.assertLess(cancel, first_send)                             # the box leaves before any close is sent
        self.assertIn("resolve(false)", box[cancel:cancel + 120])
        self.assertLess(box.index("why.length < 3"), first_send)        # an empty reason never reaches the server
        self.assertNotIn("fetch(", box[:first_send])                    # nothing but the approvers read went out
        self.assertIn('api("/api/approvers")', box[:first_send])

    def test_the_reason_is_in_the_body_before_the_pin_is_checked(self):
        box = screen_function("closeWithDeliveryOverride")
        reason_in_body = box.index("const payload = { ...body, note: why }")
        pin_check = box.index('"/api/approvals/check"')
        self.assertLess(reason_in_body, pin_check)     # the grant is bound to the body: the reason goes in first
        self.assertIn("note: why", box[reason_in_body:pin_check])

    def test_the_same_body_and_the_same_key_go_again_with_the_token(self):
        box = screen_function("closeWithDeliveryOverride")
        sends = [m.start() for m in re.finditer(r'api\("/api/cash/close"', box)]
        self.assertEqual(len(sends), 2)                                 # the refused one, then the approved one
        for at in sends:
            self.assertIn("body: payload", box[at:at + 90])             # the same body, byte for byte
            self.assertIn("_key: key", box[at:at + 90])                 # the same key, so no second close
        self.assertIn("operation: key", box)                            # the token rides that same key
        self.assertIn('"X-Approval": APPROVAL.token', JS)               # approvalHeaders() puts it on the retry

    def test_the_box_asks_in_the_catalog_words(self):
        box = screen_function("closeWithDeliveryOverride")
        self.assertIn("${esc(refusal)}", box)       # the refusal itself is the server's sentence, never a copy
        for ar in ("تقفيل الشيفت وفيه كاش مع المندوب", "عدد الفواتير", "المبلغ مع المندوب", "سبب الإغلاق",
                   "من سيوافق", "رقمه السري", "اعتماد وتقفيل الشيفت", "إلغاء", "اكتب سبب الإغلاق (٣ حروف على الأقل)",
                   "الشخص الذي اخترته لا يملك هذه الصلاحية"):
            self.assertIn(ar, box, ar)
            self.assertIn(f'"{ar}":', EN, ar)       # every word on the box has its English on the English screen
        self.assertIn("say(e1.message)", box)       # a refusal is said in its own words
        self.assertIn("say(e3.message)", box)


class TestTheAPI(PlanCase):
    """٢) الـAPI: الرفض بيدي challenge للكود الجديد، والاستثناء بيقفل فعلاً ويسجّل الأوديت والإشعار."""

    def setUp(self):
        super().setUp()
        approvals.clear()
        self.mgr = people.add_user(self.db, self.ctx, username="mgr", full_name="مدير", password=PW,
                                   role_code="manager", pin=MANAGER_PIN)
        people.add_user(self.db, self.ctx, username="asst", full_name="مساعد", password=PW, role_code="assistant")
        self.cashier = TestClient(self.app)                      # the till's own screen
        self.http_login("asst", PW, client=self.cashier)

    def open_shift(self, opening=10000):
        return self.call("POST", "/api/cash/open", 201, json={"opening_cash": opening})

    def courier_cash(self):
        """A delivery invoice that left with the courier holding 45.00 in cash: the drawer keeps its 100.00."""
        self.open_shift()
        sid = self.draft()
        self.call("PATCH", f"/api/sales/{sid}", json={"kind": "delivery", "delivery": {"address": "عنوان", "fee": 500}})
        self.line(sid, self.pan, packs=1)
        self.complete(sid, [{"method": "cash", "amount": 4500}])
        return sid

    def close_body(self, note):
        return {"shift_id": self.open_shift_id(), "counted_cash": 10000, "note": note, "float_ack": True}

    def shift_status(self):
        """The newest shift's state, open or closed: a closed one is no longer "the open shift"."""
        return self.db.one("SELECT status FROM cash_shifts ORDER BY opened_at DESC")["status"]

    def test_the_refusal_hands_a_challenge_for_the_close(self):
        self.courier_cash()
        reason = "المندوب هيسلّم الفلوس بكرة"
        r = self.cashier.post("/api/cash/close", json=self.close_body(reason),
                              headers={**H, "Idempotency-Key": "close-override-1"})
        self.assertEqual(r.status_code, 409, r.text)                       # the status did not change
        error = r.json()["error"]
        self.assertEqual(error["code"], "deliveries_unsettled")            # nor did the code
        self.assertEqual(error["message"], msg("cash.deliveries_unsettled_blind", count=1))   # nor the sentence
        self.assertEqual(error["details"]["count"], 1)
        self.assertIsNone(error["details"]["amount"])                      # a blind cashier is handed no figure (v3)
        self.assertEqual(error["details"]["permission"], "cash.close")     # the permission the approval is for
        self.assertTrue(error["details"]["challenge"])                     # and the challenge the box needs
        self.assertEqual(self.shift_status(), "open")                      # the refusal still wrote nothing
        # a close that carries no key is bound to nothing, so it hands no challenge: the approval binds the body
        bare = self.cashier.post("/api/cash/close", json=self.close_body(reason), headers=H)
        self.assertEqual(bare.status_code, 409, bare.text)
        self.assertNotIn("challenge", bare.json()["error"]["details"])

    def test_the_approval_closes_the_shift_and_is_audited(self):
        self.courier_cash()
        reason = "المندوب سافر والفلوس هتتحصل بكرة"
        refused = self.cashier.post("/api/cash/close", json=self.close_body(reason),
                                    headers={**H, "Idempotency-Key": "close-override-2"})
        challenge = refused.json()["error"]["details"]["challenge"]
        check = self.cashier.post("/api/approvals/check",
                                  json={"permission": "cash.close", "path": "/api/cash/close", "method": "POST",
                                        "challenge": challenge},
                                  headers={**H, "X-Approver": self.mgr, "X-Approver-Pin": MANAGER_PIN})
        self.assertEqual(check.status_code, 200, check.text)
        token = check.json()["token"]
        # the reason cannot be added after the PIN: the grant is bound to the body the refusal answered
        changed = self.cashier.post("/api/cash/close", json=self.close_body("سبب تاني خالص"),
                                    headers={**H, "Idempotency-Key": "close-override-2", "X-Approval": token})
        self.assertEqual(changed.status_code, 403, changed.text)
        self.assertEqual(changed.json()["error"]["code"], "approval_mismatch")
        self.assertEqual(self.shift_status(), "open")
        # the same body and the same key, with the token: closed, the exception audited, the owner told
        done = self.cashier.post("/api/cash/close", json=self.close_body(reason),
                                 headers={**H, "Idempotency-Key": "close-override-2", "X-Approval": token})
        self.assertEqual(done.status_code, 200, done.text)
        self.assertEqual(self.shift_status(), "closed")
        data = json.loads(self.db.one("SELECT after_json FROM audit_log WHERE action='cash.delivery_override'")
                          ["after_json"])
        self.assertEqual((data["count"], data["amount"], data["authorized_by"], data["reason"]),
                         (1, 4500, self.mgr, reason))
        notices = [n for n in notify.listing(self.db, self.ctx)["items"] if n["kind"] == "cash_delivery_override"]
        self.assertEqual(len(notices), 1)
        self.assertEqual(notices[0]["severity"], "warning")


class TestTheOwnerAlone(PlanCase):
    """SA-03 (review 15/12): the owner alone at night passes the courier-cash guard of his own shift with his own PIN
    and a written reason, the way the cash refund already lets him. A cashier still approves nobody, himself included.
    """

    OWNER_PIN = "9753"

    def setUp(self):
        super().setUp()
        approvals.clear()
        people.set_pin(self.db, self.ctx, self.ctx.user_id, self.OWNER_PIN)     # nobody else has a PIN: he is alone

    def courier_cash(self):
        self.call("POST", "/api/cash/open", 201, json={"opening_cash": 10000})
        sid = self.draft()
        self.call("PATCH", f"/api/sales/{sid}", json={"kind": "delivery", "delivery": {"address": "عنوان", "fee": 500}})
        self.line(sid, self.pan, packs=1)
        self.complete(sid, [{"method": "cash", "amount": 4500}])

    def close_body(self, note):
        return {"shift_id": self.open_shift_id(), "counted_cash": 10000, "note": note, "float_ack": True}

    def shift_status(self):
        return self.db.one("SELECT status FROM cash_shifts ORDER BY opened_at DESC")["status"]

    def refused(self, client, note, key):
        r = client.post("/api/cash/close", json=self.close_body(note), headers={**H, "Idempotency-Key": key})
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(r.json()["error"]["code"], "deliveries_unsettled")
        return r.json()["error"]["details"]["challenge"]

    def check(self, client, who, pin, challenge):
        return client.post("/api/approvals/check",
                           json={"permission": "cash.close", "path": "/api/cash/close", "method": "POST",
                                 "challenge": challenge},
                           headers={**H, "X-Approver": who, "X-Approver-Pin": pin})

    def test_owner_alone_closes_over_courier_cash_with_his_own_pin_and_reason(self):
        self.courier_cash()
        owner = self.ctx.user_id
        self.assertEqual(self.c.get("/api/approvers", headers=H).json()["approvers"], [])   # nothing asked yet
        reason = "المندوب سافر والفلوس هتتحصل بكرة"
        challenge = self.refused(self.c, reason, "owner-alone")
        listed = self.c.get("/api/approvers", headers=H).json()["approvers"]
        self.assertEqual([a["id"] for a in listed], [owner])          # the box lets him choose himself
        check = self.check(self.c, owner, self.OWNER_PIN, challenge)
        self.assertEqual(check.status_code, 200, check.text)
        self.assertTrue(check.json()["ok"])
        done = self.c.post("/api/cash/close", json=self.close_body(reason),
                           headers={**H, "Idempotency-Key": "owner-alone", "X-Approval": check.json()["token"]})
        self.assertEqual(done.status_code, 200, done.text)
        self.assertEqual(self.shift_status(), "closed")
        data = json.loads(self.db.one("SELECT after_json FROM audit_log WHERE action='cash.delivery_override'")
                          ["after_json"])
        self.assertEqual((data["count"], data["amount"], data["authorized_by"], data["reason"], data["self_approved"]),
                         (1, 4500, owner, reason, True))
        notices = [n for n in notify.listing(self.db, self.ctx)["items"] if n["kind"] == "cash_delivery_override"]
        self.assertEqual(len(notices), 1)
        self.assertEqual(self.c.get("/api/approvers", headers=H).json()["approvers"], [])   # used: off the list

    def test_the_override_needs_a_reason_and_the_right_role(self):
        self.courier_cash()
        owner = self.ctx.user_id
        no_override = "SELECT count(*) n FROM audit_log WHERE action='cash.delivery_override'"
        # a cashier with a PIN of his own cannot approve himself: his role approves nobody
        asst = people.add_user(self.db, self.ctx, username="asst", full_name="مساعد", password=PW,
                               role_code="assistant", pin="1357")
        cashier = TestClient(self.app)
        self.http_login("asst", PW, client=cashier)
        challenge = self.refused(cashier, "سبب مكتوب", "cashier-self")
        listed = [a["id"] for a in cashier.get("/api/approvers", headers=H).json()["approvers"]]
        self.assertEqual(listed, [owner])                              # the owner only, never the cashier himself
        self_check = self.check(cashier, asst, "1357", challenge)
        self.assertEqual(self_check.status_code, 403, self_check.text)
        self.assertEqual(self_check.json()["error"]["code"], "approver_invalid")
        self.assertEqual(self.shift_status(), "open")
        # the owner with a wrong PIN: refused, nothing written
        challenge = self.refused(self.c, "المندوب سافر", "owner-wrong-pin")
        wrong = self.check(self.c, owner, "0000", challenge)
        self.assertNotEqual(wrong.status_code, 200, wrong.text)
        self.assertNotIn("token", wrong.json())
        self.assertEqual(self.shift_status(), "open")
        # the owner with his own right PIN and no reason: the PIN is not a reason
        challenge = self.refused(self.c, "", "owner-no-reason")
        check = self.check(self.c, owner, self.OWNER_PIN, challenge)
        self.assertEqual(check.status_code, 200, check.text)
        r = self.c.post("/api/cash/close", json=self.close_body(""),
                        headers={**H, "Idempotency-Key": "owner-no-reason", "X-Approval": check.json()["token"]})
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(r.json()["error"]["code"], "deliveries_override_reason")
        self.assertEqual(self.shift_status(), "open")
        self.assertEqual(self.db.one(no_override)["n"], 0)


if __name__ == "__main__":
    unittest.main()


class TestTheOwnerAloneOtherPaths(TestTheOwnerAlone):
    """Review of #836: the open path, and the self-approval stays on the courier guard only."""

    def test_owner_alone_opens_over_unchecked_courier_cash(self):
        self.courier_cash()
        owner = self.ctx.user_id
        ch = self.refused(self.c, "سبب", "c1")
        tok = self.check(self.c, owner, self.OWNER_PIN, ch).json()["token"]
        r = self.c.post("/api/cash/close", json=self.close_body("سبب"),
                        headers={**H, "Idempotency-Key": "c1", "X-Approval": tok})
        self.assertEqual(r.status_code, 200, r.text)
        body = {"opening_cash": 10000, "note": "المندوب لسه"}
        r = self.c.post("/api/cash/open", json=body, headers={**H, "Idempotency-Key": "o1"})
        self.assertEqual(r.json()["error"]["code"], "deliveries_unchecked_open", r.text)
        ch = r.json()["error"]["details"]["challenge"]
        ids = [a["id"] for a in self.c.get("/api/approvers", headers=H).json()["approvers"]]
        self.assertIn(owner, ids)
        chk = self.c.post("/api/approvals/check",
                          json={"permission": "cash.close", "path": "/api/cash/open", "method": "POST", "challenge": ch},
                          headers={**H, "X-Approver": owner, "X-Approver-Pin": self.OWNER_PIN})
        self.assertEqual(chk.status_code, 200, chk.text)
        r = self.c.post("/api/cash/open", json=body,
                        headers={**H, "Idempotency-Key": "o1", "X-Approval": chk.json()["token"]})
        self.assertEqual(r.status_code, 201, r.text)
        after = json.loads(self.db.one(
            "SELECT after_json FROM audit_log WHERE action='cash.delivery_override_open'")["after_json"])
        self.assertTrue(after.get("self_approved"))

    def test_self_approval_is_refused_for_another_permission_or_path(self):
        self.courier_cash()
        owner = self.ctx.user_id
        ch = self.refused(self.c, "سبب", "c1")
        for perm, path in (("cash.manage", "/api/cash/close"), ("cash.close", "/api/cash/movements")):
            r = self.c.post("/api/approvals/check",
                            json={"permission": perm, "path": path, "method": "POST", "challenge": ch},
                            headers={**H, "X-Approver": owner, "X-Approver-Pin": self.OWNER_PIN})
            self.assertEqual(r.status_code, 422, (perm, path, r.text))
            self.assertNotIn("token", r.json())
