"""Plan item 9, Instinct's reviewers on dc36ff45 (P1): the claim's counter line can be switched from the program.
Synthetic data only.

GET /api/settings/hikma-claim/counter-line says whether the line is on and whether this person may switch it. PUT
switches it, for the owner alone and in a password session (a PIN session never holds settings.manage), and writes the
audit row. Off by default.
"""
import json

from starlette.testclient import TestClient

from app.core import people
from app.reports import hikma_claim as hk
from tests.test_api import H, APICase
from tests.test_estock_history import PW

URL = "/api/settings/hikma-claim/counter-line"


class CounterLineSwitch(APICase):
    def setUp(self):
        super().setUp()
        self.http_login()

    def call(self, method, url, expected=200, client=None, **kw):
        r = (client or self.c).request(method, url, headers=H, **kw)
        self.assertEqual(r.status_code, expected, r.text)
        return r.json()

    def test_off_by_default_and_the_owner_switches_it(self):
        self.assertEqual(self.call("GET", URL), {"counter_store_line": False, "can_switch": True})
        self.assertEqual(self.call("PUT", URL, json={"counter_store_line": True}), {"counter_store_line": True})
        self.assertEqual(self.call("GET", URL)["counter_store_line"], True)
        self.assertTrue(hk.counter_line_on(self.db, self.ctx.org_id))
        row = self.db.one("SELECT before_json, after_json FROM audit_log WHERE action='settings.hikma_claim_counter_line'"
                          " ORDER BY seq DESC LIMIT 1")
        self.assertEqual((json.loads(row["before_json"]), json.loads(row["after_json"])),
                         ({"counter_store_line": False}, {"counter_store_line": True}))
        self.call("PUT", URL, json={"counter_store_line": False})
        self.assertEqual(self.call("GET", URL)["counter_store_line"], False)

    def test_a_manager_holding_the_settings_right_is_still_refused(self):
        """Reviewer P2: the first test's manager lacked settings.manage, so the permission check refused him before
        the owner check ran. This one holds it (and the cost right, to read the claim): the owner check refuses."""
        uid = people.add_user(self.db, self.ctx, username="mgr1", full_name="مدير", password=PW, role_code="manager")
        for perm in ("settings.manage", "costs.read"):
            people.set_exception(self.db, self.ctx, uid, perm, "grant")
        c2 = TestClient(self.app)
        self.http_login("mgr1", PW, client=c2)
        self.assertEqual(self.call("GET", URL, client=c2), {"counter_store_line": False, "can_switch": False})
        r = self.call("PUT", URL, 403, client=c2, json={"counter_store_line": True})
        self.assertEqual(r["error"]["code"], "owner_only")
        self.assertFalse(hk.counter_line_on(self.db, self.ctx.org_id))

    def test_only_on_or_off(self):
        for b in ({"counter_store_line": "yes"}, {"counter_store_line": 1}, {}):
            self.call("PUT", URL, 422, json=b)
        self.assertFalse(hk.counter_line_on(self.db, self.ctx.org_id))
