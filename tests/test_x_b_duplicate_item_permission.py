"""Owner request 31 (2/12): no duplicate items. A new item that looks like one already there is refused with the
existing item named; only a person with `items.add_duplicate` (owner and manager by default, per-user like every
permission) may add it anyway. Imports keep working: they are not a person typing a name. Synthetic data."""
from dataclasses import replace

from app.catalog import service as cat
from app.core import people
from app.core.errors import Conflict, Forbidden
from app.core.permissions import DEFAULT_ROLES, PERMISSIONS
from tests.helpers import DBTestCase
from tests.test_api import H, APICase

NEAR = {"name_en": "Synthomol 500 mg tab 24", "pack_size": 3}


class TestDuplicateItemPermission(DBTestCase):
    def setUp(self):
        super().setUp()
        self.first = cat.create_item(self.db, self.ctx, {"name_en": "Synthomol 500mg 24 tab", "pack_size": 2})
        self.pharmacist = replace(self.ctx, role_code="pharmacist",
                                  permissions=frozenset(DEFAULT_ROLES["pharmacist"][1]))
        self.manager = replace(self.ctx, role_code="manager", permissions=frozenset(DEFAULT_ROLES["manager"][1]))

    def count(self):
        return self.db.one("SELECT count(*) n FROM items WHERE org_id=?", (self.ctx.org_id,))["n"]

    def test_defaults_owner_and_manager_only(self):
        self.assertIn("items.add_duplicate", PERMISSIONS)
        self.assertEqual([r for r in DEFAULT_ROLES if "items.add_duplicate" in DEFAULT_ROLES[r][1]],
                         ["owner", "manager"])

    def test_warning_names_the_existing_item(self):
        with self.assertRaises(Conflict) as e:
            cat.create_item(self.db, self.pharmacist, dict(NEAR))
        self.assertEqual(e.exception.code, "possible_duplicate")
        self.assertEqual([d["item_id"] for d in e.exception.details["duplicates"]], [self.first])
        self.assertIn("SYNTHOMOL", e.exception.details["duplicates"][0]["label"].upper())

    def test_pharmacist_cannot_add_it_anyway(self):
        before = self.count()
        with self.assertRaises(Forbidden) as e:
            cat.create_item(self.db, self.pharmacist, dict(NEAR), force=True)
        self.assertEqual(e.exception.code, "approval_required")
        self.assertEqual(e.exception.details["permission"], "items.add_duplicate")
        self.assertEqual([d["item_id"] for d in e.exception.details["duplicates"]], [self.first])
        self.assertIn("SYNTHOMOL", str(e.exception).upper())                      # the message names the item
        self.assertEqual(self.count(), before)

    def test_manager_and_owner_can_add_it_anyway(self):
        a = cat.create_item(self.db, self.manager, dict(NEAR), force=True)
        b = cat.create_item(self.db, self.ctx, {**NEAR, "pack_size": 4}, force=True)
        self.assertEqual(self.count(), 3)
        self.assertNotEqual(a, b)

    def test_manager_approval_lets_the_pharmacist_add(self):
        approved = replace(self.pharmacist, approver_id=self.ctx.user_id,
                           approver_permissions=frozenset(DEFAULT_ROLES["manager"][1]))
        cat.create_item(self.db, approved, dict(NEAR), force=True)
        self.assertEqual(self.count(), 2)

    def test_force_with_no_similar_item_needs_no_extra_permission(self):
        cat.create_item(self.db, self.pharmacist, {"name_en": "Zeta Cream 15gm"}, force=True)
        self.assertEqual(self.count(), 2)

    def test_import_keeps_working_without_the_permission(self):
        importer = replace(self.pharmacist, permissions=self.pharmacist.permissions | {"items.import"})
        cat.create_item(self.db, importer, dict(NEAR), force=True, source="import")
        self.assertEqual(self.count(), 2)


class TestDuplicateItemApi(APICase):
    def test_pharmacist_is_refused_and_owner_adds(self):
        people.add_user(self.db, self.ctx, username="pharm-fixture", full_name="Pharmacist fixture",
                        password="Fixture-Pass-2026", role_code="pharmacist")
        self.http_login()
        r = self.c.post("/api/items", json={"item": {"name_en": "Synthomol 500mg 24 tab", "pack_size": 2,
                                                     "public_price": 4000}}, headers=H)
        self.assertEqual(r.status_code, 201, r.text)
        body = {"item": dict(NEAR), "force": True}
        # 0059: this test is about the duplicate right, not about the price. The owner may price, so his own save
        # carries one (an owner's item with no price is exactly what the owner asked to stop); the pharmacist's
        # attempt keeps no price, because a price is not his to give — his refusal must stay the duplicate's.
        owner_body = {"item": {**NEAR, "public_price": 4000}, "force": True}
        self.http_login("pharm-fixture", "Fixture-Pass-2026")
        r = self.c.post("/api/items", json=body, headers=H)
        self.assertEqual(r.status_code, 403, r.text)
        err = r.json()["error"]
        self.assertEqual((err["code"], err["details"]["permission"]), ("approval_required", "items.add_duplicate"))
        self.assertTrue(err["details"]["duplicates"])
        self.http_login()
        r = self.c.post("/api/items", json=owner_body, headers=H)
        self.assertEqual(r.status_code, 201, r.text)
