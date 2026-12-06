"""Night 05/12 P1: the picked order list lives on the server (one list for both PCs) and the decision on it is
frozen with who and when (owner's spec for the purchases tool: «تتيح لي مراجعة الطلبية واعتمادها قبل تنفيذ الشراء»,
and his standing condition that a decision can always be changed). Synthetic data only; no stock or money moves."""
import unittest

from starlette.testclient import TestClient

from app.catalog import service as cat
from app.core import accounts
from tests.helpers import OWNER_PW
from tests.test_api import APICase, H


class DraftCase(APICase):
    def setUp(self):
        super().setUp()
        self.http_login()
        self.sup = self.db.one("SELECT id FROM suppliers WHERE org_id=?", (self.ctx.org_id,))["id"]

    def put(self, lines, client=None):
        return (client or self.c).put("/api/procurement/draft", json={"lines": lines}, headers=H)

    def get(self, client=None):
        return (client or self.c).get("/api/procurement/draft")

    def one(self, packs=3, supplier=None, item=None):
        return {item or self.pan: {"packs": packs, "supplier_id": supplier or self.sup, "label": "اسم قديم"}}


class TestDraftOnTheServer(DraftCase):
    def test_one_list_for_every_pc(self):
        """Saved on one PC, the same list is what the second PC opens: before this it lived in that browser only."""
        r = self.put(self.one(3))
        self.assertEqual(r.status_code, 200, r.text)
        other = TestClient(self.app)                    # the second machine, its own session
        self.http_login(client=other)
        got = self.get(other).json()
        self.assertEqual(got["lines"][self.pan]["packs"], 3)
        self.assertEqual(got["lines"][self.pan]["supplier_id"], self.sup)
        self.assertIsNone(got["approved"])

    def test_the_name_is_ours_not_the_screens(self):
        """A stale label in the browser must not overwrite the item's real name on the server."""
        self.put({self.pan: {"packs": 2, "supplier_id": self.sup, "label": "اسم غلط"}})
        self.assertNotEqual(self.get().json()["lines"][self.pan]["label"], "اسم غلط")

    def test_refuses_bad_lines(self):
        self.assertEqual(self.put({self.pan: {"packs": 0, "supplier_id": self.sup}}).status_code, 422)
        self.assertEqual(self.put({self.pan: {"packs": "2.5", "supplier_id": self.sup}}).status_code, 422)
        self.assertEqual(self.put({"nope": {"packs": 2}}).status_code, 404)
        self.assertEqual(self.put({self.pan: {"packs": 2, "supplier_id": "nope"}}).status_code, 404)
        self.assertEqual(self.c.put("/api/procurement/draft", json={"lines": []}, headers=H).status_code, 422)

    def test_another_pharmacy_item_and_supplier_are_not_found(self):
        other_org, _ = self.second_tenant()
        foreign = cat.create_item(self.db, self.ctx, {"name_en": "Foreign", "public_price": 100})
        with self.db.transaction():                    # the same row under another pharmacy
            self.db.execute("UPDATE items SET org_id=? WHERE id=?", (other_org["org_id"], foreign))
        self.assertEqual(self.put({foreign: {"packs": 1}}).status_code, 404)

    def test_saving_is_audited_and_the_quantity_total_is_the_change(self):
        self.put(self.one(3))
        self.put(self.one(5))
        rows = [dict(r) for r in self.db.all(
            "SELECT before_json, after_json FROM audit_log WHERE action='purchase_draft.save' ORDER BY seq")]
        self.assertEqual(len(rows), 2)
        self.assertIn('"packs": 3', rows[0]["after_json"])
        self.assertIn('"packs": 5', rows[1]["after_json"])
        self.assertIn('"packs": 3', rows[1]["before_json"])

    def test_login_is_required(self):
        anon = TestClient(self.app)
        self.assertEqual(anon.get("/api/procurement/draft").status_code, 401)


