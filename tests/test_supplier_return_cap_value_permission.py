"""Codex P2 on #675: GET /api/supplier-returns/cap answered the box's purchase value to whoever held
purchases.return_by_box, even a person who may not see costs. The screen hid the figure with `money_`, the route
sent it anyway, while suggest_value(), from_invoice() and get() all keep values from that person. The value is now
left out of the cap answer unless the caller has costs.read or suppliers.pay; the quantity cap stays theirs, and
the return itself still records and credits the same piasters. Synthetic data only."""
import re
from starlette.testclient import TestClient

from app.core import people
from tests.test_api import H
from tests.test_supplier_return_box import Base

PW = "Staff-Pass-2026"


class CapValue(Base):
    def setUp(self):
        super().setUp()
        # a pharmacist: may record a return and approve purchases, has no costs.read and no suppliers.pay
        self.staff = people.add_user(self.db, self.ctx, username="pharm1", full_name="Pharmacist",
                                     password=PW, role_code="pharmacist")
        people.set_exception(self.db, self.ctx, self.staff, "purchases.return_by_box", "grant")
        people.add_user(self.db, self.ctx, username="mgr1", full_name="Manager", password=PW, role_code="manager")
        mgr = self.db.one("SELECT id FROM users WHERE username='mgr1'")["id"]
        people.set_exception(self.db, self.ctx, mgr, "purchases.return_by_box", "grant")
        self.url = f"/api/supplier-returns/cap?supplier={self.sup}&item={self.item}&batch={self.batch()}"

    def as_user(self, name):
        c = TestClient(self.app)
        self.http_login(name, PW, client=c)
        return c

    def test_the_owner_and_a_value_seeing_manager_still_get_the_box_value(self):
        # the answer of whoever may see values keeps its shape: the same 32.00 a box as before the fix
        self.http_login()
        owner = self.c.get(self.url, headers=H)
        self.assertEqual(owner.status_code, 200, owner.text)
        self.assertEqual((owner.json()["left_boxes"], owner.json()["box_value"]), (10, 3200))
        # the manager was granted the box return and holds suppliers.pay, the other right get() reads values
        # with, without costs.read: the figure is still his
        mgr = self.as_user("mgr1").get(self.url, headers=H)
        self.assertEqual(mgr.status_code, 200, mgr.text)
        self.assertEqual(mgr.json()["box_value"], 3200)

    def test_the_cap_route_sends_no_box_value_to_a_person_who_may_not_see_costs(self):
        r = self.as_user("pharm1").get(self.url, headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertNotIn("box_value", body)
        self.assertNotIn("3200", re.sub(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", "", r.text))      # the price is in no other field (an id may hold those four digits by chance)
        # what the screen asks this route for, the quantity cap, is still theirs
        self.assertEqual((body["pack_size"], body["bought_boxes"], body["left_boxes"], body["left_units"]),
                         (20, 10, 10, 200))
        self.assertEqual((body["returned_units"], body["left_extra_units"], body["on_hand"]), (0, 0, 200))

    def test_the_same_person_still_returns_a_box_and_the_credit_is_the_same(self):
        # hiding the figure must not close the return: the server prices it and the numbers do not move
        c = self.as_user("pharm1")
        r = c.post("/api/supplier-returns", headers=H,
                   json={"supplier_id": self.sup, "note": "علبة",
                         "lines": [{"item_id": self.item, "batch_id": self.batch(), "qty_packs": 1,
                                    "reason": "expired"}]})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertNotIn("total", r.json())          # saved, and answered without the value
        self.assertEqual(self.on_hand(), 180)
        self.assertEqual(self.balance(), 32000 - 3200)
