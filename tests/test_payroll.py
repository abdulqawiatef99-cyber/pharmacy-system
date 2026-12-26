"""Attendance and payroll."""
import threading
import time
import uuid
from datetime import timedelta
from unittest import mock

from app.core import people
from app.core.errors import Conflict, Forbidden, ValidationFailed
from app.finance import expenses as fin, payroll as pay
from app.sales.cash import CashDrawer
from app.sales.service import local_today
from tests.test_api import APICase, H
from tests.test_cashier_acceptance import Base

PW = "Staff-Pass-2026"


class TestPayroll(Base):
    def setUp(self):
        super().setUp()
        fin.ensure_defaults(self.db)
        self.uid = people.add_user(self.db, self.ctx, username="asst", full_name="أحمد", password=PW, role_code="assistant")
        self.a = self.login("asst", PW)
        self.month = local_today().isoformat()[:7]

    def test_check_in_out(self):
        st = pay.check(self.db, self.a, "in")
        self.assertIsNotNone(st["open"])
        with self.assertRaises(Conflict):
            pay.check(self.db, self.a, "in")
        st = pay.check(self.db, self.a, "out")
        self.assertIsNone(st["open"])
        self.assertEqual(st["days_this_month"], 1)
        with self.assertRaises(Forbidden):
            pay.month_sheet(self.db, self.a, self.month)

    def test_two_check_ins_at_the_same_moment_open_one_row(self):
        """#268: the open row was read before the write, so the counter and the phone together opened two."""
        real, together, said = pay.status, threading.Barrier(2), []

        def read_slowly(db, ctx):
            out = real(db, ctx)
            time.sleep(0.1)
            return out

        def check_in(source):
            together.wait(5)
            try:
                pay.check(self.db, self.a, "in", source)
                said.append("in")
            except Conflict as e:
                said.append(e.code)
        with mock.patch.object(pay, "status", read_slowly):
            both = [threading.Thread(target=check_in, args=(s,)) for s in ("pc", "phone")]
            for x in both:
                x.start()
            for x in both:
                x.join(10)
        self.assertEqual(sorted(said), ["already_in", "in"])
        self.assertEqual(self.db.one("SELECT count(*) n FROM attendance WHERE check_out IS NULL")["n"], 1)

    def test_salary_month(self):
        pay.set_pay(self.db, self.ctx, self.uid, 520000, 26)                    # 5,200 EGP, 200/day
        for d in ("01", "02", "03"):
            pay.fix_attendance(self.db, self.ctx, self.uid, f"{self.month}-{d}", "10:00", "18:00", "تسجيل يدوي")
        with self.assertRaises(ValidationFailed):
            pay.fix_attendance(self.db, self.ctx, self.uid, f"{self.month}-04", "18:00", "10:00", "غلط")
        self.cd.open(self.ctx, 100000)
        pay.add_advance(self.db, self.ctx, self.uid, 50000, self.month, "سلفة", "drawer")
        self.assertEqual(self.cd.summary(self.ctx)["expected_cash"], 50000)
        p = next(x for x in pay.month_sheet(self.db, self.ctx, self.month)["people"] if x["id"] == self.uid)
        self.assertEqual((p["days_present"], p["hours"]), (3, 24.0))
        self.assertEqual(p["suggested"]["absence_deduction"], 460000)               # 23 missing days x 200
        sheet = pay.approve(self.db, self.ctx, self.uid, self.month, bonus=10000)
        pr = next(x for x in sheet["people"] if x["id"] == self.uid)["payroll"]
        self.assertEqual(pr["net"], 520000 - 460000 - 50000 + 10000)
        pay.pay(self.db, self.ctx, self.uid, self.month, "outside")
        with self.assertRaises(Conflict):
            pay.pay(self.db, self.ctx, self.uid, self.month, "outside")
        exp = [e for e in fin.listing(self.db, self.ctx) if e["category"].startswith("رواتب")]
        self.assertEqual(sorted(e["amount"] for e in exp), [20000, 50000])          # net + the advance


