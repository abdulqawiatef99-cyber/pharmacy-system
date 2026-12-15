"""فتح الشيفت: فاتورة توصيل «out» مابتديهاش أي مسار استثناء — الدرج يقفل والصيدلية ماتبيعش.

Owner 10/12/2026 asked that a shift not close before the courier's invoices are checked and taken. The open
guard was the build's own addition, and it has no override: one delivery the courier never marked «تم التسليم»
(a card delivery, or one from yesterday evening) refuses every open, and neither the owner nor a manager with his
PIN can get past it. The pharmacy then cannot sell at all until someone marks delivered an invoice that was not
delivered, or cancels it — the guard forces a false record to reopen the drawer.

This file proves the lockout and pins the fix: the open gets the same override the close already has (his PIN, a
written reason, an audit row, a notice to the owner), and the override box survives a float that came up short.
Synthetic data only.
"""
import re
from pathlib import Path

from app.core import accounts, notify, people
from app.core.errors import Conflict
from app.core.messages import MESSAGES, translate
from tests.test_shift_delivery_guard import MANAGER_PIN, PW, Guard

ROOT = Path(__file__).resolve().parents[1]
REASON = "المندوب مارجعش يعلّم التسليم امبارح والدرج لازم يفتح"


class TestOpenOverride(Guard):
    def no_shift(self):
        self.close_shift()
        self.assertIsNone(self.open_shift_id())

    def manager(self):
        return people.add_user(self.db, self.ctx, username="mgr", full_name="Manager", password=PW,
                               role_code="manager", pin=MANAGER_PIN)

    def test_a_manager_with_his_pin_and_a_written_reason_can_open(self):
        self.no_shift()
        self.delivery(card=True)            # paid by card: no cash is at stake at all
        with self.assertRaises(Conflict) as e:
            self.cd.open(self.ctx, 0)
        self.assertEqual(e.exception.code, "deliveries_unchecked_open")
        self.assertEqual(e.exception.details.get("permission"), "cash.close")   # the box needs to know the PIN's for
        approved = accounts.with_approval(self.db, self.ctx, self.manager(), MANAGER_PIN)
        self.cd.open(approved, 0, note=REASON)
        self.assertIsNotNone(self.open_shift_id())

    def test_the_open_override_is_audited_and_the_owner_is_told(self):
        self.no_shift()
        self.delivery(card=True)
        approved = accounts.with_approval(self.db, self.ctx, self.manager(), MANAGER_PIN)
        self.cd.open(approved, 0, note=REASON)
        row = self.db.one("SELECT after_json FROM audit_log WHERE action='cash.delivery_override_open'")
        self.assertIsNotNone(row)
        self.assertIn(REASON, row["after_json"])
        notices = [n for n in notify.listing(self.db, self.ctx)["items"] if n["kind"] == "cash_delivery_override"]
        self.assertTrue(notices)

    def test_the_open_override_needs_a_written_reason(self):
        self.no_shift()
        self.delivery(card=True)
        approved = accounts.with_approval(self.db, self.ctx, self.manager(), MANAGER_PIN)
        with self.assertRaises(Conflict) as e:
            self.cd.open(approved, 0, note="اب")
        self.assertEqual(e.exception.code, "deliveries_unchecked_open_reason")
        self.assertIsNone(self.open_shift_id())

    def test_a_cashier_with_a_written_reason_still_cannot_open(self):
        self.no_shift()
        self.delivery(card=True)
        people.add_user(self.db, self.ctx, username="asst2", full_name="A", password=PW, role_code="assistant")
        cashier = self.login("asst2", PW)
        with self.assertRaises(Conflict) as e:
            self.cd.open(cashier, 0, note=REASON)
        self.assertEqual(e.exception.code, "deliveries_unchecked_open")
        self.assertIsNone(self.open_shift_id())

    def test_the_new_sentence_has_english_and_no_arabic(self):
        entry = MESSAGES["cash.deliveries_unchecked_open_reason"]
        self.assertTrue(entry["ar"].strip() and entry["en"].strip())
        self.assertIsNone(re.search(r"[\u0600-\u06FF]", entry["en"]))
        self.assertEqual(translate(entry["ar"]), entry["en"])


class TestOverrideBoxSurvivesAShortFloat(Guard):
    """The close override is refused a second time by the float check, and the box must answer that too."""

    def test_the_box_handles_the_float_refusal(self):
        js = (ROOT / "app/web/app.js").read_text(encoding="utf-8")
        start = js.index("async function closeWithDeliveryOverride")
        end = js.index("\n}\n", start)
        body = js[start:end]
        self.assertIn("float_short_needs_ack", body)        # the box answers the float check, not only the guard
        self.assertIn("float_ack", body)
        self.assertIn("askFloatReason", body)


class TestTheApprovedCloseAsksTheFloatFirst(Guard):
    """The sequence the box now runs: the guard, the PIN, then the float's own confirmation on the same body."""

    def test_the_float_refusal_comes_after_the_pin_and_the_second_pass_closes(self):
        manager = people.add_user(self.db, self.ctx, username="mgr", full_name="Manager", password=PW,
                                  role_code="manager", pin=MANAGER_PIN)
        approved = accounts.with_approval(self.db, self.ctx, manager, MANAGER_PIN)
        self.delivery()
        reason = "المندوب هيسلّم بكرة والفكة ناقصة عشان الكاش معاه"
        counted = self.expected()
        with self.assertRaises(Conflict) as e:      # the PIN is right and the guard passes: the float answers
            self.cd.close(approved, counted, note=reason, float_ack=False, shift_id=self.open_shift_id())
        self.assertEqual(e.exception.code, "float_short_needs_ack")
        self.assertEqual(self.shift_status(), "open")
        r = self.cd.close(approved, counted, note=reason, float_ack=True, shift_id=self.open_shift_id())   # 2nd pass
        self.assertEqual(r["status"], "closed")
        self.assertEqual(self.db.one("SELECT count(*) n FROM audit_log WHERE action='cash.delivery_override'")["n"], 1)
