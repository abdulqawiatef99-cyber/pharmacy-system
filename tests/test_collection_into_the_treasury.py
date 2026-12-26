"""A customer pays his account in cash, and the cash goes straight into the main treasury (owner's request, 25/12/2026).

Before: cash always went through the open drawer. A sum that never was in the drawer needed an open shift, stood in that shift's
count, and had to be moved to the treasury at its close. Now whoever keeps the treasury's money says where it is: one row on the
customer's account and one in the treasury, no shift asked for and no drawer moved, and every report counts it once.
Synthetic data only."""
import json
import threading
import uuid
from dataclasses import replace
from unittest import mock

from starlette.testclient import TestClient

from app.core import approvals, audit, people
from app.core.errors import Forbidden, NotFound, ValidationFailed
from app.core.messages import msg
from app.core.permissions import PERMISSIONS
from app.db import Database
from app.finance import money
from app.reports import first_screen
from app.reports.day_review import day_review
from app.sales.cash import CashDrawer
from app.sales.service import Sales, local_today
from tests.r3_debt import owe
from tests.refusals import Refusals
from tests.test_api import APICase, H

PW = "Staff-Pass-2026"
PAYER = "شركة تجربة للتوريدات"
IN_IT = "نقدًا في الخزينة الرئيسية"


class Collection(Refusals, APICase):
    def setUp(self):
        super().setUp()
        self.s = Sales(self.db)
        self.cid = self.s.create_customer(self.ctx, name=PAYER, credit_limit=5_000_000)
        owe(self.db, self.ctx, self.cid, 2_000_050)

    def collect(self, amount, ctx=None, note=None, **more):
        return self.s.customer_payment(ctx or self.ctx, self.cid, amount, note, **{"place": "treasury", **more})

    def rows(self, sql, *args):
        return [tuple(r) for r in self.db.all(sql, args)]

    def treasury(self):
        t = money.find_treasury(self.db, self.ctx.org_id)
        return money.balance(self.db, self.ctx.org_id, t) if t else None

    def payments(self):
        return self.rows("SELECT amount, note FROM customer_ledger WHERE customer_id=? AND kind='payment' ORDER BY rowid", self.cid)


class TestTheMoney(Collection):
    def test_no_shift_is_open_and_none_is_asked_for(self):
        self.assertEqual(self.collect(1_971_423, note=" شهر 11 "), 28_627)
        self.assertEqual(self.payments(), [(-1_971_423, f"{IN_IT} — شهر 11")])
        self.assertEqual(self.rows("SELECT a.kind, m.amount, m.kind, m.ref_type, m.ref_id, m.note, m.created_by FROM money_movements m"
                                   " JOIN money_accounts a ON a.id=m.account_id"),
                         [("treasury", 1_971_423, "customer_payment", "customer_ledger",
                           self.rows("SELECT id FROM customer_ledger WHERE kind='payment'")[0][0], f"{PAYER} — شهر 11", self.ctx.user_id)])
        self.assertEqual((self.rows("SELECT * FROM cash_movements"), self.rows("SELECT * FROM cash_shifts")), ([], []))
        said = self.rows("SELECT entity_id, after_json FROM audit_log WHERE action='customer.payment'")
        self.assertEqual([(who, json.loads(what)) for who, what in said],
                         [(self.cid, {"amount": 1_971_423, "method": "cash", "place": "treasury"})])
        self.assertEqual(audit.verify_chain(self.db), [])

    def test_the_open_drawer_does_not_move_and_every_report_counts_it_once(self):
        drawer = CashDrawer(self.db)
        shift = drawer.open(self.ctx, 10_000)
        self.collect(500_000)
        self.s.customer_payment(self.ctx, self.cid, 3_000)                              # and one into the drawer, as before
        self.assertEqual(self.payments(), [(-500_000, IN_IT), (-3_000, "نقدًا")])
        now = drawer.summary(self.ctx)
        self.assertEqual((now["expected_cash"], now["cash_by_kind"]), (13_000, {"customer_payment": 3_000}))
        self.assertEqual([d["cash"] for d in first_screen.board(self.db, self.ctx, local_today())["drawers"]], [13_000])
        self.assertEqual({a["kind"]: a["balance"] for a in money.accounts(self.db, self.ctx)}, {"drawer": 13_000, "treasury": 500_000})
        self.assertEqual(day_review(self.db, self.ctx)["credit_collected"], 503_000)
        went = money.summary(self.db, self.ctx)
        self.assertEqual((went["total_in"], went["total_out"]), (503_000, 0))
        [day] = went["periods"]
        self.assertEqual([(k["kind"], k["in"], k["flow"]) for k in day["by_kind"]], [("customer_payment", 503_000, True)])
        self.assertEqual({p["place"]: p["in"] for p in day["by_place"]}, {"خزينة الشيفت": 3_000, "الخزينة الرئيسية": 500_000})
        paper = money.statement(self.db, self.ctx, "treasury")
        self.assertEqual([(x["kind_label"], x["note"], x["amount"], x["balance"]) for x in paper["lines"]],
                         [("تحصيل من عميل", PAYER, 500_000, 500_000)])
        closed = drawer.close(self.ctx, 13_000, "الفكة كما هي", shift_id=shift, float_ack=True)
        self.assertEqual((closed["expected_cash"], closed["difference"]), (13_000, 0))
        self.assertEqual(self.treasury(), 503_000)                                      # what the drawer had comes at its close, once
        went = money.summary(self.db, self.ctx)
        self.assertEqual((went["total_in"], went["total_out"]), (503_000, 0))           # and that is a move, not one more collection

    def test_the_drawer_is_still_the_drawer(self):
        for place in (None, "", "drawer"):
            with self.subTest(place=place):
                self.refused(Exception, msg("cash.no_open_shift"), lambda: self.collect(100, place=place), code="no_open_shift")
        CashDrawer(self.db).open(self.ctx, 0)
        self.collect(100, place="drawer")
        self.assertEqual((CashDrawer(self.db).summary(self.ctx)["expected_cash"], self.treasury()), (100, None))
        self.assertEqual(json.loads(self.rows("SELECT after_json FROM audit_log WHERE action='customer.payment'")[0][0]), {"amount": 100, "method": "cash"})


