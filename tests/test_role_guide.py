"""Idea 132 (owner 2/12): a written job description per role with its default permissions, in the docs and
on the users screen, from one source. No default permission changes."""
import json
import re
import unittest
from pathlib import Path

from app.core import people
from app.core.permissions import DEFAULT_ROLES, GROUPS, PERMISSIONS, ROLE_ORDER

from tests.helpers import DBTestCase

ROOT = Path(__file__).resolve().parents[1]

# the defaults on develop before this change (b944f14): permission -> the roles that start with it
BEFORE = {
    "items.read": ["owner", "manager", "pharmacist", "assistant"],
    "items.write": ["owner", "manager", "pharmacist"],
    "items.price": ["owner", "manager"],
    "items.import": ["owner"],
    "items.no_return": ["owner"],
    "items.hidden": ["owner", "manager"],
    "items.groups": ["owner"],
    "suppliers.read": ["owner", "manager", "pharmacist", "assistant"],
    "suppliers.write": ["owner", "manager"],
    "suppliers.pay": ["owner", "manager"],
    "suppliers.pay_advance": ["owner", "manager"],
    "purchases.read": ["owner", "manager", "pharmacist", "assistant"],
    "purchases.create": ["owner", "manager", "pharmacist", "assistant"],
    "purchases.edit": ["owner", "manager", "pharmacist", "assistant"],
    "purchases.approve": ["owner", "manager", "pharmacist"],
    "purchases.cancel": ["owner"],
    "purchases.return_bonus_part": ["owner"],
    "purchases.short_expiry": ["owner", "manager"],
    "inventory.read": ["owner", "manager", "pharmacist", "assistant"],
    "inventory.adjust": ["owner", "manager"],
    "inventory.count": ["owner", "manager", "pharmacist", "assistant"],
    "costs.read": ["owner"],
    "users.manage": ["owner"],
    "users.permissions": ["owner", "manager"],
    "settings.manage": ["owner"],
    "payroll.manage": ["owner"],
    "audit.read": ["owner", "manager"],
    "sales.read": ["owner", "manager", "pharmacist", "assistant"],
    "sales.create": ["owner", "manager", "pharmacist", "assistant"],
    "sales.totals": ["owner", "manager"],
    "sales.below_cost": ["owner", "manager"],
    "sales.void": ["owner"],
    "sales.return": ["owner", "manager", "pharmacist", "assistant"],
    "sales.return_others": ["owner"],
    "sales.return_late": ["owner"],
    "sales.return_restricted": ["owner"],
    "sales.refund_other_method": ["owner", "manager"],
    "customers.manage": ["owner", "manager", "pharmacist"],
    "contracts.manage": ["owner"],
    "cash.close": ["owner", "manager", "pharmacist", "assistant"],
    "cash.see_expected": ["owner", "manager"],
    "balances.correct": ["owner", "manager"],
    "cash.manage": ["owner", "manager"],
    "expenses.record": ["owner", "manager", "pharmacist", "assistant"],
    "expenses.approve": ["owner", "manager"],
    "notifications.read": ["owner", "manager"],
    "safety.read": ["owner", "manager", "pharmacist", "assistant"],
    "safety.manage": ["owner"],
    "safety.approve": ["owner"],
    "safety.override": ["owner", "manager", "pharmacist"],
    "safety.override_critical": ["owner"],
}
REJECTED = ("يوديك", "حاجة", "زرار", "بالظبط", "دوس", "المحل", "ساشيه")


class TestDefaultsDidNotChange(unittest.TestCase):
    def test_same_defaults_as_before(self):
        self.assertEqual(len(BEFORE), 51)
        for code, roles in BEFORE.items():
            self.assertIn(code, PERMISSIONS)
            self.assertEqual([r for r in ROLE_ORDER if code in DEFAULT_ROLES[r][1]], roles, code)
        self.assertEqual([DEFAULT_ROLES[r][0] for r in ROLE_ORDER], ["المالك", "مدير", "صيدلي", "مساعد"])
        self.assertEqual([DEFAULT_ROLES[r][2] for r in ROLE_ORDER], [10000, 0, 0, 0])


