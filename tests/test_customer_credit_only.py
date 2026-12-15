"""A customer marked «آجل فقط» (owner 14/12/2026, app/sales/credit_only.py): who may set the mark, the refusal of
any payment that is not credit, the exception by the owner or a manager with a written reason, and credit for
that customer without the seller's own credit permission. Also: the invoices report says how an invoice was
paid and whether a delivery's cash is still with the courier. Synthetic data only."""
import json
from dataclasses import replace
from pathlib import Path

from app.core import people
from app.core.errors import Conflict, Forbidden, ValidationFailed
from app.core.permissions import DEFAULT_ROLES
from app.db import new_id
from app.inventory import service as inv
from app.reports import invoices
from app.sales import credit_only as co
from app.sales import customers as cu
from tests.helpers import today
from tests.test_api import APICase, H
from tests.test_cashier_v2 import PW, V2

WHY = "العميل دفع نقدي هذه المرة بطلب المالك"


class Case(V2):
    def setUp(self):
        super().setUp()
        self.cust = self.s.create_customer(self.ctx, name="مستشفى تجربة", credit_limit=1_000_000)
        cu.update(self.db, self.ctx, self.cust, {"credit_only": True})
        self.plain = self.s.create_customer(self.ctx, name="عميل عادي", credit_limit=1_000_000)

    def staff(self, role):
        people.add_user(self.db, self.ctx, username=role, full_name=role, password=PW, role_code=role)
        return self.login(role, PW)

    def open(self, customer, ctx=None, delivery=False):
        ctx = ctx or self.ctx
        sid = self.s.create(ctx, customer)
        d = self.s.add_line(ctx, sid, self.pan, units=2)                # 40.00
        if delivery:
            d = self.s.set_details(ctx, sid, {"kind": "delivery", "delivery": {"phone": "0100"}})
        return d

    def pay(self, d, payments, ctx=None, **kw):
        ctx = ctx or self.ctx
        f = self.s.safety_check(ctx, d["id"])
        return self.s.complete(ctx, d["id"], payments=payments, safety_decisions={i: "ok" for i in range(len(f))}, **kw)

    def refused(self, d, payments, ctx=None, **kw):
        stock = inv.stock_for_item(self.db, self.ctx, self.pan)["total_qty"]
        notes = self.db.one("SELECT count(*) n FROM notifications")["n"]
        with self.assertRaises(Conflict) as e:
            self.pay(d, payments, ctx, **kw)
        self.assertEqual(e.exception.code, "credit_only_customer")
        self.assertIn("آجل فقط", e.exception.message)
        self.assertEqual(self.s.get(self.ctx, d["id"])["status"], "draft")          # nothing was posted
        self.assertEqual(inv.stock_for_item(self.db, self.ctx, self.pan)["total_qty"], stock)
        self.assertEqual(self.db.one("SELECT count(*) n FROM notifications")["n"], notes)
        self.assertEqual(self.cd.summary(self.ctx)["expected_cash"], 10000)
        return e.exception


