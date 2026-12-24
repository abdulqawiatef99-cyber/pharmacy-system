"""Two answers of release 43: the page of the cost of each box, opened by the owner's PIN; and a new line whose chosen expiry is not one.
Synthetic data only."""
from app.core import people
from tests.clockpin import pinned_day
from tests.test_approval_says_what import Box
from tests.test_api import H
from tests.test_cashier_acceptance import T

load_tests = pinned_day(T)


class TwoAnswers(Box):
    def test_the_cost_page_under_the_owners_pin_is_the_owners_page(self):
        self.http_login()
        path = "/api/reports/cost-per-lot"
        d = self.refused(self.send("GET", path), "costs.read")
        token = self.approve(d)["token"]
        his = self.send("GET", path, token=token)
        self.assertEqual(his.status_code, 200, his.text)
        owners = self.c.get(path, headers=H).json()
        self.assertEqual({**his.json(), "can_switch": True}, owners)                       # the switch stays the owner's
        self.assertEqual((his.json()["can_switch"], owners["shelf"]["value"]), (False, 15000))
        self.assertEqual(self.send("GET", path).status_code, 403)                          # one opening, not a right
        self.assertNotIn("value_cost", self.send("GET", "/api/reports/stock", token=token).text)       # and of that page alone

    def test_a_chosen_expiry_that_is_none_is_refused_and_never_the_nearest(self):
        people.set_exception(self.db, self.ctx, self.asst, "sales.pick_lot", "grant")
        sid = self.s.create(self.actx)
        for lot in (5, True, False, ["x"], {"a": 1}, 1.5, "x"):
            with self.subTest(lot):
                r = self.send("POST", f"/api/sales/{sid}/lines", {"item_id": self.cream, "units": 1, "lot": lot})
                self.assertIn(r.status_code, (409, 422), r.text)
        self.assertEqual(self.s.get(self.ctx, sid)["lines"], [])
        for plain in ({}, {"lot": None}):                                                  # nothing chosen: the nearest, as ever
            self.assertEqual(self.send("POST", f"/api/sales/{sid}/lines", {"item_id": self.cream, "units": 1, **plain}).status_code, 200)
        lot = self.db.one("SELECT id FROM batches WHERE item_id=?", (self.cream,))["id"]
        r = self.send("POST", f"/api/sales/{sid}/lines", {"item_id": self.cream, "units": 1, "lot": lot})
        self.assertEqual((r.status_code, [l["lot_key"] for l in r.json()["lines"]]), (200, [None, lot]))