class TestTheDecision(DraftCase):
    def approve(self, client=None):
        return (client or self.c).post("/api/procurement/draft/approve", headers=H)

    def test_approve_freezes_who_when_and_what(self):
        self.put({**self.one(3), self.second_item(): {"packs": 1, "supplier_id": self.sup}})
        r = self.approve()
        self.assertEqual(r.status_code, 200, r.text)
        app = r.json()["approved"]
        self.assertEqual(app["by_name"], "Owner")
        self.assertTrue(app["at"])
        self.assertEqual(app["total_packs"], 4)
        self.assertEqual(len(app["lines"]), 2)
        self.assertEqual(app["suppliers"], 1)
        self.assertFalse(r.json()["changed_since_approval"])

    def test_a_later_change_shows_instead_of_silently_replacing_the_decision(self):
        self.put(self.one(3))
        self.approve()
        self.put(self.one(9))
        got = self.get().json()
        self.assertTrue(got["changed_since_approval"])
        self.assertEqual(got["approved"]["total_packs"], 3)      # the decision still says what was approved

    def test_approving_the_same_list_twice_is_one_decision(self):
        self.put(self.one(3))
        first = self.approve().json()["approved"]["id"]
        again = self.approve()
        self.assertTrue(again.json()["already_approved"])
        self.assertEqual(again.json()["approved"]["id"], first)

    def test_empty_list_is_refused(self):
        self.assertEqual(self.approve().status_code, 422)

    def test_assistant_may_pick_but_not_approve(self):
        accounts.add_user(self.db, self.ctx, username="asst", full_name="مساعد",
                          password="Assist-Pass-2026", role_code="assistant")
        asst = TestClient(self.app)
        self.http_login("asst", "Assist-Pass-2026", client=asst)
        self.assertEqual(self.put(self.one(2), client=asst).status_code, 200)
        self.assertEqual(self.approve(asst).status_code, 403)

    def second_item(self):
        return cat.create_item(self.db, self.ctx, {"name_en": "Second item", "public_price": 700})


class TestTheListCompare(unittest.TestCase):
    """The two copies of the list are compared in a fixed shape, so the same list in another key order is not a
    difference (the toast must not cry wolf) while a real change still is."""

    def js(self):
        import shutil
        from pathlib import Path
        if not shutil.which("node"):
            self.skipTest("node is not installed")
        return (Path(__file__).resolve().parents[1] / "app" / "web" / "app.js").read_text(encoding="utf-8")

    def test_the_same_list_in_another_key_order_is_not_a_difference(self):
        import json
        import subprocess
        js = self.js()
        a = js.index("const prCanon = ")
        code = js[a:js.index("\n", a)] + """
console.log(JSON.stringify([
  prCanon({a:{label:"x",packs:9,supplier_id:"s"},b:{packs:2,label:"y",supplier_id:"s"}})
    === prCanon({b:{supplier_id:"s",label:"y",packs:2},a:{supplier_id:"s",packs:9,label:"x"}}),
  prCanon({a:{packs:9}}) === prCanon({a:{packs:2}}),
  prCanon({}) === prCanon({a:{packs:1}})
]));"""
        out = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout), [True, False, False])
        self.assertIn("prCanon(local) !== prCanon(draft.lines)", js)      # and the screen compares that way


class TestTheApprovalCap(DraftCase):
    def approve(self):
        return self.c.post("/api/procurement/draft/approve", headers=H)

    def test_the_cap_is_per_branch_not_for_the_whole_pharmacy(self):
        """A busy branch must not push another branch's decision out of the record."""
        from dataclasses import replace
        from unittest import mock

        from app.db import new_id
        from app.procurement import purchase_plan as pp
        b2 = new_id()
        with self.db.transaction():
            self.db.execute("INSERT INTO branches (id, org_id, name) VALUES (?,?,?)",
                            (b2, self.ctx.org_id, "فرع 2"))
        ctx2 = replace(self.ctx, branch_id=b2)
        with mock.patch.object(pp, "MAX_APPROVALS", 2):
            for packs in (1, 2, 3):                                  # three decisions in this branch
                pp.save_draft(self.db, self.ctx, {self.pan: {"packs": packs, "supplier_id": self.sup}})
                pp.approve_draft(self.db, self.ctx)
            pp.save_draft(self.db, ctx2, {self.pan: {"packs": 7, "supplier_id": self.sup}})
            pp.approve_draft(self.db, ctx2)
        doc = pp._setting(self.db, self.ctx.org_id, pp.APPROVALS_KEY, {})
        mine = [x for x in doc["list"] if x["branch_id"] == self.ctx.branch_id]
        other = [x for x in doc["list"] if x["branch_id"] == b2]
        self.assertEqual(len(mine), 2)                               # capped
        self.assertEqual(mine[-1]["total_packs"], 3)                 # the latest of this branch
        self.assertEqual(len(other), 1)                              # the other branch kept its decision
        self.assertEqual(other[0]["total_packs"], 7)