class TestMark(Case):
    def test_off_by_default_and_the_owners_and_managers_only(self):
        self.assertEqual(self.db.one("SELECT credit_only FROM customers WHERE id=?", (self.plain,))["credit_only"], 0)
        self.assertEqual(cu.profile(self.db, self.ctx, self.cust)["credit_only"], 1)
        for role, has in (("owner", True), ("manager", True), ("pharmacist", False), ("assistant", False)):
            self.assertEqual(co.PERMISSION in DEFAULT_ROLES[role][1], has, role)
        ph = self.staff("pharmacist")                                # may edit customers, may not set the mark
        with self.assertRaises(Forbidden) as e:
            cu.update(self.db, ph, self.plain, {"credit_only": True})
        self.assertEqual(e.exception.details["permission"], co.PERMISSION)
        with self.assertRaises(Forbidden):
            cu.update(self.db, ph, self.cust, {"credit_only": False})
        self.assertEqual([self.db.one("SELECT credit_only FROM customers WHERE id=?", (c,))["credit_only"]
                          for c in (self.plain, self.cust)], [0, 1])
        # his ordinary edit, with the mark sent back unchanged by the form, still saves
        self.assertEqual(cu.update(self.db, ph, self.cust, {"name": "مستشفى تجربة 2", "credit_only": True})["name"],
                         "مستشفى تجربة 2")
        self.assertEqual(cu.update(self.db, self.staff("manager"), self.plain, {"credit_only": True})["credit_only"], 1)
        a = self.db.one("SELECT after_json FROM audit_log WHERE action='customer.update' AND entity_id=?"
                        " ORDER BY seq DESC LIMIT 1", (self.plain,))
        self.assertEqual(json.loads(a["after_json"])["credit_only"], 1)

    def test_bad_value_refused(self):
        for bad in (1, 0, "true", None, "آجل"):
            with self.assertRaises(ValidationFailed):
                cu.update(self.db, self.ctx, self.plain, {"credit_only": bad})
        self.assertEqual(self.db.one("SELECT credit_only FROM customers WHERE id=?", (self.plain,))["credit_only"], 0)

    def test_a_credit_only_customer_needs_a_credit_limit(self):
        none = self.s.create_customer(self.ctx, name="عميل بلا حد", credit_limit=0)
        with self.assertRaises(ValidationFailed) as e:
            cu.update(self.db, self.ctx, none, {"credit_only": True})
        self.assertEqual(e.exception.code, "credit_only_needs_limit")
        with self.assertRaises(ValidationFailed) as e:              # and the limit of a marked one cannot go to zero
            cu.update(self.db, self.ctx, self.cust, {"credit_limit": 0})
        self.assertEqual(e.exception.code, "credit_only_needs_limit")
        self.assertEqual(cu.update(self.db, self.ctx, none, {"credit_only": True, "credit_limit": 5000})["credit_only"], 1)
        self.assertEqual(cu.update(self.db, self.ctx, self.cust, {"credit_only": False, "credit_limit": 0})["credit_only"], 0)

    def test_migration_gives_an_installed_pharmacys_manager_the_permission(self):
        sql = (Path(__file__).resolve().parent.parent / "app" / "migrations"
               / "0065_customer_credit_only.sql").read_text(encoding="utf-8")
        update = "UPDATE roles" + sql.split("UPDATE roles", 1)[1].rstrip().rstrip(";")
        with self.db.transaction():
            for r in self.db.all("SELECT id, permissions FROM roles"):
                self.db.execute("UPDATE roles SET permissions=? WHERE id=?",
                                (json.dumps([p for p in json.loads(r["permissions"]) if p != co.PERMISSION]), r["id"]))
            self.db.execute(update)
            self.db.execute(update)
        got = {r["code"]: json.loads(r["permissions"]).count(co.PERMISSION)
               for r in self.db.all("SELECT code, permissions FROM roles WHERE org_id=?", (self.ctx.org_id,))}
        self.assertEqual(got, {"owner": 1, "manager": 1, "pharmacist": 0, "assistant": 0})