class TestPayOnce(Base):
    """Two screens paying (or re-approving) the same salary at the same moment: it is paid once, with the
    figures it was paid with. The check before the write is repeated inside it."""

    def setUp(self):
        super().setUp()
        fin.ensure_defaults(self.db)
        self.uid = people.add_user(self.db, self.ctx, username="asst", full_name="أحمد", password=PW, role_code="assistant")
        self.month = local_today().isoformat()[:7]
        pay.set_pay(self.db, self.ctx, self.uid, 520000, 26)
        pay.approve(self.db, self.ctx, self.uid, self.month, bonus=10000)          # no attendance: net = the bonus

    def meanwhile(self, action):
        """Run `action` once, right after the first read of the person's name (after the status check,
        before the write)."""
        real, fired = self.db.one, []

        def one(sql, params=()):
            out = real(sql, params)
            if not fired and sql.startswith("SELECT full_name FROM users"):
                fired.append(1)
                action()
            return out
        self.db.one = one
        return fired

    def salary_expenses(self):
        return [e for e in fin.listing(self.db, self.ctx) if e["category"].startswith("رواتب")]

    def test_two_payments_at_the_same_moment_pay_once(self):
        fired = self.meanwhile(lambda: pay.pay(self.db, self.ctx, self.uid, self.month, "outside"))
        with self.assertRaises(Conflict):
            pay.pay(self.db, self.ctx, self.uid, self.month, "outside")
        self.assertEqual(fired, [1])
        self.assertEqual(len(self.salary_expenses()), 1)
        self.assertEqual(self.db.one("SELECT count(*) n FROM audit_log WHERE action='payroll.pay'")["n"], 1)

    def test_a_reapproval_cannot_change_a_salary_paid_meanwhile(self):
        paid_net = self.db.one("SELECT net FROM payroll WHERE user_id=?", (self.uid,))["net"]
        real = pay.month_sheet

        def sheet_then_pay(db, ctx, month):
            out = real(db, ctx, month)
            pay.month_sheet = real                                            # once
            pay.pay(self.db, self.ctx, self.uid, self.month, "outside")
            return out
        pay.month_sheet = sheet_then_pay
        try:
            with self.assertRaises(Conflict):
                pay.approve(self.db, self.ctx, self.uid, self.month, bonus=99999)
        finally:
            pay.month_sheet = real
        row = self.db.one("SELECT net, bonus, status FROM payroll WHERE user_id=?", (self.uid,))
        self.assertEqual((row["net"], row["bonus"], row["status"]), (paid_net, 10000, "paid"))


class TestStaffAPI(APICase):
    def test_attendance_api(self):
        self.http_login()
        r = self.c.post("/api/attendance", json={"action": "in"}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["open"]["source"], "pc")
        month = local_today().isoformat()[:7]
        self.assertEqual(self.c.get("/api/staff", params={"month": month}).json()["people"], [])


class AbsenceRounding(__import__("unittest").TestCase):
    def test_absence_deduction_is_whole_piasters_half_up(self):
        from app.finance.payroll import compute
        # 6500.13 / 26 = 250.005 a day: half up 25001 piasters (round() of the float gave 25000, half to even)
        r = compute(650013, 26, 25, 0)
        self.assertEqual((r["absence_deduction"], r["net"]), (25001, 625012))
        self.assertEqual(compute(25, 2, 1, 0)["absence_deduction"], 13)
        self.assertEqual(compute(650013, 26, 26, 0)["absence_deduction"], 0)
        self.assertEqual(compute(650013, 26, 0, 0)["absence_deduction"], 650013)    # the whole month, never more
        self.assertEqual(compute(1000, 0, 0, 0)["absence_deduction"], 0)
        self.assertIsInstance(r["absence_deduction"], int)


