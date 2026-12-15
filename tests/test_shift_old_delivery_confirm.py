"""Review of 15/12/2026 (shift-cash-close-review.md, P1-1): «وصل المبلغ إلى الخزينة» adds the invoice's cash to
the drawer that is open NOW, and for an invoice from an older shift or day it is the only cheap exit — guard v3
blocks every close until it is pressed. So it asks first, with the sale's date and the amount, and settles exactly
as it did before once the cashier confirms. Nothing else changes: same movement, same amount, same drawer.
Synthetic data only."""
import unittest
from dataclasses import replace
from pathlib import Path

from starlette.testclient import TestClient

from app import config
from app.api.app import create_app
from app.core import accounts, people
from app.purchasing.service import Purchasing
from tests.helpers import OWNER_PW
from tests.test_api import H
from tests.test_cashier_acceptance import Base

SETTINGS = "/api/settings/registers"
PW = "Staff-Pass-2026"
MANAGER_PIN = "2468"


class TestOldDeliveryConfirm(Base):
    def setUp(self):
        super().setUp()
        settings = replace(config.load(), data_dir=self.tmp, upload_dir=self.tmp / "up",
                           backup_dir=self.tmp / "backups", allowed_hosts=("main-fixture",))
        app = create_app(self.db, settings, Purchasing(self.db, settings))
        self.main = TestClient(app, client=("127.0.0.1", 41000), base_url="http://127.0.0.1")
        self.sub = TestClient(app, base_url="http://main-fixture:8765", client=("192.0.2.2", 41001))
        self.addCleanup(self.main.close)
        self.addCleanup(self.sub.close)
        for client in (self.main, self.sub):
            self.assertEqual(client.post("/api/auth/login", json={"username": "owner", "password": OWNER_PW},
                                         headers=H).status_code, 200)
        self.sub_register = self.request(self.main, "POST", SETTINGS, {"name": "الجهاز الفرعي"}, 201).json()["id"]
        self.request(self.sub, "POST", SETTINGS + "/bind", {"register_id": self.sub_register})

    def request(self, client, method, path, data=None, status=200):
        response = client.request(method, path, json=data, headers=H)
        self.assertEqual(response.status_code, status, response.text)
        return response

    def open_shift(self, client, opening):
        return self.request(client, "POST", "/api/cash/open", {"opening_cash": opening}, 201).json()["id"]

    def delivery_on_the_road(self, card=0):
        """A delivery: paid in cash by default, or on the card (nothing for the drawer to receive)."""
        sid = self.s.create(self.ctx)
        self.s.add_line(self.ctx, sid, self.pan, units=2)
        self.s.set_details(self.ctx, sid, {"kind": "delivery",
                                           "delivery": {"address": "شارع تجربة", "phone": "0100", "fee": 1000}})
        total = self.s.get(self.ctx, sid)["total"]
        findings = self.s.safety_check(self.ctx, sid)
        if card:
            # a card payment names the machine it went through; a cashless delivery is what the drawer never sees
            channel = next(c["id"] for c in self.request(self.main, "GET", "/api/payment-channels")
                           .json()["channels"] if c["kind"] == "card")
            done = self.request(self.main, "POST", f"/api/sales/{sid}/complete",
                                {"payments": [{"method": "card", "amount": total, "channel_id": channel}],
                                 "safety_decisions": {str(i): "ok" for i in range(len(findings))}}).json()
        else:
            done = self.request(self.main, "POST", f"/api/sales/{sid}/complete",
                                {"payments": [{"method": "cash", "amount": total}],
                                 "safety_decisions": {str(i): "ok" for i in range(len(findings))}}).json()
        self.assertEqual(done["delivery"]["status"], "out")
        return sid, done["delivery"]["cash_due"]

    def close_with_approval(self, shift_id, opening):
        manager = people.add_user(self.db, self.ctx, username="mgr-old", full_name="مدير", password=PW,
                                  role_code="manager", pin=MANAGER_PIN)
        approved = accounts.with_approval(self.db, self.ctx, manager, MANAGER_PIN)
        self.cd.close(approved, opening, note="المندوب لسه معه الفلوس", float_ack=True, shift_id=shift_id)

    def movements(self, sid):
        return [(r["shift_id"], r["amount"]) for r in
                self.db.all("SELECT shift_id, amount FROM cash_movements WHERE ref_id=? ORDER BY created_at", (sid,))]

    def expected(self, client):
        return self.request(client, "GET", "/api/cash/current").json()["expected_cash"]

    def delivery_state(self, sid):
        return self.db.one("SELECT status FROM sale_deliveries WHERE sale_id=?", (sid,))["status"]

    def settle(self, sid, **body):
        return self.main.request("POST", f"/api/sales/{sid}/delivery", json={"status": "settled", **body}, headers=H)

    def test_an_invoice_from_a_closed_shift_asks_before_its_cash_lands(self):
        sold_in = self.open_shift(self.main, 10000)
        sid, cash_due = self.delivery_on_the_road()
        self.request(self.main, "POST", f"/api/sales/{sid}/delivery", {"status": "delivered"})
        self.close_with_approval(sold_in, 10000)
        today = self.open_shift(self.main, 10000)
        refused = self.settle(sid)
        self.assertEqual(refused.status_code, 409, refused.text)
        self.assertEqual(refused.json()["error"]["code"], "old_delivery_confirm")
        self.assertEqual(self.movements(sid), [])                       # nothing reached any drawer
        self.assertEqual(self.delivery_state(sid), "delivered")          # and the invoice did not move on
        self.assertEqual(self.expected(self.main), 10000)               # today's drawer is untouched
        self.assertEqual(self.db.one("SELECT count(*) n FROM audit_log WHERE action='delivery.settled'"
                                     " AND entity_id=?", (sid,))["n"], 0)
        self.assertNotEqual(sold_in, today)

    def test_the_question_carries_the_sale_date_and_the_amount(self):
        sold_in = self.open_shift(self.main, 10000)
        sid, cash_due = self.delivery_on_the_road()
        sale = self.db.one("SELECT sale_no, completed_at FROM sales WHERE id=?", (sid,))
        self.request(self.main, "POST", f"/api/sales/{sid}/delivery", {"status": "delivered"})
        self.close_with_approval(sold_in, 10000)
        self.open_shift(self.main, 10000)
        error = self.settle(sid).json()["error"]
        self.assertEqual(error["details"]["sale_no"], sale["sale_no"])
        self.assertEqual(error["details"]["sale_date"], sale["completed_at"])   # the sale's own day, not today's
        self.assertEqual(error["details"]["amount"], cash_due)
        self.assertIn(str(sale["sale_no"]), error["message"])
        self.assertIn("من خارج الشيفت المفتوح", error["message"])

    def test_confirming_settles_into_the_drawer_it_would_have_landed_on(self):
        sold_in = self.open_shift(self.main, 10000)
        sid, cash_due = self.delivery_on_the_road()
        self.request(self.main, "POST", f"/api/sales/{sid}/delivery", {"status": "delivered"})
        self.close_with_approval(sold_in, 10000)
        successor = self.open_shift(self.main, 10000)
        done = self.s.delivery_status(self.ctx, sid, "settled", confirm_old=True)
        self.assertEqual(done["delivery"]["status"], "settled")
        self.assertEqual(self.movements(sid), [(successor, cash_due)])   # same drawer, same amount as before
        self.assertEqual(self.expected(self.main), 10000 + cash_due)

    def test_a_hand_in_inside_the_selling_shift_is_never_asked(self):
        shift = self.open_shift(self.main, 10000)
        sid, cash_due = self.delivery_on_the_road()
        self.request(self.main, "POST", f"/api/sales/{sid}/delivery", {"status": "delivered"})
        self.request(self.main, "POST", f"/api/sales/{sid}/delivery", {"status": "settled"})
        self.assertEqual(self.movements(sid), [(shift, cash_due)])
        self.assertEqual(self.delivery_state(sid), "settled")

    def test_another_till_settling_while_the_selling_shift_is_open_is_not_asked(self):
        sold_in = self.open_shift(self.main, 10000)
        sid, cash_due = self.delivery_on_the_road()
        self.request(self.main, "POST", f"/api/sales/{sid}/delivery", {"status": "delivered"})
        self.open_shift(self.sub, 5000)
        self.request(self.sub, "POST", f"/api/sales/{sid}/delivery", {"status": "settled"})
        self.assertEqual(self.movements(sid), [(sold_in, cash_due)])
        self.assertEqual(self.expected(self.sub), 5000)

    def test_an_invoice_from_an_earlier_day_is_asked_even_in_its_own_shift(self):
        shift = self.open_shift(self.main, 10000)
        sid, _ = self.delivery_on_the_road()
        self.request(self.main, "POST", f"/api/sales/{sid}/delivery", {"status": "delivered"})
        # the invoice was completed yesterday and is only being settled now, in a shift opened today
        with self.db.transaction():
            self.db.execute("UPDATE sales SET completed_at='2026-12-14T09:00:00.000000Z' WHERE id=?", (sid,))
        refused = self.settle(sid)
        self.assertEqual(refused.status_code, 409, refused.text)
        self.assertEqual(refused.json()["error"]["code"], "old_delivery_confirm")
        self.assertEqual(self.movements(sid), [])
        self.assertEqual(self.expected(self.main), 10000)
        self.assertEqual(self.delivery_state(sid), "delivered")
        self.assertNotEqual(shift, None)

    def test_a_card_delivery_asks_nothing(self):
        sold_in = self.open_shift(self.main, 10000)
        sid, cash_due = self.delivery_on_the_road(card=1)
        self.assertEqual(cash_due, 0)
        self.request(self.main, "POST", f"/api/sales/{sid}/delivery", {"status": "delivered"})
        self.close_with_approval(sold_in, 10000)
        self.open_shift(self.main, 10000)
        self.request(self.main, "POST", f"/api/sales/{sid}/delivery", {"status": "settled"})   # no cash, no question
        self.assertEqual(self.delivery_state(sid), "settled")
        self.assertEqual(self.movements(sid), [])


    def test_the_confirmation_goes_through_the_route_that_carries_it(self):
        sold_in = self.open_shift(self.main, 10000)
        sid, cash_due = self.delivery_on_the_road()
        self.request(self.main, "POST", f"/api/sales/{sid}/delivery", {"status": "delivered"})
        self.close_with_approval(sold_in, 10000)
        today = self.open_shift(self.main, 10000)
        self.request(self.main, "POST", f"/api/sales/{sid}/delivery", {"status": "settled", "confirm_old": True})
        self.assertEqual(self.delivery_state(sid), "settled")
        self.assertEqual(self.movements(sid), [(today, cash_due)])

    def test_only_a_real_yes_counts(self):
        """A string is not a yes: the route reads the JSON boolean, so a client that sends "true" is still asked
        (and a "false" can never be read as a confirmation)."""
        sold_in = self.open_shift(self.main, 10000)
        sid, _ = self.delivery_on_the_road()
        self.request(self.main, "POST", f"/api/sales/{sid}/delivery", {"status": "delivered"})
        self.close_with_approval(sold_in, 10000)
        self.open_shift(self.main, 10000)
        for flag in ("true", "false", 1):
            refused = self.main.request("POST", f"/api/sales/{sid}/delivery",
                                        json={"status": "settled", "confirm_old": flag}, headers=H)
            self.assertEqual(refused.status_code, 409, flag)
            self.assertEqual(refused.json()["error"]["code"], "old_delivery_confirm", flag)
        self.assertEqual(self.movements(sid), [])
        self.assertEqual(self.delivery_state(sid), "delivered")


    def test_the_yes_does_not_replace_a_permission(self):
        """The flag is an answer to a question, not a permission: without sales.create the same refusal comes back
        before the question is ever asked, and nothing is written."""
        from app.core.errors import Forbidden
        sold_in = self.open_shift(self.main, 10000)
        sid, _ = self.delivery_on_the_road()
        self.request(self.main, "POST", f"/api/sales/{sid}/delivery", {"status": "delivered"})
        self.close_with_approval(sold_in, 10000)
        self.open_shift(self.main, 10000)
        no_sales = replace(self.ctx, permissions=frozenset(p for p in self.ctx.permissions if p != "sales.create"))
        with self.assertRaises(Forbidden) as e:
            self.s.delivery_status(no_sales, sid, "settled", confirm_old=True)
        self.assertEqual(e.exception.code, "approval_required")   # ctx.require: the permission is asked first
        self.assertEqual(self.movements(sid), [])
        self.assertEqual(self.delivery_state(sid), "delivered")


    def test_a_card_delivery_of_a_closed_shift_settles_with_no_open_shift(self):
        """Review blocker: a card-paid delivery belongs to a closed shift and no new one is open. Before this patch it
        settled with no cash row; the confirmation must not turn that into no_open_shift."""
        sold_in = self.open_shift(self.main, 10000)
        sid, cash_due = self.delivery_on_the_road(card=1)
        self.assertEqual(cash_due, 0)
        self.request(self.main, "POST", f"/api/sales/{sid}/delivery", {"status": "delivered"})
        self.close_with_approval(sold_in, 10000)
        self.assertIsNone(self.db.one("SELECT id FROM cash_shifts WHERE status='open'"))   # no open shift at all
        self.request(self.main, "POST", f"/api/sales/{sid}/delivery", {"status": "settled"})
        self.assertEqual(self.delivery_state(sid), "settled")
        self.assertEqual(self.movements(sid), [])

    def test_the_answer_is_given_once_per_invoice(self):
        sold_in = self.open_shift(self.main, 10000)
        sid, _ = self.delivery_on_the_road()
        self.request(self.main, "POST", f"/api/sales/{sid}/delivery", {"status": "delivered"})
        self.close_with_approval(sold_in, 10000)
        self.open_shift(self.main, 10000)
        self.s.delivery_status(self.ctx, sid, "settled", confirm_old=True)
        again = self.settle(sid)                                        # already settled: the state refuses it,
        self.assertEqual(again.status_code, 409)                        # not the old-delivery question again
        self.assertEqual(again.json()["error"]["code"], "delivery_state")


