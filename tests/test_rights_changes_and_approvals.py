"""Rules of the rights and of an approval that no test held (24/12/2026). One small mistake at a time was put into the code of the people, the
roles and the approvals, and every test that runs that line was asked: these are the mistakes that nobody noticed and that matter.
Synthetic data only."""
from dataclasses import replace
from unittest import mock

from app.core import accounts, approvals, people
from app.core.errors import Forbidden
from app.core.permissions import DEFAULT_ROLES, PERMISSIONS
from app.finance import expenses
from app.inventory import hospital_store
from app.procurement import purchase_plan, supplier_lists
from app.reports import hikma_claim
from app.sales import contracts
from app.sales.cash import CashDrawer
from app.sales.service import Sales
from tests.test_api import APICase, approval_headers
from tests.test_approver_pin_limits import MANAGER_PIN, PW, BoxCase


class TestEachChangeIsWritten(APICase):
    """Who changed what a person may do, and whose it was: one line in the record for each, or nobody can tell afterwards."""

    def setUp(self):
        super().setUp()
        self.uid = people.add_user(self.db, self.ctx, username="asst", full_name="مساعد", password=PW, role_code="assistant")

    def lines(self, call) -> list[tuple]:
        mark = self.db.one("SELECT coalesce(max(rowid),0) n FROM audit_log")["n"]
        call()
        return [tuple(r) for r in self.db.all("SELECT action, entity_id, user_id FROM audit_log WHERE rowid>?", (mark,))]

    def test_a_persons_rights(self):
        for action, call in (
                ("user.permission", lambda: people.set_exception(self.db, self.ctx, self.uid, "costs.read", "grant")),
                ("user.reset_permissions", lambda: people.reset_to_role(self.db, self.ctx, self.uid)),
                ("user.discount_limit", lambda: people.set_discount(self.db, self.ctx, self.uid, 500)),
                ("user.role", lambda: people.set_role(self.db, self.ctx, self.uid, "pharmacist")),
                ("user.pin_set", lambda: people.set_pin(self.db, self.ctx, self.uid, "7391")),
                ("user.password_reset", lambda: people.reset_password(self.db, self.ctx, self.uid, "Another-Pass-2026")),
                ("user.active", lambda: people.set_active(self.db, self.ctx, self.uid, False))):
            with self.subTest(action):
                self.assertEqual(self.lines(call), [(action, self.uid, self.ctx.user_id)])

    def test_the_limit_of_a_role_and_the_switches_of_money(self):
        sales = Sales(self.db)
        customer = sales.create_customer(self.ctx, name="عميل تجربة")
        kid = contracts.save(self.db, self.ctx, {"name": "تعاقد", "discount_local_bp": 0, "discount_imported_bp": 0})[0]["id"]
        for action, entity, call in (
                ("role.discount_limit", "assistant", lambda: people.set_role_discount(self.db, self.ctx, "assistant", 1000)),
                ("customer.contract", customer, lambda: contracts.link_customer(self.db, self.ctx, customer, kid)),
                ("settings.hikma_claim", self.ctx.org_id, lambda: hikma_claim.save_settings(self.db, self.ctx, "shibin", customer)),
                ("settings.hikma_claim_counter_line", self.ctx.org_id, lambda: hikma_claim.set_counter_line(self.db, self.ctx, True)),
                ("settings.hospital_store", self.ctx.org_id, lambda: hospital_store.set_enabled(self.db, self.ctx, True)),
                ("settings.purchase_keep_box", self.ctx.org_id, lambda: purchase_plan.set_keep_box(self.db, self.ctx, enabled=True)),
                ("settings.supplier_lists", self.ctx.org_id, lambda: supplier_lists.set_enabled(self.db, self.ctx, True))):
            with self.subTest(action):
                self.assertEqual(self.lines(call), [(action, entity, self.ctx.user_id)])

    def test_a_new_release_leaves_what_the_owner_set(self):
        """The rights of the roles come with each release that changes them; a limit he gave a role and an exception he gave a person stay his."""
        people.set_role_discount(self.db, self.ctx, "assistant", 1500)
        people.set_exception(self.db, self.ctx, self.uid, "costs.read", "grant")
        people.set_exception(self.db, self.ctx, self.uid, "sales.return", "deny")
        with self.db.transaction():
            self.db.execute("UPDATE org_settings SET value='an-older-release' WHERE key='roles_version'")
            self.db.execute("UPDATE roles SET permissions='[]' WHERE code='assistant'")
        self.assertEqual(accounts.sync_system_roles(self.db), 1)
        got = accounts.effective_access(self.db, self.ctx.org_id, self.uid)
        self.assertEqual(got["permissions"], frozenset(DEFAULT_ROLES["assistant"][1]) - {"sales.return"} | {"costs.read"})
        self.assertEqual(got["max_discount_bp"], 1500)

    def test_a_right_that_does_not_exist_is_the_programs_own_mistake(self):
        """A door written with a misspelled right would be closed to everybody but nobody would know why; it stops the program's own tests."""
        with self.assertRaises(ValueError):
            self.ctx.require("sales.retrun")
        self.assertNotIn("sales.retrun", PERMISSIONS)