class TestAdvancesBooked(Base):
    """Advances are cash already paid: when the salary is paid they are booked as salary expense of that
    month, also when they took the whole salary (nothing left to pay) or more."""

    def setUp(self):
        super().setUp()
        fin.ensure_defaults(self.db)
        self.uid = people.add_user(self.db, self.ctx, username="asst", full_name="أحمد", password=PW, role_code="assistant")
        self.month = local_today().isoformat()[:7]
        pay.set_pay(self.db, self.ctx, self.uid, 520000, 26)

    def booked(self):
        return sorted(e["amount"] for e in fin.listing(self.db, self.ctx) if e["category"].startswith("رواتب"))

    def pay_with(self, advance, bonus):
        pay.add_advance(self.db, self.ctx, self.uid, advance, self.month, "سلفة", "outside")
        pay.approve(self.db, self.ctx, self.uid, self.month, bonus=bonus)
        pay.pay(self.db, self.ctx, self.uid, self.month, "outside")

    def test_an_advance_that_took_the_whole_salary_is_still_booked(self):
        self.pay_with(advance=50000, bonus=50000)                 # no attendance: net = 0 after the advance
        self.assertEqual(self.db.one("SELECT net FROM payroll WHERE user_id=?", (self.uid,))["net"], 0)
        self.assertEqual(self.booked(), [50000])

    def test_an_advance_larger_than_what_was_left_is_booked_in_full(self):
        """He owes the difference, so the month is not closed on it (26/12/2026); with what is short on the bonus it is, and the whole
        advance is booked."""
        with self.assertRaises(Conflict) as e:
            self.pay_with(advance=50000, bonus=10000)             # net = -400.00
        self.assertEqual((e.exception.code, self.booked()), ("net_below_zero", []))
        pay.approve(self.db, self.ctx, self.uid, self.month, bonus=10000 + 40000)
        pay.pay(self.db, self.ctx, self.uid, self.month, "outside")
        self.assertEqual(self.db.one("SELECT net FROM payroll WHERE user_id=?", (self.uid,))["net"], 0)
        self.assertEqual(self.booked(), [50000])


class TestAdvanceAfterApproval(Base):
    """An advance given after the salary was approved used to be paid again in full and never booked: approve,
    advance 1,000, pay → 5,200 paid, advance lost. And an advance on a month already paid was accepted."""

    def setUp(self):
        super().setUp()
        fin.ensure_defaults(self.db)
        self.uid = people.add_user(self.db, self.ctx, username="asst", full_name="أحمد", password=PW, role_code="assistant")
        self.month = local_today().isoformat()[:7]
        pay.set_pay(self.db, self.ctx, self.uid, 520000, 26)
        pay.approve(self.db, self.ctx, self.uid, self.month, bonus=520000)       # no attendance: the bonus makes net 5,200

    def booked(self):
        return sorted(e["amount"] for e in fin.listing(self.db, self.ctx) if e["category"].startswith("رواتب"))

    def test_pay_refuses_until_approved_again(self):
        pay.add_advance(self.db, self.ctx, self.uid, 100000, self.month, "سلفة بعد الاعتماد", "outside")
        with self.assertRaises(Conflict) as e:
            pay.pay(self.db, self.ctx, self.uid, self.month, "outside")
        self.assertEqual(e.exception.code, "payroll_changed")
        self.assertEqual(self.booked(), [])                                     # nothing paid, nothing booked
        pay.approve(self.db, self.ctx, self.uid, self.month, bonus=520000)
        pay.pay(self.db, self.ctx, self.uid, self.month, "outside")
        self.assertEqual(self.db.one("SELECT net, advances FROM payroll WHERE user_id=?", (self.uid,))[:], (420000, 100000))
        self.assertEqual(self.booked(), [100000, 420000])                       # 5,200 in all: net + the advance

    def test_no_advance_on_a_paid_month(self):
        pay.pay(self.db, self.ctx, self.uid, self.month, "outside")
        self.cd.open(self.ctx, 100000)
        with self.assertRaises(Conflict) as e:
            pay.add_advance(self.db, self.ctx, self.uid, 20000, self.month, "متأخرة", "drawer")
        self.assertEqual(e.exception.code, "payroll_paid")
        self.assertEqual(self.cd.summary(self.ctx)["expected_cash"], 100000)    # no cash left the drawer
        y, m = (int(x) for x in self.month.split("-"))
        nxt = f"{y + (m == 12):04d}-{m % 12 + 1:02d}"
        pay.add_advance(self.db, self.ctx, self.uid, 20000, nxt, "على الشهر التالي", "drawer")
        self.assertEqual(self.cd.summary(self.ctx)["expected_cash"], 80000)

    def test_unknown_source_is_refused(self):
        with self.assertRaises(ValidationFailed):
            pay.add_advance(self.db, self.ctx, self.uid, 20000, self.month, "سلفة", "bank")