class TestWhatIsRefused(Collection):
    def test_more_than_he_owes(self):
        self.refused(ValidationFailed, msg("sale.collect_over_due").format(due="20,000.50"), lambda: self.collect(2_000_051), code="over_collection")
        self.collect(2_000_050)
        self.refused(ValidationFailed, msg("sale.collect_nothing_due"), lambda: self.collect(1), code="over_collection")

    def test_no_place_and_no_customer_of_its_own(self):
        for wrong in ({"place": "bank"}, {"place": "TREASURY"}, {"place": True}, {"place": ["treasury"]}, {"place": money.treasury_id(self.db, self.ctx)},
                      {"method": "card"}, {"method": "transfer"}):
            with self.subTest(**wrong):
                self.refused(ValidationFailed, msg("sale.payment_method"), lambda: self.collect(100, **wrong))
        for amount in (0, -100, True, 10.0, "100"):
            with self.subTest(amount=amount):
                self.refused(ValidationFailed, msg("sale.amount_positive"), lambda: self.collect(amount))
        self.refused(NotFound, msg("sale.customer_not_found"), lambda: self.s.customer_payment(self.ctx, "nobody", 100, place="treasury"))
        _, stranger = self.second_tenant()
        self.refused(NotFound, msg("sale.customer_not_found"), lambda: self.collect(100, stranger))

    def test_only_who_keeps_the_treasury_and_sees_it(self):
        for right in ("customers.manage", "cash.manage", "cash.see_expected"):
            with self.subTest(right):
                ctx = replace(self.ctx, role_code="manager", permissions=frozenset(PERMISSIONS) - {right})
                e = self.refused(Forbidden, f"ليس لديك صلاحية: {PERMISSIONS[right]}", lambda: self.collect(100, ctx), code="approval_required")
                self.assertEqual(e.details["permission"], right)
        CashDrawer(self.db).open(self.ctx, 0)
        for role, may in (("manager", True), ("pharmacist", False)):                    # by the rights every pharmacy starts with
            with self.subTest(role):
                people.add_user(self.db, self.ctx, username=role, full_name=role, password=PW, role_code=role)
                ctx = self.login(role, PW)
                if may:
                    self.collect(100, ctx)
                else:
                    self.refused(Forbidden, f"ليس لديك صلاحية: {PERMISSIONS['cash.manage']}", lambda: self.collect(100, ctx))
                    self.collect(100, ctx, place=None)                                  # the drawer is his as it was

    def test_both_rows_or_none(self):
        def breaks(what):
            real = getattr(*what)
            return mock.patch.object(*what, side_effect=lambda *a, **k: (real(*a, **k), 1 / 0))
        for what in ((money, "_post"), (audit, "record")):                              # each has written, and then all of it is lost
            with self.subTest(what[1]):
                before = self.everything()
                with breaks(what), self.assertRaises(ZeroDivisionError):
                    self.collect(100)
                self.assertEqual(self.everything(), before)
        self.assertIsNone(self.treasury())                                              # not even the treasury's own first row is left behind