class TestTheScreen(unittest.TestCase):
    """The open deliveries screen asks with the sale's date and the amount, and sends the yes only after it."""

    @classmethod
    def setUpClass(cls):
        js = Path("app/web/app.js").read_text(encoding="utf-8")
        start = js.index("async function openDeliveries(")
        cls.fn = js[start:js.index("\n}\n", start)]
        cls.en = Path("app/web/i18n-en.js").read_text(encoding="utf-8")

    def test_it_asks_on_the_refusal_code_and_shows_date_and_amount(self):
        self.assertIn('er.code !== "old_delivery_confirm"', self.fn)
        self.assertIn("dayDmy(dt.sale_date)", self.fn)
        self.assertIn("money(dt.amount)", self.fn)
        self.assertIn("confirm(", self.fn)

    def test_the_first_request_carries_no_yes_and_cancel_sends_nothing(self):
        self.assertIn("confirmOld ? { status: b.dataset.dst, confirm_old: true } : { status: b.dataset.dst }", self.fn)
        self.assertIn("send(false)", self.fn)
        self.assertLess(self.fn.index("if (!confirm("), self.fn.index("send(true)"))

    def test_the_native_dialog_labels_go_through_the_dictionary(self):
        # a native confirm() is outside the page the translator walks: each label is translated by hand here
        self.assertIn("I18N.on ? trString(ar) || ar : ar", self.fn)
        for label in ("تاريخ البيع", "المبلغ", "ج"):
            self.assertIn(f'L("{label}")', self.fn)

    def test_the_new_word_has_its_english(self):
        self.assertIn('"تاريخ البيع": "Sale date"', self.en)