class TestNetBelowZero(APICase):
    """A salary of 10.00 with 100.00 of advances was approved, and marked «صُرف» at -90.00: what he still owed was written nowhere, and the
    next month opened with nothing on him (review of 26/12/2026). A day of work makes the whole salary here."""

    def setUp(self):
        super().setUp()
        fin.ensure_defaults(self.db)
        self.uid = people.add_user(self.db, self.ctx, username="asst", full_name="أحمد", password=PW, role_code="assistant")
        now = local_today()
        self.month, self.last = now.isoformat()[:7], (now.replace(day=1) - timedelta(days=1)).isoformat()[:7]
        pay.set_pay(self.db, self.ctx, self.uid, 100000, 1)                         # 1,000.00
        for m in (self.last, self.month):
            pay.fix_attendance(self.db, self.ctx, self.uid, f"{m}-01", "10:00", "18:00", "بيانات تجربة")
        CashDrawer(self.db).open(self.ctx, 500000)
        pay.add_advance(self.db, self.ctx, self.uid, 130000, self.last, "سلفة", "drawer")      # 1,300.00
        self.http_login()

    def post(self, **body):
        return self.c.post("/api/staff", headers={**H, "Idempotency-Key": uuid.uuid4().hex, **body.pop("headers", {})}, json={"user_id": self.uid, **body})

    def rows(self):
        return [tuple(r) for r in self.db.all("SELECT month, net, status FROM payroll WHERE user_id=? ORDER BY month", (self.uid,))]

    def booked(self):
        return sorted(e["amount"] for e in fin.listing(self.db, self.ctx) if e["category"].startswith("رواتب"))

    def drawer(self):
        return CashDrawer(self.db).summary(self.ctx)["expected_cash"]

    def test_the_approval_refuses_it_and_says_what_to_do(self):
        r = self.post(action="approve", month=self.last)
        self.assertEqual((r.status_code, r.json()["error"]["code"], r.json()["error"]["details"]), (409, "net_below_zero", {"net": -30000}))
        for words in ("أقل من صفر بمبلغ 300.00 ج", "أيام الحضور والخصم", "زِد «مكافأة» هذا الشهر بهذا المبلغ", "وزِد «خصم» الشهر التالي بمثله"):
            self.assertIn(words, r.json()["error"]["message"])
        r = self.post(action="approve", month=self.last, headers={"X-UI-Lang": "en"})
        self.assertRegex(r.json()["error"]["message"], r"300\.00 EGP below zero.* raise this month's bonus by this amount")
        self.assertEqual((self.rows(), self.booked(), self.drawer()), ([], [], 370000))
        self.assertEqual(self.db.one("SELECT count(*) n FROM audit_log WHERE action='payroll.approve'")["n"], 0)

    def test_a_deduction_larger_than_the_salary_is_refused_too(self):
        r = self.post(action="approve", month=self.month, deduction=100001)
        self.assertEqual(r.json()["error"]["code"], "net_below_zero")
        self.assertEqual(self.post(action="approve", month=self.month, deduction=100000).status_code, 200)     # nothing left is not less than nothing
        r = self.post(action="approve", month=self.month, deduction=100100)                                     # and an approval that stands is not touched
        self.assertEqual((r.status_code, self.rows()), (409, [(self.month, 0, "approved")]))

    def test_one_approved_so_by_an_older_version_is_not_paid(self):
        with mock.patch.object(pay, "_payable"):
            pay.approve(self.db, self.ctx, self.uid, self.last)
        self.assertEqual(self.rows(), [(self.last, -30000, "approved")])
        r = self.post(action="pay", month=self.last, paid_from="drawer", expected_net=-30000)
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (409, "net_below_zero"), r.text)
        self.assertEqual((self.rows(), self.booked(), self.drawer()), ([(self.last, -30000, "approved")], [], 370000))

    def test_the_way_the_words_say_is_right_to_the_piaster(self):
        """1,300.00 in advances on a salary of 1,000.00, then the month after it: he is given two salaries in all, and the pharmacy books
        what it gave."""
        self.assertEqual(self.post(action="approve", month=self.last, bonus=30000).status_code, 200)
        self.assertEqual(self.post(action="pay", month=self.last, paid_from="drawer").status_code, 200)
        self.assertEqual(self.post(action="approve", month=self.month, deduction=30000).status_code, 200)
        self.assertEqual(self.post(action="pay", month=self.month, paid_from="drawer").status_code, 200)
        self.assertEqual(self.rows(), [(self.last, 0, "paid"), (self.month, 70000, "paid")])
        self.assertEqual(self.booked(), [70000, 130000])                            # 2,000.00 in all: two salaries of 1,000.00
        self.assertEqual(self.drawer(), 500000 - 200000)

    def test_a_bonus_already_typed_is_raised_by_what_is_short(self):
        r = self.post(action="approve", month=self.last, bonus=5000)
        self.assertIn("أقل من صفر بمبلغ 250.00 ج", r.json()["error"]["message"])
        self.assertEqual(self.post(action="approve", month=self.last, bonus=5000 + 25000).status_code, 200)
        self.assertEqual(self.rows(), [(self.last, 0, "approved")])