class TestThroughTheAddress(Collection):
    def setUp(self):
        super().setUp()
        approvals.clear()
        self.http_login()

    def post(self, body, key=None, client=None, token=None):
        return (client or self.c).post(f"/api/customers/{self.cid}/payments", json=body,
                                       headers={**H, "Idempotency-Key": key or uuid.uuid4().hex, **({"X-Approval": token} if token else {})})

    def test_sent_twice_it_is_written_once(self):
        body = {"amount": 100_000, "method": "cash", "place": "treasury"}
        first, again = self.post(body, "once"), self.post(body, "once")
        self.assertEqual((first.status_code, first.json(), again.json()), (200, {"balance": 1_900_050}, {"balance": 1_900_050}), first.text)
        self.assertEqual(again.headers.get("Idempotent-Replay"), "true")
        self.assertEqual(self.post({"amount": 100_000, "method": "cash"}, "once").json()["error"]["code"], "idempotency_mismatch")
        self.assertEqual((self.treasury(), len(self.payments())), (100_000, 1))

    def test_the_customers_page_says_the_place_and_not_the_name_of_the_owners_account(self):
        money.update_account(self.db, self.ctx, money.treasury_id(self.db, self.ctx), {"name": "SECRET place"})
        self.assertEqual(self.post({"amount": 100_000, "method": "cash", "place": "treasury"}).status_code, 200)
        people.add_user(self.db, self.ctx, username="hany", full_name="هاني", password=PW, role_code="pharmacist")
        hany = TestClient(self.app)
        self.addCleanup(hany.close)
        self.http_login("hany", PW, client=hany)
        page = hany.get(f"/api/customers/{self.cid}")
        self.assertEqual([(x["amount"], x["note"]) for x in page.json()["ledger"] if x["kind"] == "payment"], [(-100_000, IN_IT)])
        box = self.post({"amount": 100, "method": "cash", "place": "treasury"}, client=hany)
        self.assertEqual((box.status_code, box.json()["error"]["details"]["summary"]["facts"][-1]), (403, {"label": "إلى", "value": "الخزينة الرئيسية"}))
        self.assertNotIn("SECRET", page.text + box.text)
        self.assertEqual(self.c.get("/api/money/accounts/treasury/statement").json()["account"]["name"], "SECRET place")     # his own screens keep it

    def test_two_screens_together_take_no_more_than_he_owes(self):
        other = Database(self.db.path)
        self.addCleanup(other.close)
        start, answers = threading.Barrier(2), []

        def press(db):
            start.wait()
            try:
                answers.append(Sales(db).customer_payment(self.ctx, self.cid, 1_500_000, place="treasury"))
            except ValidationFailed as e:
                answers.append(e.code)
        both = [threading.Thread(target=press, args=(db,)) for db in (self.db, other)]
        for t in both:
            t.start()
        for t in both:
            t.join()
        self.assertEqual(sorted(map(str, answers)), ["500050", "over_collection"])
        self.assertEqual((self.treasury(), len(self.payments())), (1_500_000, 1))

    def test_an_approval_says_that_it_goes_into_the_treasury(self):
        people.set_pin(self.db, self.ctx, self.ctx.user_id, "9753")
        uid = people.add_user(self.db, self.ctx, username="mona", full_name="منى", password=PW, role_code="manager")
        people.set_exception(self.db, self.ctx, uid, "cash.manage", "deny")
        mona = TestClient(self.app)
        self.addCleanup(mona.close)
        self.http_login("mona", PW, client=mona)
        body = {"amount": 100_000, "method": "cash", "place": "treasury"}
        d = self.post(body, "hers", mona).json()["error"]["details"]
        self.assertEqual((d["permission"], [(f["label"], f["value"]) for f in d["summary"]["facts"]]),
                         ("cash.manage", [("العميل", PAYER), ("المبلغ", "1,000.00 ج"), ("إلى", "الخزينة الرئيسية")]))
        self.assertEqual((self.treasury(), self.payments()), (None, []))
        ok = mona.post("/api/approvals/check", headers={**H, "X-Approver": self.ctx.user_id, "X-Approver-Pin": "9753"},
                       json={"permission": d["permission"], "method": "POST", "path": f"/api/customers/{self.cid}/payments", "challenge": d["challenge"]})
        done = self.post(body, "hers", mona, ok.json()["token"])
        self.assertEqual((done.status_code, self.treasury()), (200, 100_000), done.text)
        self.assertEqual(self.rows("SELECT created_by FROM money_movements"), [(uid,)])  # in the name of who took it
        said = self.post({"amount": 100, "method": "cash"}, client=self.without_customers())
        self.assertEqual([f["label"] for f in said.json()["error"]["details"]["summary"]["facts"]], ["العميل", "المبلغ"])

    def without_customers(self):
        """An assistant: the drawer's collection is told as it was, with no place."""
        people.add_user(self.db, self.ctx, username="samy", full_name="سامي", password=PW, role_code="assistant")
        c = TestClient(self.app)
        self.addCleanup(c.close)
        self.http_login("samy", PW, client=c)
        return c
