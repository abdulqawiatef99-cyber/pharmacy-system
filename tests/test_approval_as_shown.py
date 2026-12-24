"""An approval is for the open invoice as its box told of it (OWASP Transaction Authorization 2.6 and 2.8). The invoice changed
between the box and the save, by this screen or another: nothing is saved, and the screen asks again with the words of now.
Synthetic data only."""
from datetime import timedelta

from app.catalog import service as cat
from app.core import people
from tests.clockpin import pinned_day
from tests.helpers import needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import H
from tests.test_approval_says_what import PW, Box
from tests.test_cashier_acceptance import T

load_tests = pinned_day(T)


class Open(Box):
    def setUp(self):
        super().setUp()
        self.strips = self.item("Shown Plain 30 tab", 9000, pack=3)

    def line(self, packs=1, customer=None):
        """An open invoice of the assistant with this many boxes: (its address, the line's)."""
        sid = self.s.create(self.actx, customer)
        l = self.s.add_line(self.actx, sid, self.strips, packs=packs)["lines"][0]["id"]
        return f"/api/sales/{sid}", f"/api/sales/{sid}/lines/{l}"

    def state(self, sale):
        s = self.s.get(self.ctx, sale.rsplit("/", 1)[1])
        return s["status"], s["total"], [(l["qty_base"], l["price_set"], l["discount_bp"]) for l in s["lines"]]


class AsShown(Open):
    def asked_then_changed(self, method, path, body, permission, change):
        """The box is asked for, the invoice changes before his PIN or right after it, and the approval is used: refused, nothing
        written; the same request again brings a new box. That one's words, and what is saved with it."""
        first = self.refused(self.send(method, path, body), permission)
        key = f"k{self.n}"
        token = self.approve(first)["token"]
        change()
        before = self.db.one("SELECT count(*) n FROM audit_log")["n"]
        r = self.send(method, path, body, key=key, token=token)
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (403, "approval_mismatch"), r.text)
        self.assertIn("تغيّرت الفاتورة", r.json()["error"]["message"])
        self.assertEqual(self.db.one("SELECT count(*) n FROM audit_log")["n"], before)
        now = self.refused(self.send(method, path, body, key=key), permission)             # as the screen does by itself
        done = self.send(method, path, body, key=key, token=self.approve(now)["token"])
        self.assertEqual(done.status_code, 200, done.text)
        return self.said(first), self.said(now), done.json()

    def test_a_price_and_a_discount_are_for_the_units_the_box_named(self):
        for body, right, saved in (({"price": 6500}, "sales.price", (30, 6500, 0)), ({"discount_bp": 1000}, "discount", (30, None, 1000))):
            with self.subTest(right):
                sale, line = self.line()
                more = lambda: self.assertEqual(self.send("PATCH", line, {"qty_base": 30}).status_code, 200)      # noqa: E731
                first, now, done = self.asked_then_changed("PATCH", line, body, right, more)
                self.assertEqual((first[0], now[0]), (("الصنف", "Shown Plain 30 tab · 1 علبة"), ("الصنف", "Shown Plain 30 tab · 10 علبة")))
                self.assertEqual(self.state(sale)[2], [saved])

    def test_changed_while_the_box_is_open(self):
        """Before the PIN is typed: the box on the screen still names one."""
        sale, line = self.line()
        d = self.refused(self.send("PATCH", line, {"discount_bp": 1000}), "discount")
        key = f"k{self.n}"
        self.assertEqual(self.send("PATCH", line, {"qty_base": 30}).status_code, 200)
        r = self.send("PATCH", line, {"discount_bp": 1000}, key=key, token=self.approve(d)["token"], lang="en")
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (403, "approval_mismatch"), r.text)
        self.assertIn("The invoice changed after the approval", r.json()["error"]["message"])
        self.assertEqual(self.state(sale), ("draft", 90000, [(30, None, 0)]))

    def test_a_discount_on_the_whole_invoice(self):
        sale, line = self.line()
        first, now, done = self.asked_then_changed("PUT", f"{sale}/invoice-discount", {"bp": 1000}, "discount", lambda: self.send("PATCH", line, {"qty_base": 30}))
        self.assertEqual((first[-1][1], now[-1][1], done["total"]), ("90.00 ج", "900.00 ج", 81000))

    def test_a_sale_on_account_whose_goods_changed(self):
        """A payment that does not say which version of the invoice it is for: the approval does."""
        c = self.s.create_customer(self.ctx, name="عميل التجربة", credit_limit=200000)
        other = self.item("Other Plain cream", 9000)
        sale, line = self.line(customer=c)

        def goods():
            self.assertEqual(self.send("DELETE", line).status_code, 200)
            self.assertEqual(self.send("POST", f"{sale}/lines", {"item_id": other, "packs": 1}).status_code, 200)
        _, _, done = self.asked_then_changed("POST", f"{sale}/complete", {"payments": [{"method": "credit", "amount": 9000}]}, "sales.credit", goods)
        self.assertEqual((done["status"], done["lines"][0]["item_id"]), ("completed", other))

    def test_a_purchase_is_approved_as_its_box_counted_it(self):
        self.http_login()
        sup = cat.create_supplier(self.db, self.ctx, name="مورد التجربة")
        path = f"/api/purchases/{self.c.post('/api/purchases', headers=H, json={'supplier_id': sup}).json()['invoice']['id']}"
        add = lambda qty: self.assertLess(self.c.post(f"{path}/lines", headers=H, json={"line": {      # noqa: E731
            "item_id": self.cream, "qty": qty, "public_price": 45000, "discount1_bp": 2000, "expiry": (T + timedelta(days=400)).isoformat()}}).status_code, 300)
        add(1)
        d = self.refused(self.send("POST", f"{path}/approve", {}), "purchases.approve")
        key, token = f"k{self.n}", self.approve(d)["token"]
        add(5)
        r = self.send("POST", f"{path}/approve", {}, key=key, token=token)
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (403, "approval_mismatch"), r.text)
        self.assertEqual(self.db.one("SELECT status FROM purchase_invoices")["status"], "draft")
        now = self.refused(self.send("POST", f"{path}/approve", {}, key=key), "purchases.approve")
        self.assertEqual([dict(self.said(x))["عدد الأصناف"] for x in (d, now)], ["1", "2"])
        # a line he adds by an approval is two steps of one save: the first of them is no change behind the box
        people.set_exception(self.db, self.ctx, self.asst, "purchases.edit", "deny")
        body = {"line": {"item_id": self.cream, "qty": 3, "public_price": 45000}}
        d = self.refused(self.send("POST", f"{path}/lines", body), "purchases.edit")
        done = self.send("POST", f"{path}/lines", body, key=f"k{self.n}", token=self.approve(d)["token"])
        self.assertLess(done.status_code, 300, done.text)

    def test_another_invoice_and_a_repeat_after_a_lost_answer_change_nothing_of_it(self):
        sale, line = self.line()
        _, other = self.line()
        d = self.refused(self.send("PATCH", line, {"price": 6500}), "sales.price")
        key, token = f"k{self.n}", self.approve(d)["token"]
        self.assertEqual(self.send("PATCH", other, {"qty_base": 6}).status_code, 200)
        done = self.send("PATCH", line, {"price": 6500}, key=key, token=token)
        self.assertEqual((done.status_code, done.json()["total"]), (200, 6500), done.text)
        again = self.send("PATCH", line, {"price": 6500}, key=key, token=token)            # the answer was lost: the same one comes back
        self.assertEqual((again.status_code, again.json()), (200, done.json()))

    def test_two_rights_of_one_request_are_still_put_together(self):
        sale, line = self.line()
        body = {"price": 6500, "discount_bp": 500}
        d = self.refused(self.send("PATCH", line, body), "sales.price")
        key, token = f"k{self.n}", self.approve(d)["token"]
        d = self.refused(self.send("PATCH", line, body, key=key, token=token), "discount")
        r = self.a.post("/api/approvals/check", headers={**H, "X-Approver": self.owner, "X-Approver-Pin": "9753"},
                        json={"permission": "discount", "method": "PATCH", "path": line, "challenge": d["challenge"], "previous": token})
        done = self.send("PATCH", line, body, key=key, token=r.json()["token"])
        self.assertEqual(done.status_code, 200, done.text)
        self.assertEqual(self.state(sale)[2], [(3, 6500, 500)])


SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, line, pin] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.goto(base + '/#/pos'); await p.waitForSelector('table.cart [data-disc]');
  await p.locator('table.cart [data-disc]').fill('10');                      // above his limit: the owner is asked
  await p.locator('table.cart [data-disc]').dispatchEvent('change');
  const boxes = [];
  for (const words of ['1 علبة', '10 علبة']) {
    await p.waitForFunction((w) => document.querySelector('#approveDlg[open]')?.innerText.includes(w), words, { timeout: 15000 });
    boxes.push(await p.locator('#approveDlg').innerText());
    if (words === '1 علبة') await p.evaluate(([path]) => fetch(path, { method: 'PATCH', headers: { 'Content-Type': 'application/json',
        'X-Requested-With': 'pharm' }, body: JSON.stringify({ qty_base: 30 }) }), [line]);          // the same invoice, open on his phone
    await p.locator('#approveDlg [name=pin]').fill(pin);
    await p.locator('#approveDlg button[value=ok]').click();
  }
  await p.waitForFunction(() => document.querySelector('table.cart [data-disc]')?.value === '10' && !document.querySelector('#approveDlg[open]'));
  console.log(JSON.stringify(boxes));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestOnTheScreen(Open):
    def test_the_box_comes_back_with_the_words_of_now(self):
        people.set_discount(self.db, self.ctx, self.asst, 500)                 # a limit of his own, so the field is there
        sale, line = self.line()
        first, second = run_node(self, SCRIPT, "asst", PW, line, "9753")
        self.assertIn("1 علبة", first)
        self.assertIn("90.00 ج", first)
        self.assertIn("10 علبة", second)
        self.assertIn("900.00 ج", second)
        self.assertEqual(self.state(sale), ("draft", 81000, [(30, None, 1000)]))
