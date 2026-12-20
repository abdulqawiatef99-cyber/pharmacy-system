"""Full review 15/12, P1-1: the shift-close «float preview» refuses a count above the drawer ceiling, as the close
does, before any note search; and its note search runs off the server loop, so one preview never holds the other
tills. Synthetic data only."""
import threading
import time
from unittest import mock

from app.core.messages import msg
from app.sales import shift_tools
from app.sales.cash import DRAWER_MAX, CashDrawer
from tests.test_owner_plan_priority_1_2 import H, PlanCase

URL = "/api/cash/float-preview"


class FloatPreviewCeiling(PlanCase):
    def setUp(self):
        super().setUp()
        CashDrawer(self.db).open(self.ctx, 30000)

    def preview_while_another_request(self, body):
        """POST the preview and, half a second later on the same server loop, an unrelated GET."""
        other = {}

        def ping():
            time.sleep(0.5)
            t = time.time()
            self.call("GET", "/api/cash/float-target")
            other["wait"] = time.time() - t
        self.c.__enter__()               # one server loop for both requests, as on the pharmacy PC
        self.addCleanup(self.c.__exit__, None, None, None)
        th = threading.Thread(target=ping)
        th.start()
        t = time.time()
        r = self.c.post(URL, json=body, headers=H)
        took = time.time() - t
        th.join()
        return r, took, other["wait"]

    def test_count_above_the_ceiling_is_refused_at_once_with_the_close_message(self):
        m = 10000                        # 10,000 notes of 200 and of 100 = 3,000,000 EGP, three times the ceiling
        self.assertGreater(30000 * m, DRAWER_MAX)
        body = {"denominations": {"20000": m, "10000": m, "5000": 1, "2000": 3}, "float_left": 16000 + 20000 * (m // 2)}
        t = time.time()
        r = self.c.post(URL, json=body, headers=H)
        took = time.time() - t
        self.assertEqual(r.status_code, 422, r.text)
        self.assertLess(took, 1)
        close = self.c.post("/api/cash/close", json={"shift_id": self.open_shift_id(), "float_ack": True,
                                                     "denominations": body["denominations"], "float_left": 0,
                                                     "handover": False, "note": "فرق تجربة"}, headers=H)
        self.assertEqual(close.status_code, 422, close.text)
        self.assertEqual(r.json()["error"]["message"], close.json()["error"]["message"])
        self.assertEqual(r.json()["error"]["message"],
                         msg("cash.amount_too_large").format(limit=f"{DRAWER_MAX // 100:,}"))
        self.assertEqual(r.json()["error"]["code"], "amount_too_large")

    def test_a_slow_preview_does_not_hold_another_request(self):
        real = shift_tools.split_for

        def slow(*a, **kw):             # stands in for a long note search on a legal count
            time.sleep(3)
            return real(*a, **kw)
        with mock.patch.object(shift_tools, "split_for", slow):
            r, took, wait = self.preview_while_another_request({"denominations": {"5000": 2, "2000": 3},
                                                                 "float_left": 16000})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertGreaterEqual(took, 3)
        self.assertLess(wait, 2, "another request on the same server had to wait for the preview")

    def test_a_normal_count_still_previews(self):
        sp = self.call("POST", URL, json={"denominations": {"5000": 2, "2000": 3}, "float_left": 16000})
        self.assertEqual((sp["float_left"], sp["to_treasury"]), (16000, 0))
        self.assertTrue(sp.get("exact", True))
        sp = self.call("POST", URL, json={"denominations": {"5000": 2}, "empty_float": True})
        self.assertEqual((sp["float_left"], sp["to_treasury"], sp["wanted"]), (10000, 0, 10000))
        at_ceiling = {"20000": DRAWER_MAX // 20000}                 # the ceiling itself is still a count
        sp = self.call("POST", URL, json={"denominations": at_ceiling})
        self.assertEqual(sp["float_left"] + sp["to_treasury"], DRAWER_MAX)
