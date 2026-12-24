"""One payment to a supplier recorded twice, from the counter and then from another device, or a nought too many: nothing was said.

The same sum to the same supplier within a day is a payment again only when the person says it is another one, and why; whoever
follows the money is told. And the form says, as the sum is typed, what is owed and what it leaves. Invented suppliers and sums."""
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from app.catalog import service as cat
from app.core import notify
from app.core.errors import Conflict
from app.db import new_id
from app.finance import money
from app.procurement import suppliers as sup
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_money_wiring import WiringCase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, sid, shot] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = { asked: [] }, answers = [null, 'x', 'فاتورة تانية بنفس المبلغ'];
  p.on('pageerror', (e) => { out.error = e.message; });
  p.on('dialog', (d) => { out.asked.push(d.message()); const a = answers.shift(); return a == null ? d.dismiss() : d.accept(a); });
  await p.setViewportSize({ width: 1366, height: 768 });
  await p.goto(base + '/#/suppliers/' + sid); await p.locator('#supPay').waitFor();
  const left = () => p.locator('#supPayLeft').innerText(), pays = () => p.locator('#app section.panel', { hasText: 'بواسطة' }).last().locator('tbody tr', { hasText: 'دفعة' }).allInnerTexts();
  const type = async (v) => { await p.fill('#supPay [name="a"]', v); return left(); };
  out.said = [await left(), await type('5000'), await type('50000'), await type('70000')];
  if (shot) { await type('50000'); await p.screenshot({ path: shot + '/typed.png' }); }
  await p.selectOption('#supPay [name="dm"]', 'pct'); await p.fill('#supPay [name="d"]', '2');
  out.withDiscount = [await type('5000'), await p.locator('#supPayHint').innerText()];
  await p.selectOption('#supPay [name="dm"]', '');
  const record = async (note) => { await type('5000'); await p.fill('#supPay [name="n"]', note); await p.click('#supPay button:not([type=button])'); };
  await record(''); await p.waitForFunction(() => document.querySelector('#supPay [name="a"]').value === '');
  await record('مطالبة'); await p.locator('#toast', { hasText: 'لم تُسجّل الدفعة مرة ثانية' }).waitFor();
  out.typedStays = await p.inputValue('#supPay [name="a"]'); out.afterNo = (await pays()).length;
  await record('مطالبة'); await p.waitForFunction(() => document.querySelector('#supPay [name="a"]').value === '');
  out.after = (await pays()).map((x) => x.replace(/\s+/g, ' ').trim());
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


class Paying(WiringCase):
    def setUp(self):
        super().setUp()
        self.call("POST", "/api/money/owner", 201, json={"account": "treasury", "amount": 10_000_000, "kind": "owner_deposit"})
        self.sup = self.supplier("Synthetic supplier")

    def supplier(self, name, owed=6_000_000):
        sid = cat.create_supplier(self.db, self.ctx, name=name)
        with self.db.transaction():
            self.db.execute("INSERT INTO supplier_ledger (id, org_id, supplier_id, amount, kind) VALUES (?,?,?,?,'opening')", (f"o-{name}", self.ctx.org_id, sid, owed))
        return sid

    def pay(self, amount=500_000, expected=200, sup=None, **body):
        """a press of its own: with no key of its own, the very same request is taken as the first one sent again"""
        return self.call("POST", f"/api/suppliers/{sup or self.sup}/pay", expected, json={"source": self.t, "amount": amount, **body}, headers={"Idempotency-Key": new_id()})

    def refused(self, **body):
        e = self.pay(expected=409, **body)["error"]
        self.assertEqual(e["code"], "payment_twice", e)
        return e

    def paid(self, sid=None):
        return [r["amount"] for r in self.db.all("SELECT amount FROM supplier_ledger WHERE supplier_id=? AND kind='payment'", (sid or self.sup,))]