class TestRoleGuide(unittest.TestCase):
    def setUp(self):
        from app.core import role_guide
        self.rg = role_guide
        self.guide = role_guide.guide()

    def test_four_roles_each_with_a_description(self):
        self.assertEqual([r["code"] for r in self.guide["roles"]], ROLE_ORDER)
        titles = [r["title"] for r in self.guide["roles"]]
        self.assertEqual(titles, ["صاحب الصيدلية", "مدير الصيدلية", "صيدلي الشيفت (مدير الشيفت)", "مساعد صيدلي"])
        for r in self.guide["roles"]:
            self.assertGreater(len(r["description"]), 40, r["code"])
            self.assertEqual(r["name"], DEFAULT_ROLES[r["code"]][0])       # the name on screen is not renamed
            for w in REJECTED:
                self.assertNotIn(w, r["description"] + self.guide["note"], w)

    def test_permissions_shown_are_the_real_defaults(self):
        for r in self.guide["roles"]:
            shown = [p["code"] for g in r["groups"] for p in g["permissions"]]
            self.assertEqual(sorted(shown), sorted(DEFAULT_ROLES[r["code"]][1]), r["code"])
            self.assertEqual(r["count"], len(shown))
            for g in r["groups"]:
                self.assertTrue(g["permissions"], "no empty group")
                for p in g["permissions"]:
                    self.assertEqual(p["label"], PERMISSIONS[p["code"]])
        self.assertEqual([g["title"] for g in self.guide["roles"][0]["groups"]], [g for g, _ in GROUPS])

    def test_a_description_never_promises_what_the_role_lacks(self):
        self.assertEqual(sorted(self.rg.CLAIMS), sorted(ROLE_ORDER))
        for role, claims in self.rg.CLAIMS.items():
            self.assertTrue(claims, role)
            for code in claims:
                self.assertIn(code, DEFAULT_ROLES[role][1], f"{role} description mentions {code}")
        for code in self.rg.ASSISTANT_NOT:
            self.assertNotIn(code, DEFAULT_ROLES["assistant"][1])

    def test_doc_matches_the_code(self):
        doc = (ROOT / "docs" / "ROLES.md").read_text(encoding="utf-8")
        self.assertEqual(doc, self.rg.markdown(), "run: python -m app.core.role_guide > docs/ROLES.md")
        for r in self.guide["roles"]:
            self.assertIn(r["description"], doc)

    def test_doc_differs_when_a_default_changes(self):
        from unittest import mock
        doc = (ROOT / "docs" / "ROLES.md").read_text(encoding="utf-8")
        changed = dict(DEFAULT_ROLES)
        changed["assistant"] = ("مساعد", DEFAULT_ROLES["assistant"][1] + ["sales.void"], 0)
        with mock.patch.object(self.rg, "DEFAULT_ROLES", changed):
            self.assertNotEqual(doc, self.rg.markdown())


class TestUsersScreen(DBTestCase):
    def test_users_api_carries_the_guide(self):
        from dataclasses import replace
        from app.core import role_guide
        from app.core.errors import Forbidden
        got = people.role_guide(self.db, self.ctx)
        self.assertEqual(got, role_guide.guide())
        json.dumps(got)
        cashier = replace(self.ctx, role_code="assistant", permissions=frozenset(DEFAULT_ROLES["assistant"][1]))
        with self.assertRaises(Forbidden):
            people.role_guide(self.db, cashier)

    def test_screen_shows_description_and_defaults(self):
        js = (ROOT / "app" / "web" / "app.js").read_text(encoding="utf-8")
        api = (ROOT / "app" / "api" / "app.py").read_text(encoding="utf-8")
        self.assertIn('"guide": people.role_guide(db, ctx)', api)
        body = js[js.index("async function viewUsers()"):js.index("async function viewUser(")]
        self.assertIn("roleGuidePanel(guide)", body)
        fn = js[js.index("function roleGuidePanel("):]
        fn = fn[:fn.index("\n}\n") + 3]
        for piece in ("r.description", "r.title", "g.permissions", "guide.note", "p.label"):
            self.assertIn(piece, fn, piece)

    def test_every_new_text_has_english(self):
        from app.core import role_guide
        en = (ROOT / "app" / "web" / "i18n-en.js").read_text(encoding="utf-8")
        g = role_guide.guide()
        texts = [g["note"], "شغل كل نوع وصلاحياته الافتراضية"]
        for r in g["roles"]:
            texts += [r["title"], r["description"]]
        for t in texts:
            self.assertIn(json.dumps(re.sub(r"\s+", " ", t).strip(), ensure_ascii=False) + ": ", en, t)


if __name__ == "__main__":
    unittest.main()