class TestSale(Case):
    def test_cash_card_wallet_and_a_split_are_refused(self):
        d = self.open(self.cust)
        self.refused(d, [{"method": "cash", "amount": 4000}])
        self.refused(d, [{"method": "card", "amount": 4000, "channel_id": self.visa}])
        self.refused(d, [{"method": "transfer", "amount": 4000, "channel_id": self.insta}])
        self.refused(d, [{"method": "credit", "amount": 3000}, {"method": "cash", "amount": 1000}])
        self.refused(d, [{"method": "cash", "amount": 4000}], credit_only_reason="قصير")
        self.refused(d, [{"method": "cash", "amount": 4000}], credit_only_reason=12345)

    def test_the_case_itself_a_cash_delivery_is_refused(self):
        d = self.open(self.cust, delivery=True)
        self.refused(d, [{"method": "cash", "amount": 4000}])
        r = self.pay(d, [{"method": "credit", "amount": 4000}])
        self.assertEqual((r["on_credit"], r["delivery"]["cash_due"]), (4000, 0))
        self.assertEqual(self.s.balance(self.ctx, self.cust), 4000)

    def test_the_old_three_amounts_are_refused_too(self):
        d = self.open(self.cust)
        f = self.s.safety_check(self.ctx, d["id"])
        with self.assertRaises(Conflict) as e:
            self.s.complete(self.ctx, d["id"], paid_cash=4000, safety_decisions={i: "ok" for i in range(len(f))})
        self.assertEqual(e.exception.code, "credit_only_customer")

    def test_credit_needs_no_credit_permission_from_the_seller(self):
        a = self.staff("assistant")
        self.assertNotIn("sales.credit", a.permissions)
        r = self.pay(self.open(self.cust, a), [{"method": "credit", "amount": 4000}], a)
        self.assertEqual((r["status"], r["on_credit"], r["paid_cash"]), ("completed", 4000, 0))
        self.assertEqual(self.s.balance(self.ctx, self.cust), 4000)
        with self.assertRaises(Forbidden) as e:                     # an unmarked customer: the permission as before
            self.pay(self.open(self.plain, a), [{"method": "credit", "amount": 4000}], a)
        self.assertEqual(e.exception.details["permission"], "sales.credit")

    def test_the_credit_limit_still_applies(self):
        cu.update(self.db, self.ctx, self.cust, {"credit_limit": 3000})
        with self.assertRaises(Conflict) as e:
            self.pay(self.open(self.cust), [{"method": "credit", "amount": 4000}])
        self.assertEqual(e.exception.code, "credit_limit")

    def test_owner_or_manager_accepts_cash_with_a_written_reason_and_the_owner_is_told(self):
        r = self.pay(self.open(self.cust), [{"method": "cash", "amount": 4000}], credit_only_reason=WHY)
        self.assertEqual((r["status"], r["paid_cash"], r["on_credit"]), ("completed", 4000, 0))
        self.assertEqual(self.cd.summary(self.ctx)["expected_cash"], 14000)
        a = json.loads(self.db.one("SELECT after_json FROM audit_log WHERE action='sale.credit_only_override'"
                                   " AND entity_id=?", (r["id"],))["after_json"])
        self.assertEqual((a["amount"], a["reason"], a["customer_id"]), (4000, WHY, self.cust))
        n = self.db.one("SELECT title, body FROM notifications WHERE kind='credit_only_override' AND entity_id=?", (r["id"],))
        self.assertIn(str(r["sale_no"]), n["title"])
        self.assertIn(WHY, n["body"])
        m = self.staff("manager")
        r2 = self.pay(self.open(self.cust, m), [{"method": "credit", "amount": 1000}, {"method": "cash", "amount": 3000}],
                      m, credit_only_reason=WHY)
        self.assertEqual((r2["paid_cash"], r2["on_credit"]), (3000, 1000))
        a2 = json.loads(self.db.one("SELECT after_json FROM audit_log WHERE action='sale.credit_only_override'"
                                    " AND entity_id=?", (r2["id"],))["after_json"])
        self.assertEqual(a2["amount"], 3000)                        # only the part that is not credit

    def test_a_seller_needs_the_owners_or_a_managers_pin_even_with_a_reason(self):
        a = self.staff("assistant")
        d = self.open(self.cust, a)
        with self.assertRaises(Forbidden) as e:
            self.pay(d, [{"method": "cash", "amount": 4000}], a, credit_only_reason=WHY)
        self.assertEqual((e.exception.code, e.exception.details["permission"]), ("approval_required", co.PERMISSION))
        self.assertEqual(self.s.get(self.ctx, d["id"])["status"], "draft")
        approved = replace(a, approver_id=self.ctx.user_id, approver_permissions=self.ctx.permissions)
        r = self.pay(d, [{"method": "cash", "amount": 4000}], approved, credit_only_reason=WHY)
        self.assertEqual(r["paid_cash"], 4000)
        a_row = json.loads(self.db.one("SELECT after_json FROM audit_log WHERE action='sale.credit_only_override'")["after_json"])
        self.assertEqual(a_row["approved_by"], self.ctx.user_id)

    def test_an_unmarked_customer_and_no_customer_sell_as_before(self):
        r = self.pay(self.open(self.plain), [{"method": "cash", "amount": 4000}])
        self.assertEqual(r["paid_cash"], 4000)
        r = self.pay(self.open(None), [{"method": "cash", "amount": 4000}])
        self.assertEqual(r["paid_cash"], 4000)
        self.assertEqual(self.db.one("SELECT count(*) n FROM notifications WHERE kind='credit_only_override'")["n"], 0)

    def test_marked_while_the_invoice_was_open(self):
        d = self.open(self.plain)
        cu.update(self.db, self.ctx, self.plain, {"credit_only": True})
        self.refused(d, [{"method": "cash", "amount": 4000}])