class TestTheSameSumWithinADay(Paying):
    def test_the_second_is_not_recorded_until_he_says_it_is_another_and_why(self):
        self.pay()
        e = self.refused(note="مطالبة")                                         # a note is not an answer: he was not asked yet
        self.assertIn("5,000.00", e["message"])
        self.assertIn("نقدًا من الخزينة الرئيسية", e["message"])
        self.assertEqual((self.paid(), self.bal(self.t)), ([-500_000], 9_500_000))
        self.refused(second_of=e["details"]["payment_id"], note="مطالبة")       # said it is another, not why
        self.refused(second_of=e["details"]["payment_id"], second_why="لا")
        self.refused(second_of="another", second_why="فاتورة تانية")
        self.refused(second_of=e["details"]["payment_id"], second_why=["فاتورة", "تانية"])
        self.assertEqual((self.paid(), self.bal(self.t)), ([-500_000], 9_500_000))
        self.pay(second_of=e["details"]["payment_id"], second_why="فاتورة تانية")
        self.assertEqual((self.paid(), self.bal(self.t)), ([-500_000] * 2, 9_000_000))
        third = self.refused(second_of=e["details"]["payment_id"], second_why="فاتورة تانية")      # a third is asked about too: the last one is newer
        self.assertNotEqual(third["details"]["payment_id"], e["details"]["payment_id"])

    def test_whoever_follows_the_money_is_told_and_the_log_keeps_which(self):
        self.pay()
        first = self.refused()["details"]["payment_id"]
        self.pay(second_of=first, second_why="فاتورة تانية", note="مطالبة")
        said = [(n["kind"], n["severity"], n["body"]) for n in notify.listing(self.db, self.ctx)["items"] if n["kind"].startswith("supplier_payment")]
        self.assertEqual(sorted(said), [("supplier_payment", "info", "نقدًا من الخزينة الرئيسية"),
                                        ("supplier_payment_twice", "warning", "نقدًا من الخزينة الرئيسية. السبب: فاتورة تانية")])
        log = [json.loads(r["after_json"]) for r in self.db.all("SELECT after_json FROM audit_log WHERE action='supplier.payment' ORDER BY rowid")]
        self.assertEqual([(x.get("second_of"), x.get("why")) for x in log], [(None, None), (first, "فاتورة تانية")])
        self.assertEqual(self.db.one("SELECT note FROM supplier_ledger ORDER BY rowid DESC LIMIT 1")["note"], "مطالبة — فاتورة تانية")

    def test_another_sum_another_supplier_and_another_day_are_not_asked_about(self):
        other = self.supplier("Synthetic other")
        for hours, sid in ((25, self.sup), (23, other)):
            at = (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
            with self.db.transaction():
                self.db.execute("INSERT INTO supplier_ledger (id, org_id, supplier_id, amount, kind, note, pay_method, created_at) VALUES (?,?,?,-500000,'payment','x','cash',?)",
                                (f"old-{hours}", self.ctx.org_id, sid, at))
        self.pay()                                                              # the day before yesterday's was his claim of last week
        self.pay(500_100)
        self.refused(sup=other)

    def test_two_cheques_with_two_numbers_are_two_payments(self):
        self.pay(method="cheque", ref="1001")
        self.pay(method="cheque", ref="1002")
        self.refused(method="cheque", ref="1002")
        self.refused()                                                          # and one with no number may be either of them

    def test_one_paid_with_its_invoice_is_not_asked_about_and_the_same_typed_after_it_is(self):
        self.pay()
        with self.db.transaction():
            sup.pay_from(self.db, self.ctx, self.sup, 500_000, self.t, ref_id="an-invoice")
        self.assertEqual(len(self.paid()), 2)
        self.refused()

    def test_two_devices_at_one_moment(self):
        def press(_):
            try:
                return sup.pay_from(self.db, self.ctx, self.sup, 500_000, self.t) and "recorded"
            except Conflict as e:
                return e.code
        with ThreadPoolExecutor(6) as ex:
            got = sorted(ex.map(press, range(6)))
        self.assertEqual(got, ["payment_twice"] * 5 + ["recorded"])
        self.assertEqual((self.paid(), self.bal(self.t)), ([-500_000], 9_500_000))

    def test_the_place_it_left_is_named(self):
        """Cash of the main treasury stood on his account as «نقدًا من خارج الخزينة», as if it had come from the owner's pocket."""
        self.call("POST", "/api/money/transfer", 201, json={"from": self.t, "to": self.wallet, "amount": 400_000})
        for amount, place in ((500_000, self.t), (400_000, self.wallet), (300_000, money.OUTSIDE), (5_000, "drawer")):
            self.pay(amount, source=place)
        notes = [r["note"] for r in self.db.all("SELECT note FROM supplier_ledger WHERE supplier_id=? AND kind='payment' ORDER BY rowid", (self.sup,))]
        self.assertEqual(notes, ["نقدًا من الخزينة الرئيسية", "إنستاباي / محفظة", "نقدًا من خارج الخزينة", "نقدًا من الخزينة"])


@needs_browser
class TestOnHisPage(Paying):
    def test_what_is_left_is_said_as_he_types_and_the_second_press_asks(self):
        out = run_node(self, SCRIPT, "owner", OWNER_PW, self.sup, "")
        self.assertNotIn("error", out)
        owed = "ج · المستحق له 60,000.00 ج ·"
        self.assertEqual(out["said"], ["", f"ستدفع الآن 5,000.00 {owed} الباقي له بعد الدفعة 55,000.00 ج", f"ستدفع الآن 50,000.00 {owed} الباقي له بعد الدفعة 10,000.00 ج",
                                       f"ستدفع الآن 70,000.00 {owed} الدفعة أكبر منه بـ 10,000.00 ج"])
        self.assertEqual(out["withDiscount"][0], f"ستدفع الآن 4,900.00 {owed} الباقي له بعد الدفعة 55,000.00 ج")          # 2% of what is cleared
        self.assertIn("4,900.00", out["withDiscount"][1])
        self.assertEqual((out["typedStays"], out["afterNo"]), ("5000", 1))                  # nothing recorded, and what he typed is there
        self.assertEqual(len(out["asked"]), 3)                                              # no; a reason of one letter; a reason
        self.assertTrue(all("سُجّلت لهذا المورد دفعة بالمبلغ نفسه (5,000.00 ج)" in x for x in out["asked"]))
        self.assertEqual(len(out["after"]), 2)
        self.assertIn("مطالبة — فاتورة تانية بنفس المبلغ", out["after"][0])
        self.assertEqual((len(self.paid()), self.bal(self.t)), (2, 9_000_000))