class TestAdvanceTwice(APICase):
    """An advance leaves the drawer and has no way back; the same one twice within seconds was two of them."""

    def setUp(self):
        super().setUp()
        fin.ensure_defaults(self.db)
        self.uid, self.other = (people.add_user(self.db, self.ctx, username=u, full_name=u, password=PW, role_code="assistant") for u in ("asst", "asst2"))
        now = local_today()
        self.month, self.next = now.isoformat()[:7], (now.replace(day=1) + timedelta(days=32)).isoformat()[:7]
        CashDrawer(self.db).open(self.ctx, 500000)
        self.http_login()

    def advance(self, key=True, **changes):
        body = {"action": "advance", "user_id": self.uid, "amount": 20000, "month": self.month, "paid_from": "drawer", **changes}
        return self.c.post("/api/staff", headers={**H, **({"Idempotency-Key": uuid.uuid4().hex} if key else {})}, json=body)

    def state(self):
        return (self.db.one("SELECT count(*) n FROM staff_advances")["n"], CashDrawer(self.db).summary(self.ctx)["expected_cash"])

    def test_a_second_one_within_seconds_is_told_and_not_written(self):
        self.assertEqual(self.advance().status_code, 200)
        for label, again in (("another key", {}), ("no key at all", {"key": False}), ("another place", {"paid_from": "treasury"})):
            with self.subTest(label):
                r = self.advance(**again)
                self.assertEqual((r.status_code, r.json()["error"]["code"]), (409, "advance_twice"), r.text)
                self.assertIn("200.00 ج", r.json()["error"]["message"])
                self.assertEqual(self.state(), (1, 480000))

    def test_no_key_and_no_key(self):
        self.assertEqual([self.advance(key=False).status_code for _ in range(2)], [200, 409])
        self.assertEqual(self.state(), (1, 480000))

    def test_another_one_is_another_one(self):
        for changes in ({}, {"amount": 20001}, {"month": self.next}, {"user_id": self.other}):
            self.assertEqual(self.advance(**changes).status_code, 200, changes)
        self.assertEqual(self.state()[0], 4)
        with self.db.transaction():
            self.db.execute("UPDATE staff_advances SET created_at=strftime('%Y-%m-%dT%H:%M:%fZ','now','-11 seconds')")
        self.assertEqual(self.advance().status_code, 200)                           # the seconds are over: he is given another
        self.assertEqual(self.state(), (5, 500000 - 5 * 20000 - 1))

    def test_two_at_the_same_moment_write_one(self):
        together, said = threading.Barrier(2), []

        def give():
            together.wait(5)
            try:
                pay.add_advance(self.db, self.ctx, self.uid, 20000, self.month, "سلفة", "drawer")
                said.append("written")
            except Conflict as e:
                said.append(e.code)
        both = [threading.Thread(target=give) for _ in range(2)]
        for x in both:
            x.start()
        for x in both:
            x.join(10)
        self.assertEqual((sorted(said), self.state()), (["advance_twice", "written"], (1, 480000)))