class TestReviewFindings(Case):
    def test_raising_a_marked_customers_limit_is_the_owners_or_a_managers(self):
        # independent review 15/12 (P1): his credit sale skips the seller's sales.credit, so the limit is the only
        # brake; a pharmacist (customers.manage, no customers.credit_only) must not be able to raise it
        p = self.staff("pharmacist")
        with self.assertRaises(Forbidden) as e:
            cu.update(self.db, p, self.cust, {"credit_limit": 99_999_900})
        self.assertEqual(e.exception.details["permission"], co.PERMISSION)
        self.assertEqual(self.db.one("SELECT credit_limit FROM customers WHERE id=?", (self.cust,))["credit_limit"],
                         1_000_000)
        cu.update(self.db, p, self.cust, {"credit_limit": 500_000})                   # lowering it stays open
        cu.update(self.db, p, self.cust, {"credit_limit": 500_000, "name": "مستشفى تجربة 2"})  # unchanged limit
        cu.update(self.db, p, self.plain, {"credit_limit": 2_000_000})               # an unmarked customer as before
        m = self.staff("manager")
        cu.update(self.db, m, self.cust, {"credit_limit": 1_500_000})
        self.assertEqual(self.db.one("SELECT credit_limit FROM customers WHERE id=?", (self.cust,))["credit_limit"],
                         1_500_000)

    def test_marked_between_the_first_check_and_the_posting_lock(self):
        # the second check, under the posting lock, is the one that refuses
        from unittest import mock
        d = self.open(self.plain)
        real, calls = co.is_marked, []

        def later(db, org_id, customer_id):
            calls.append(customer_id)
            return len(calls) > 1 and real(db, org_id, self.cust)
        with mock.patch.object(co, "is_marked", side_effect=later):
            self.refused(d, [{"method": "cash", "amount": 4000}])
        self.assertGreaterEqual(len(calls), 2)

    def test_an_exchange_pays_its_difference_on_credit_or_with_a_reason(self):
        done = self.pay(self.open(self.cust), [{"method": "credit", "amount": 4000}])
        line = self.s.get(self.ctx, done["id"])["lines"][0]["id"]
        new = self.s.create(self.ctx, self.cust)
        self.s.add_line(self.ctx, new, self.pan, units=3)                     # 60.00 for 20.00 back: 40.00 more
        f = {i: "ok" for i in range(len(self.s.safety_check(self.ctx, new)))}
        with self.assertRaises(Conflict) as e:
            self.s.exchange(self.ctx, done["id"], {line: 1}, new, refund_method="credit", pay_method="cash",
                            reason="غيّر الصنف", safety_decisions=f)
        self.assertEqual(e.exception.code, "credit_only_customer")
        self.assertEqual(self.s.get(self.ctx, new)["status"], "draft")          # both or neither
        out = self.s.exchange(self.ctx, done["id"], {line: 1}, new, refund_method="credit", pay_method="cash",
                              reason="غيّر الصنف", safety_decisions=f, credit_only_reason=WHY)
        self.assertEqual(out["sale"]["status"], "completed")
        a = json.loads(self.db.one("SELECT after_json FROM audit_log WHERE action='sale.credit_only_override'"
                                   " AND entity_id=?", (new,))["after_json"])
        self.assertEqual((a["amount"], a["reason"]), (4000, WHY))


class TestInvoicesReportSaysHowItWasPaid(Case):
    def test_rows_carry_the_payment_and_the_delivery_state(self):
        d = self.open(self.plain, delivery=True)
        self.pay(d, [{"method": "cash", "amount": 4000}])
        store = self.pay(self.open(self.cust), [{"method": "credit", "amount": 4000}])
        rows = {r["id"]: r for r in invoices.report(self.db, self.ctx, date_from=today(), date_to=today())["rows"]}
        r = rows[d["id"]]
        self.assertEqual((r["paid_cash"], r["on_credit"], r["kind"], r["delivery_status"], r["delivery_cash_due"]),
                         (4000, 0, "delivery", "out", 4000))
        r = rows[store["id"]]
        self.assertEqual((r["paid_cash"], r["on_credit"], r["delivery_status"], r["delivery_cash_due"]),
                         (0, 4000, None, None))


class TestAPI(APICase):
    def setUp(self):
        super().setUp()
        from datetime import timedelta
        from decimal import Decimal
        from app.sales.cash import CashDrawer
        from app.sales.service import Sales, local_today
        self.sales = Sales(self.db)
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, self.pan, "B1", (local_today() + timedelta(days=400)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=self.pan, qty_delta=20, batch_id=b,
                              movement_type="purchase", unit_cost=Decimal("15"))
        CashDrawer(self.db).open(self.ctx, 10000)
        self.cust = self.sales.create_customer(self.ctx, name="مستشفى تجربة", credit_limit=1_000_000)

    def test_mark_search_and_checkout_over_http(self):
        self.http_login()
        r = self.c.patch(f"/api/customers/{self.cust}", json={"credit_only": "yes"}, headers=H)
        self.assertEqual(r.status_code, 422, r.text)
        r = self.c.patch(f"/api/customers/{self.cust}", json={"credit_only": True}, headers=H)
        self.assertEqual((r.status_code, r.json()["credit_only"]), (200, 1))
        found = self.c.get("/api/customers?q=مستشفى").json()
        self.assertEqual([c["credit_only"] for c in found], [1])
        sid = self.c.post("/api/sales", json={"customer_id": self.cust}, headers=H).json()["id"]
        d = self.c.post(f"/api/sales/{sid}/lines", json={"item_id": self.pan, "units": 2}, headers=H).json()
        self.assertEqual(d["customer"]["credit_only"], 1)                       # the sale screen reads it from here
        body = {"payments": [{"method": "cash", "amount": d["total"]}], "safety_decisions": {}, "version": d["version"]}
        r = self.c.post(f"/api/sales/{sid}/complete", json=body, headers=H)
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (409, "credit_only_customer"))
        r = self.c.post(f"/api/sales/{sid}/complete", json={**body, "credit_only_reason": WHY}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["paid_cash"], d["total"])