class TestAnApproval(BoxCase):
    def grant(self, action="POST /api/x", perm="sales.void", intent=approvals.Intent("key-1", "print-1"), session="s1"):
        challenge = approvals.challenge(self.ctx, session, action, perm, intent)
        token, ttl = approvals.issue(self.ctx, session, self.mgr, action, perm, challenge_token=challenge)
        access = {"role_code": "manager", "permissions": frozenset({perm}), "max_discount_bp": 0}
        return ttl, lambda **more: approvals.apply(self.ctx, session, token, action, lambda _: {**access, **more}, intent=intent)

    def test_a_write_is_authorized_once(self):
        """The second time the same approval comes it may only read the answer of the first; it never starts a second write."""
        _, use = self.grant()
        self.assertEqual([use()[1], use()[1], use()[1]], [False, True, True])

    def test_and_so_the_same_request_never_pays_twice(self):
        """The record of the request's key is gone (a restart, a clean-up) and the same approved request comes again: refused, not posted again."""
        CashDrawer(self.db).open(self.ctx, 100000)
        kind = expenses.categories(self.db, self.ctx)[0]["id"]
        path, body = "/api/expenses", {"amount": 5000, "category_id": kind, "paid_from": "drawer", "note": "فاتورة"}
        people.set_exception(self.db, self.ctx, self.asst_id, "expenses.record", "deny")
        head = approval_headers(self.a, self.mgr, MANAGER_PIN, "expenses.record", path, "POST", payload=body, key="paid-once")
        first = self.a.post(path, json=body, headers=head)
        self.assertLess(first.status_code, 300, first.text)
        with self.db.transaction():
            self.db.execute("DELETE FROM idempotency_keys")
        again = self.a.post(path, json=body, headers=head)
        self.assertEqual((again.status_code, again.json()["error"]["code"]), (403, "approval_used"))
        self.assertEqual(self.count("expenses"), 1)

    def test_who_is_no_manager_any_more_approves_nothing(self):
        """He typed his PIN, and before the request came the owner had moved him to another role: his approval is worth nothing, whatever rights
        he was given beside his role."""
        for role in ("assistant", "pharmacist", None):
            _, use = self.grant()
            with self.subTest(role=role), self.assertRaises(Forbidden) as e:
                use(role_code=role)
            self.assertEqual((e.exception.code, e.exception.message), ("approver_invalid", "الموافقة من المالك أو المدير فقط"))
        _, use = self.grant()
        with self.assertRaises(Forbidden) as e:                      # still a manager, and the right was taken from him
            use(permissions=frozenset())
        self.assertEqual(e.exception.code, "approver_invalid")

    def test_how_long_each_lasts(self):
        """Ninety seconds for a write. An invoice opened to take goods back stays readable ten minutes: its figures and the page after the save."""
        for action, intent, seconds in (("POST /api/x", approvals.Intent("k", "f"), 90), ("GET /api/sales/S1", None, 600), ("GET /api/sales/S1/receipt", None, 90)):
            with self.subTest(action):
                ttl, use = self.grant(action, "sales.return_others", intent)
                self.assertEqual(ttl, seconds)
                now = approvals.time.monotonic()
                with mock.patch.object(approvals.time, "monotonic", return_value=now + seconds - 5):
                    use()
                with mock.patch.object(approvals.time, "monotonic", return_value=now + seconds + 5), self.assertRaises(Forbidden) as e:
                    use()
                self.assertEqual(e.exception.code, "approval_expired")

    def test_a_grant_belongs_to_its_session(self):
        challenge = approvals.challenge(self.ctx, "s1", "POST /api/x", "sales.void", approvals.Intent("k", "f"))
        token, _ = approvals.issue(self.ctx, "s1", self.mgr, "POST /api/x", "sales.void", challenge_token=challenge)
        for ctx, session in ((self.ctx, "s2"), (replace(self.ctx, user_id="another"), "s1"), (replace(self.ctx, org_id="another"), "s1")):
            with self.assertRaises(Forbidden) as e:
                approvals.apply(ctx, session, token, "POST /api/x", lambda _: {}, intent=approvals.Intent("k", "f"))
            self.assertEqual(e.exception.code, "approval_expired")


