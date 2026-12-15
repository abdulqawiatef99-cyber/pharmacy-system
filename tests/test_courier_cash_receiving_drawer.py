"""Review of 15/12/2026 (P1-3): the courier's cash counts toward the drawer that received it. The rule is for the
hand-in («وصل المبلغ إلى الخزينة») only: the other movements, the zero-cash delivery, the device guard and the
reversal to credit follow the actual receipt. Synthetic data only."""
import unittest
from pathlib import Path

from starlette.testclient import TestClient

from app.core import accounts, messages, people
from tests import test_codex_c3_courier_handin as c3          # the module, so its tests are not collected here
from tests.helpers import OWNER_PW
from tests.test_api import H

PW, MANAGER_PIN = c3.PW, c3.MANAGER_PIN


class TestReceivingDrawer(c3.TestCourierHandInStaysWithItsDrawer):
    """Reuses the two-till fixture of the C3 file; its own tests are not re-run here (they are switched off below)."""

    for _name in [n for n in dir(c3.TestCourierHandInStaysWithItsDrawer) if n.startswith("test_")]:
        locals()[_name] = None
    del _name

    def test_the_unbound_browser_guard_still_refuses_before_any_drawer(self):
        self.open_shift(self.main, 10000)
        sid, _ = self.delivery_on_the_road()
        self.request(self.main, "POST", f"/api/sales/{sid}/delivery", {"status": "delivered"})
        fresh = TestClient(self.main.app, base_url="http://main-fixture:8765", client=("192.0.2.9", 41009))
        self.addCleanup(fresh.close)
        fresh.post("/api/auth/login", json={"username": "owner", "password": OWNER_PW}, headers=H)
        refused = self.request(fresh, "POST", f"/api/sales/{sid}/delivery",
                               {"status": "settled", "confirm_old": True, "confirm_shift": "any"}, 409).json()
        self.assertEqual(refused["error"]["code"], "device_unbound")
        self.assertEqual(self.movements(sid), [])

    def test_a_receiving_till_with_no_open_shift_is_refused_and_nothing_is_written(self):
        self.open_shift(self.main, 10000)
        sid, _ = self.delivery_on_the_road()
        self.request(self.main, "POST", f"/api/sales/{sid}/delivery", {"status": "delivered"})
        refused = self.request(self.sub, "POST", f"/api/sales/{sid}/delivery",
                               {"status": "settled", "confirm_old": True, "confirm_shift": "any"}, 409).json()
        self.assertEqual(refused["error"]["code"], "no_open_shift")
        self.assertEqual(self.movements(sid), [])
        self.assertEqual(self.db.one("SELECT status FROM sale_deliveries WHERE sale_id=?", (sid,))["status"], "delivered")

    def test_history_of_a_closed_shift_is_not_rewritten_and_a_repeat_adds_nothing(self):
        """The shift that sold the sale is really closed (the exception, owner 10/12) before the hand-in lands on
        another till: its ledger rows and its frozen figures stay exactly as they were, and answering the same
        hand-in a second time writes nothing more."""
        a = self.open_shift(self.main, 10000)
        sid, cash_due = self.delivery_on_the_road()
        self.request(self.main, "POST", f"/api/sales/{sid}/delivery", {"status": "delivered"})
        manager = people.add_user(self.db, self.ctx, username="mgr-hist", full_name="مدير", password=PW,
                                  role_code="manager", pin=MANAGER_PIN)
        self.cd.close(accounts.with_approval(self.db, self.ctx, manager, MANAGER_PIN), 10000,
                      note="المندوب لسه معه الفلوس", float_ack=True, shift_id=a)
        rows = lambda: [tuple(r) for r in self.db.all(
            "SELECT id, shift_id, amount, kind, ref_id FROM cash_movements WHERE shift_id=? ORDER BY id", (a,))]
        frozen = lambda: tuple(self.db.one(
            "SELECT status, expected_cash, counted_cash, difference FROM cash_shifts WHERE id=?", (a,)))
        self.assertEqual(self.db.one("SELECT status FROM cash_shifts WHERE id=?", (a,))["status"], "closed")
        ledger, figures = rows(), frozen()
        self.open_shift(self.main, 10000)
        other = self.open_shift(self.sub, 5000)
        self.request(self.sub, "POST", f"/api/sales/{sid}/delivery",
                     {"status": "settled", "confirm_old": True, "confirm_shift": other})
        self.assertEqual(rows(), ledger)                                  # the closed shift's rows: untouched
        self.assertEqual(frozen(), figures)                               # and its frozen figures
        self.assertEqual(self.movements(sid), [(other, cash_due)])
        again = self.request(self.sub, "POST", f"/api/sales/{sid}/delivery",
                             {"status": "settled", "confirm_old": True, "confirm_shift": other}, 409).json()
        self.assertEqual(again["error"]["code"], "delivery_state")        # a repeat is refused, it adds no second row
        self.assertEqual(self.movements(sid), [(other, cash_due)])
        self.assertEqual(rows(), ledger)

    def test_the_reversal_to_credit_follows_the_actual_receipt(self):
        from app.sales import delivery_credit
        a = self.open_shift(self.main, 10000)
        cust = self.s.create_customer(self.ctx, name="عميل", credit_limit=1000000)
        sid = self.s.create(self.ctx, cust)
        self.s.add_line(self.ctx, sid, self.pan, units=2)
        self.s.set_details(self.ctx, sid, {"kind": "delivery", "delivery": {"address": "ش", "phone": "0100", "fee": 1000}})
        total = self.s.get(self.ctx, sid)["total"]
        f = self.s.safety_check(self.ctx, sid)
        self.request(self.main, "POST", f"/api/sales/{sid}/complete",
                     {"payments": [{"method": "cash", "amount": total}],
                      "safety_decisions": {str(i): "ok" for i in range(len(f))}})
        self.request(self.main, "POST", f"/api/sales/{sid}/delivery", {"status": "delivered"})
        other = self.open_shift(self.sub, 5000)
        self.request(self.sub, "POST", f"/api/sales/{sid}/delivery",
                     {"status": "settled", "confirm_old": True, "confirm_shift": other})
        due = self.expected(self.sub) - 5000
        self.assertGreater(due, 0)
        delivery_credit.to_credit(self.db, self.ctx, sid, "تصحيح تجربة")
        # the reversal leaves the drawer that took the money, only while that shift is open
        rows = [(r["shift_id"], r["amount"]) for r in self.db.all(
            "SELECT shift_id, amount FROM cash_movements WHERE ref_id=? ORDER BY created_at", (sid,))]
        self.assertEqual(rows[0], (other, due))
        self.assertEqual(sum(a for _, a in rows if _ == other), 0)
        self.assertNotIn(a, [s for s, _ in rows])

    def test_the_drawer_named_is_the_receiving_one_even_when_another_branch_has_the_same_register_number(self):
        """Registers are keyed (org, branch, id). A second branch with a register of the very same number and another
        name must never be the name the question shows."""
        self.open_shift(self.main, 10000)
        sid, _ = self.delivery_on_the_road()
        self.request(self.main, "POST", f"/api/sales/{sid}/delivery", {"status": "delivered"})
        receiving = self.open_shift(self.sub, 5000)
        with self.db.transaction():
            self.db.execute("INSERT INTO branches (id, org_id, name) VALUES ('br-dup', ?, 'فرع تاني')", (self.ctx.org_id,))
            # the look-alikes are written FIRST in table order (negative rowids), so a lookup by the number alone
            # would find them before the real drawer
            for n, rid in enumerate((1, self.sub_register), start=1):
                self.db.execute("DELETE FROM registers WHERE org_id=? AND branch_id='br-dup' AND id=?", (self.ctx.org_id, rid))
                self.db.execute("INSERT INTO registers (rowid, org_id, branch_id, id, name) VALUES (?, ?, 'br-dup', ?, 'x')",
                                (-n, self.ctx.org_id, rid))
        asked = self.request(self.sub, "POST", f"/api/sales/{sid}/delivery", {"status": "settled"}, 409).json()
        self.assertEqual(asked["error"]["details"]["shift_id"], receiving)
        self.assertEqual(asked["error"]["details"]["register_name"], "الجهاز الفرعي")
        self.assertNotIn("فرع تاني", str(asked["error"]["details"]))

    def test_the_main_till_receiving_is_named_as_the_main_till(self):
        a = self.open_shift(self.main, 10000)
        sid, _ = self.delivery_on_the_road()
        self.request(self.main, "POST", f"/api/sales/{sid}/delivery", {"status": "delivered"})
        manager = people.add_user(self.db, self.ctx, username="mgr-rd", full_name="مدير", password=PW,
                                  role_code="manager", pin=MANAGER_PIN)
        self.cd.close(accounts.with_approval(self.db, self.ctx, manager, MANAGER_PIN), 10000,
                      note="المندوب لسه معه الفلوس", float_ack=True, shift_id=a)
        self.open_shift(self.main, 10000)
        asked = self.request(self.main, "POST", f"/api/sales/{sid}/delivery", {"status": "settled"}, 409).json()
        name = self.db.one("SELECT name FROM registers WHERE id=1 AND org_id=?", (self.ctx.org_id,))["name"]
        self.assertEqual(asked["error"]["details"]["register_name"], name)

    def test_a_yes_for_a_drawer_that_is_no_longer_the_receiving_one_asks_again_and_writes_nothing(self):
        """The cashier was shown the main till's open shift; before his yes the main till closed that shift and opened
        another. The yes names the drawer he saw, the server resolves the current one inside the posting transaction,
        finds a different shift, asks again with the current drawer and writes nothing. The client never picks."""
        a = self.open_shift(self.main, 10000)
        sid, cash_due = self.delivery_on_the_road()
        self.request(self.main, "POST", f"/api/sales/{sid}/delivery", {"status": "delivered"})
        manager = people.add_user(self.db, self.ctx, username="mgr-sw", full_name="مدير", password=PW,
                                  role_code="manager", pin=MANAGER_PIN)
        approver = accounts.with_approval(self.db, self.ctx, manager, MANAGER_PIN)
        self.cd.close(approver, 10000, note="المندوب لسه معه الفلوس", float_ack=True, shift_id=a)
        seen = self.open_shift(self.main, 10000)
        asked = self.request(self.main, "POST", f"/api/sales/{sid}/delivery", {"status": "settled"}, 409).json()
        self.assertEqual(asked["error"]["details"]["shift_id"], seen)
        self.cd.close(approver, 10000, note="المندوب لسه معه الفلوس", float_ack=True, shift_id=seen)   # the till moves on
        current = self.open_shift(self.main, 10000)
        stale = self.request(self.main, "POST", f"/api/sales/{sid}/delivery",
                             {"status": "settled", "confirm_old": True, "confirm_shift": seen}, 409).json()
        self.assertEqual(stale["error"]["code"], "old_delivery_confirm")
        self.assertEqual(stale["error"]["details"]["shift_id"], current)      # the question now names the real drawer
        self.assertEqual(self.movements(sid), [])                             # no write on the stale yes
        self.assertEqual(self.db.one("SELECT status FROM sale_deliveries WHERE sale_id=?", (sid,))["status"], "delivered")
        self.request(self.main, "POST", f"/api/sales/{sid}/delivery",
                     {"status": "settled", "confirm_old": True, "confirm_shift": current})
        self.assertEqual(self.movements(sid), [(current, cash_due)])

    def test_a_yes_from_another_till_than_the_one_asked_is_asked_again(self):
        a = self.open_shift(self.main, 10000)
        sid, cash_due = self.delivery_on_the_road()
        self.request(self.main, "POST", f"/api/sales/{sid}/delivery", {"status": "delivered"})
        manager = people.add_user(self.db, self.ctx, username="mgr-sw2", full_name="مدير", password=PW,
                                  role_code="manager", pin=MANAGER_PIN)
        self.cd.close(accounts.with_approval(self.db, self.ctx, manager, MANAGER_PIN), 10000,
                      note="المندوب لسه معه الفلوس", float_ack=True, shift_id=a)
        main_shift = self.open_shift(self.main, 10000)
        sub_shift = self.open_shift(self.sub, 5000)
        stale = self.request(self.sub, "POST", f"/api/sales/{sid}/delivery",
                             {"status": "settled", "confirm_old": True, "confirm_shift": main_shift}, 409).json()
        self.assertEqual(stale["error"]["details"]["shift_id"], sub_shift)    # it is the sub till's drawer now
        self.assertEqual(self.movements(sid), [])

    def test_a_bare_yes_over_http_is_not_a_yes(self):
        a = self.open_shift(self.main, 10000)
        sid, _ = self.delivery_on_the_road()
        self.request(self.main, "POST", f"/api/sales/{sid}/delivery", {"status": "delivered"})
        manager = people.add_user(self.db, self.ctx, username="mgr-sw3", full_name="مدير", password=PW,
                                  role_code="manager", pin=MANAGER_PIN)
        self.cd.close(accounts.with_approval(self.db, self.ctx, manager, MANAGER_PIN), 10000,
                      note="المندوب لسه معه الفلوس", float_ack=True, shift_id=a)
        self.open_shift(self.main, 10000)
        bare = self.request(self.main, "POST", f"/api/sales/{sid}/delivery",
                            {"status": "settled", "confirm_old": True}, 409).json()
        self.assertEqual(bare["error"]["code"], "old_delivery_confirm")
        self.assertEqual(self.movements(sid), [])

    def test_a_yes_naming_another_drawer_is_refused_even_after_the_till_is_rebound_to_the_selling_one(self):
        """The cashier was shown the sub till's drawer. Before his yes the sub device is rebound to the main register,
        where the shift that sold the invoice is still open — so the money would land on a drawer he was never shown,
        and a check that only asks "would a brand-new click ask?" would let it through. A yes naming another drawer
        always asks again, with no write."""
        a = self.open_shift(self.main, 10000)
        sid, cash_due = self.delivery_on_the_road()
        self.request(self.main, "POST", f"/api/sales/{sid}/delivery", {"status": "delivered"})
        b = self.open_shift(self.sub, 5000)
        asked = self.request(self.sub, "POST", f"/api/sales/{sid}/delivery", {"status": "settled"}, 409).json()
        self.assertEqual(asked["error"]["details"]["shift_id"], b)          # the question named the sub drawer
        self.request(self.sub, "POST", "/api/settings/registers/bind", {"register_id": 1})   # the same screen, now on A
        self.assertEqual(self.db.one("SELECT id FROM cash_shifts WHERE register_id=1 AND status='open' AND org_id=?",
                                     (self.ctx.org_id,))["id"], a)
        stale = self.request(self.sub, "POST", f"/api/sales/{sid}/delivery",
                             {"status": "settled", "confirm_old": True, "confirm_shift": b}, 409).json()
        self.assertEqual(stale["error"]["code"], "old_delivery_confirm")
        self.assertEqual(stale["error"]["details"]["shift_id"], a)          # asked again, naming the real drawer
        self.assertEqual(self.movements(sid), [])
        self.assertEqual(self.db.one("SELECT status FROM sale_deliveries WHERE sale_id=?", (sid,))["status"], "delivered")
        self.request(self.sub, "POST", f"/api/sales/{sid}/delivery",
                     {"status": "settled", "confirm_old": True, "confirm_shift": a})
        self.assertEqual(self.movements(sid), [(a, cash_due)])

    def test_a_fresh_click_on_the_selling_till_is_still_one_step(self):
        """Nothing changed between the click and the post: same till, its own open shift that sold the invoice. No
        question, no echo, one step — the confirmation is only for money that would land on another drawer."""
        self.open_shift(self.main, 10000)
        sid, cash_due = self.delivery_on_the_road()
        self.request(self.main, "POST", f"/api/sales/{sid}/delivery", {"status": "delivered"})
        self.request(self.main, "POST", f"/api/sales/{sid}/delivery", {"status": "settled"})
        self.assertEqual(len(self.movements(sid)), 1)
        self.assertEqual(self.movements(sid)[0][1], cash_due)

    def test_the_second_question_says_the_drawer_changed_in_both_languages(self):
        """The re-ask is not a repeat of the first question: its lead-in says the receiving drawer changed, in Arabic
        and in English, while the first prompt keeps its own wording. Same code, so the screen keeps asking."""
        a = self.open_shift(self.main, 10000)
        sid, cash_due = self.delivery_on_the_road()
        self.request(self.main, "POST", f"/api/sales/{sid}/delivery", {"status": "delivered"})
        b = self.open_shift(self.sub, 5000)
        first = self.request(self.sub, "POST", f"/api/sales/{sid}/delivery", {"status": "settled"}, 409).json()
        self.request(self.sub, "POST", "/api/settings/registers/bind", {"register_id": 1})
        stale = self.request(self.sub, "POST", f"/api/sales/{sid}/delivery",
                             {"status": "settled", "confirm_old": True, "confirm_shift": b}, 409).json()
        self.assertEqual(stale["error"]["code"], "old_delivery_confirm")     # the screen keeps asking
        ar_first = messages.msg("sale.old_delivery_confirm", sale_no=first["error"]["details"]["sale_no"],
                                amount=f'{first["error"]["details"]["amount"] // 100}.{first["error"]["details"]["amount"] % 100:02d}')
        ar_second = messages.msg("sale.old_delivery_drawer_changed", sale_no=stale["error"]["details"]["sale_no"],
                                 amount=f'{stale["error"]["details"]["amount"] // 100}.{stale["error"]["details"]["amount"] % 100:02d}')
        self.assertEqual(first["error"]["message"], ar_first)               # the normal first prompt is unchanged
        self.assertEqual(stale["error"]["message"], ar_second)              # the re-ask says the drawer changed
        self.assertNotEqual(ar_first, ar_second)
        self.assertIn("اتغيّر", ar_second)
        self.assertNotIn("اتغيّر", ar_first)
        en_first = messages.msg_en("sale.old_delivery_confirm", sale_no=1, amount="50.00")
        en_second = messages.msg_en("sale.old_delivery_drawer_changed", sale_no=1, amount="50.00")
        self.assertIn("changed", en_second)
        self.assertNotIn("changed", en_first)
        self.assertIn("Check the drawer again", en_second)
        # and the English screen really gets it: the route translates the refusal through the same catalog
        r = self.sub.request("POST", f"/api/sales/{sid}/delivery", headers={**H, "X-UI-Lang": "en"},
                             json={"status": "settled", "confirm_old": True, "confirm_shift": b})
        self.assertEqual(r.status_code, 409, r.text)
        self.assertIn("the drawer receiving the money changed", r.json()["error"]["message"])
        self.assertEqual(self.movements(sid), [])


class TestTheScreen(unittest.TestCase):
    def test_the_confirmation_names_the_drawer_in_both_languages(self):
        js = Path("app/web/app.js").read_text(encoding="utf-8")
        start = js.index("async function openDeliveries(")
        fn = js[start:js.index("\n}\n", start)]
        self.assertIn('L("الخزينة")}: ${dt.register_name}', fn)
        self.assertIn("shiftSeen = dt.shift_id", fn)                 # the yes echoes the drawer the question showed
        self.assertIn("for (;;)", fn)                                # and a changed drawer is asked again, not toasted
        self.assertIn('"الخزينة": "Drawer"', Path("app/web/i18n-en.js").read_text(encoding="utf-8"))
