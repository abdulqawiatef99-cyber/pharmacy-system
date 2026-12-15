"""Codex C3 (reviews/codex-audits-2026-12-10.md, section 2; app/api/app.py:3441, 3699, app/sales/cash.py:65): a
courier's hand-in was recorded on whichever drawer was open when the money was handed in, not on the drawer that
sold the delivery. In a pharmacy with more than one till that is another device's shift: its expected cash grew by
money it never received (so its close showed a shortage), and the drawer that sold the sale never saw it.

The hand-in now follows the sale: the shift the sale belongs to while it is still open, otherwise the open shift of
the register that sale was made on. Synthetic data only."""
from dataclasses import replace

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


class TestCourierHandInStaysWithItsDrawer(Base):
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

    def delivery_on_the_road(self):
        """A delivery paid in cash: the courier carries the money, nothing entered the drawer yet."""
        sid = self.s.create(self.ctx)
        self.s.add_line(self.ctx, sid, self.pan, units=2)
        self.s.set_details(self.ctx, sid, {"kind": "delivery",
                                           "delivery": {"address": "شارع تجربة", "phone": "0100", "fee": 1000}})
        total = self.s.get(self.ctx, sid)["total"]          # the delivery fee is part of it
        findings = self.s.safety_check(self.ctx, sid)
        done = self.request(self.main, "POST", f"/api/sales/{sid}/complete",
                            {"payments": [{"method": "cash", "amount": total}],
                             "safety_decisions": {str(i): "ok" for i in range(len(findings))}}).json()
        self.assertEqual(done["delivery"]["status"], "out")
        self.assertGreater(done["delivery"]["cash_due"], 0)
        return sid, done["delivery"]["cash_due"]

    def movements(self, sid):
        return [(r["shift_id"], r["amount"]) for r in
                self.db.all("SELECT shift_id, amount FROM cash_movements WHERE ref_id=? ORDER BY created_at", (sid,))]

    def expected(self, client):
        return self.request(client, "GET", "/api/cash/current").json()["expected_cash"]

    def test_a_hand_in_from_another_till_lands_on_the_shift_that_sold_the_sale(self):
        sold_in = self.open_shift(self.main, 10000)
        sid, cash_due = self.delivery_on_the_road()
        self.request(self.main, "POST", f"/api/sales/{sid}/delivery", {"status": "delivered"})   # owner 10/12
        other_till = self.open_shift(self.sub, 5000)
        self.request(self.sub, "POST", f"/api/sales/{sid}/delivery", {"status": "settled"})
        self.assertEqual(self.movements(sid), [(sold_in, cash_due)])
        self.assertEqual(self.expected(self.sub), 5000)                 # the other till received nothing
        self.assertEqual(self.expected(self.main), 10000 + cash_due)
        self.assertNotEqual(sold_in, other_till)

    def test_a_hand_in_after_its_shift_closed_stays_in_that_registers_drawer(self):
        """Owner 10/12: the close now waits for the courier's money, so the shift that sold the sale closes only
        with the owner's or the manager's approval and a written reason (the exception). The state is reachable, and
        the hand-in that comes afterwards still lands on the successor shift of the register that sold the sale."""
        sold_in = self.open_shift(self.main, 10000)
        sid, cash_due = self.delivery_on_the_road()
        manager = people.add_user(self.db, self.ctx, username="mgr-c3", full_name="مدير", password=PW,
                                  role_code="manager", pin=MANAGER_PIN)
        approved = accounts.with_approval(self.db, self.ctx, manager, MANAGER_PIN)
        self.cd.close(approved, 10000, note="المندوب لسه معه الفلوس", float_ack=True, shift_id=sold_in)
        self.request(self.main, "POST", f"/api/sales/{sid}/delivery", {"status": "delivered"})   # owner 10/12
        successor = self.open_shift(self.main, 10000)
        self.open_shift(self.sub, 5000)
        asked = self.request(self.sub, "POST", f"/api/sales/{sid}/delivery", {"status": "settled"}, 409).json()
        self.assertEqual(asked["error"]["code"], "old_delivery_confirm")   # owner 15/12: the screen asks first
        self.request(self.sub, "POST", f"/api/sales/{sid}/delivery",
                     {"status": "settled", "confirm_old": True})           # the cashier's yes, from the same till
        self.assertEqual(self.movements(sid), [(successor, cash_due)])
        self.assertEqual(self.expected(self.sub), 5000)
        self.assertEqual(self.expected(self.main), 10000 + cash_due)
        self.assertNotEqual(sold_in, successor)

    def test_a_shift_holding_the_couriers_cash_no_longer_closes(self):
        """Owner 10/12: this used to close, and the hand-in then landed on the successor shift of the same register.
        The close now waits for the courier's money, so that state is never reached: the close is refused, and
        nothing is written. The successor case is covered where the sale has no shift at all (B2 tests)."""
        sold_in = self.open_shift(self.main, 10000)
        sid, cash_due = self.delivery_on_the_road()
        refused = self.request(self.main, "POST", "/api/cash/close",
                               {"shift_id": sold_in, "counted_cash": 10000, "note": "فكة ناقصة", "float_ack": True},
                               409).json()
        self.assertEqual(refused["error"]["code"], "deliveries_unsettled")
        self.assertEqual(self.movements(sid), [])
        self.assertEqual(self.expected(self.main), 10000)

    def test_an_unbound_lan_browser_cannot_settle_a_hand_in_into_the_selling_shift(self):
        # Codex P1 on #767: the shift named by the sale was used before the device check, so a signed-in browser on
        # the LAN that is bound to no till could post the courier's cash into the selling till's open drawer.
        self.open_shift(self.main, 10000)
        sid, _ = self.delivery_on_the_road()
        fresh = TestClient(self.main.app, base_url="http://main-fixture:8765", client=("192.0.2.9", 41009))
        self.addCleanup(fresh.close)
        self.assertEqual(fresh.post("/api/auth/login", json={"username": "owner", "password": OWNER_PW},
                                    headers=H).status_code, 200)
        refused = self.request(fresh, "POST", f"/api/sales/{sid}/delivery",
                               {"status": "settled", "confirm_old": True}, 409).json()   # the flag skips no check
        self.assertEqual(refused["error"]["code"], "device_unbound")
        self.assertEqual(self.movements(sid), [])                       # nothing reached any drawer
