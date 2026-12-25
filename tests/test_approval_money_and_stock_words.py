"""The approvals that move money or goods and used to say only the name of a right: the box now says what moves, how much, from where and
to where, in the server's words, and that is what is then done (OWASP Transaction Authorization 1.1). Synthetic data only."""
from datetime import timedelta

from app.catalog import service as cat
from app.core import people
from app.finance import money
from app.sales.service import expiry_words
from tests.clockpin import pinned_day
from tests.test_api import H
from tests.test_approval_says_what import Box
from tests.test_cashier_acceptance import T

load_tests = pinned_day(T)


class Moves(Box):
    def setUp(self):
        super().setUp()
        self.http_login()
        self.sup = cat.create_supplier(self.db, self.ctx, name="مورد التجربة")
        self.bank = money.ensure_account(self.db, self.ctx, kind="bank", name="بنك التجربة")

    def ask(self, method, path, body, *rights):
        """Refused for each of these rights in its turn, the owner's PIN for each: (what the last box said, the answer)."""
        r, key, token = self.send(method, path, body), None, None
        key = f"k{self.n}"
        for right in rights:
            d = self.refused(r, right)
            ok = self.a.post("/api/approvals/check", headers={**H, "X-Approver": self.owner, "X-Approver-Pin": "9753"}, json={
                "permission": right, "method": method, "path": path, "challenge": d["challenge"], **({"previous": token} if token else {})})
            token = ok.json()["token"]
            r = self.send(method, path, body, key=key, token=token)
        self.assertLess(r.status_code, 300, r.text)
        return self.said(d), r.json()

    def balance(self, account):
        return money.balance(self.db, self.ctx.org_id, account)

    def test_a_supplier_is_paid(self):
        with self.db.transaction():
            self.db.execute("INSERT INTO supplier_ledger (id, org_id, supplier_id, amount, kind) VALUES ('op', ?, ?, 100000, 'opening')", (self.ctx.org_id, self.sup))
        path = f"/api/suppliers/{self.sup}/pay"
        said, done = self.ask("POST", path, {"amount": 30000, "source": "drawer", "discount": 500, "note": "دفعة"}, "suppliers.pay")
        self.assertEqual(said, [("المورد", "مورد التجربة"), ("المبلغ", "300.00 ج"), ("خصم من المورد", "5.00 ج"), ("من", "خزينة الشيفت"), ("السبب", "دفعة")])
        self.assertEqual((done["paid"], done["discount"]), (30000, 500))
        said, done = self.ask("POST", path, {"settle": "10000", "discount_bp": 200, "source": "drawer"}, "suppliers.pay")      # 2 % of what is settled
        self.assertEqual(said[1:4], [("المبلغ", "98.00 ج"), ("خصم من المورد", "2.00 ج"), ("من", "خزينة الشيفت")])
        self.assertEqual((done["paid"], done["discount"]), (9800, 200))
        said, _ = self.ask("POST", path, {"amount": 1000, "method": "drawer"}, "suppliers.pay")                 # an older screen
        self.assertEqual(said[1:], [("المبلغ", "10.00 ج"), ("من", "خزينة الشيفت")])
        # no place said, and a discount: the payment takes it for money from outside the accounts, and so does the box
        d = self.refused(self.send("POST", path, {"amount": 1000, "method": "drawer", "discount": "0"}), "suppliers.pay")
        self.assertEqual(self.said(d)[-1], ("من", money.OUTSIDE_LABEL))
        token = self.approve(d)["token"]
        self.refused(self.send("POST", path, {"amount": 1000, "method": "drawer", "discount": "0"}, key=f"k{self.n}", token=token), "owner")

    def test_money_between_two_places_and_the_owners_own(self):
        said, _ = self.ask("POST", "/api/money/transfer", {"from": "drawer", "to": self.bank, "amount": "25000", "note": "إيداع"}, "cash.manage")
        self.assertEqual(said, [("المبلغ", "250.00 ج"), ("من", "خزينة الشيفت"), ("إلى", "بنك التجربة"), ("السبب", "إيداع")])
        self.assertEqual(self.balance(self.bank), 25000)
        d = self.refused(self.send("POST", "/api/money/owner", {"account": self.bank, "amount": 5000, "kind": "owner_withdrawal"}), "cash.manage")
        self.assertEqual((d["summary"]["title"], self.said(d)), ("مسحوبات المالك", [("المبلغ", "50.00 ج"), ("من", "بنك التجربة")]))
        d = self.refused(self.send("POST", "/api/money/owner", {"account": self.bank, "amount": 5000, "kind": "owner_deposit"}), "cash.manage")
        self.assertEqual((d["summary"]["title"], self.said(d)[1]), ("إيداع من المالك", ("إلى", "بنك التجربة")))
        said, _ = self.ask("POST", f"/api/money/accounts/{self.bank}/count", {"counted": 24000, "reason": "ناقص عشرة"}, "cash.manage", "cash.see_expected")
        self.assertEqual(said, [("الحساب", "بنك التجربة"), ("الرصيد يصبح", "240.00 ج"), ("السبب", "ناقص عشرة")])
        self.assertEqual(self.balance(self.bank), 24000)
        people.set_exception(self.db, self.ctx, self.asst, "cash.see_expected", "grant")
        said, _ = self.ask("POST", f"/api/money/accounts/{self.bank}/adjust", {"correct_balance": 100, "reason": "رقم قديم"}, "owner")
        self.assertEqual(said[:2], [("الحساب", "بنك التجربة"), ("الرصيد يصبح", "1.00 ج")])
        self.assertEqual(self.balance(self.bank), 100)
        d = self.refused(self.send("POST", "/api/money/transfer", {"amount": 100, "from": "x"}), "cash.manage")
        self.assertEqual(self.said(d)[1:], [("من", "غير مكتوب في الطلب"), ("إلى", "غير مكتوب في الطلب")])
        self.assertEqual(self.said(self.refused(self.send("POST", "/api/money/transfer", {"amount": 100, "from": ["x"], "to": {}}), "cash.manage")), self.said(d))

    def test_goods_that_leave_the_stock(self):
        strips = self.item("Moves Out 30 tab", 9000, pack=3)
        body = {"supplier_id": self.sup, "note": "تالف", "lines": [{"item_id": strips, "qty_packs": 2, "reason": "damaged", "unit_value": 100},
                                                                  {"item_id": self.cream, "qty_base": 1, "reason": "damaged", "unit_value": 100}]}
        d = self.refused(self.send("POST", "/api/supplier-returns", body), "purchases.approve")
        self.assertEqual(self.said(d), [("المورد", "مورد التجربة"), ("يخرج من المخزون", "Moves Out 30 tab · 2 علبة"),
                                        ("يخرج من المخزون", "Tenprilex 5mg cream · 1 وحدة"), ("السبب", "تالف")])
        with self.db.transaction():
            self.db.execute("UPDATE items SET hidden=1 WHERE id=?", (strips,))
        said = self.said(self.refused(self.send("POST", "/api/supplier-returns", body), "purchases.approve"))
        self.assertEqual(said[1:3], [("يخرج من المخزون", "Tenprilex 5mg cream · 1 وحدة"), ("وأصناف أخرى", "1")])      # what he may not see is not named, and is counted
        many = {**body, "lines": [{"item_id": self.item(f"Row {n} syrup", 1000), "qty_base": n + 1, "reason": "damaged"} for n in range(8)]}
        said = self.said(self.refused(self.send("POST", "/api/supplier-returns", many), "purchases.approve"))
        self.assertEqual((len(said), said[6], said[7]), (9, ("يخرج من المخزون", "Row 5 syrup · 6 وحدة"), ("وأصناف أخرى", "2")))
        for lines in (None, "x", [5, None], [{"item_id": "x", "qty_base": {}, "qty_packs": []}], [{}] * 3000):          # nothing is made up, and nothing breaks
            self.assertEqual(self.refused(self.send("POST", "/api/supplier-returns", {**body, "lines": lines}), "purchases.approve")["summary"]["facts"][0]["value"], "مورد التجربة")

    def test_goods_that_go_back_from_one_invoice(self):
        path = f"/api/purchases/{self.c.post('/api/purchases', headers=H, json={'supplier_id': self.sup}).json()['invoice']['id']}"
        self.c.post(f"{path}/lines", headers=H, json={"line": {"item_id": self.cream, "qty": 4, "bonus_qty": 1, "public_price": 45000, "discount_bp": 2000,
                                                               "expiry_date": (T + timedelta(days=400)).isoformat()}})
        pid = path.rsplit("/", 1)[1]
        with self.db.transaction():
            self.db.execute("UPDATE purchase_invoices SET invoice_no='K-77' WHERE id=?", (pid,))
        line = self.db.one("SELECT id FROM purchase_invoice_lines WHERE invoice_id=?", (pid,))["id"]
        d = self.refused(self.send("POST", "/api/supplier-returns", {"supplier_id": self.sup, "invoice_id": pid, "lines": [
            {"purchase_line_id": line, "paid_units": 4, "bonus_units": 1, "reason": "damaged"},
            {"purchase_line_id": "another", "paid_units": 0, "bonus_units": 0}]}), "purchases.approve")                     # nothing of this one goes
        self.assertEqual(self.said(d), [("المورد", "مورد التجربة"), ("يخرج من المخزون", "Tenprilex 5mg cream · 5 وحدة")])
        with self.db.transaction():
            self.db.execute("UPDATE purchase_invoices SET status='approved' WHERE id=?", (pid,))
        d = self.refused(self.send("POST", f"{path}/cancel", {"reason": "فاتورة مكررة"}), "purchases.cancel")
        self.assertEqual(self.said(d), [("المورد", "مورد التجربة"), ("رقم الفاتورة", "K-77"), ("عدد الأصناف", "1"), ("السبب", "فاتورة مكررة")])

    def test_the_expired_written_off_and_a_date_written_anew(self):
        lot = self.db.one("SELECT id, expiry_date FROM batches WHERE item_id=?", (self.cream,))
        path, new = f"/api/items/{self.cream}/batches/{lot['id']}/expiry", (T + timedelta(days=900)).isoformat()[:7]
        said, _ = self.ask("POST", path, {"expiry": f"{new[5:]}/{new[:4]}", "reason": "كتبت غلط"}, "inventory.adjust")
        self.assertEqual(said, [("الصنف", "Tenprilex 5mg cream · B1"), ("الصلاحية الآن", expiry_words(lot["expiry_date"])),
                                ("الصلاحية الجديدة", f"{new[5:]}/{new[:4]}"), ("السبب", "كتبت غلط")])
        self.assertEqual(self.db.one("SELECT expiry_date FROM batches WHERE id=?", (lot["id"],))["expiry_date"][:7], new)
        d = self.refused(self.send("POST", path, {"expiry": "13/2027", "reason": "كتبت غلط"}), "inventory.adjust")
        self.assertIn(("الصلاحية الجديدة", "غير مكتوب في الطلب"), self.said(d))
        with self.db.transaction():
            self.db.execute("UPDATE batches SET expiry_date=? WHERE id=?", ((T - timedelta(days=40)).isoformat(), lot["id"]))
        r = self.send("POST", "/api/stock/expired-bulk-zero", {"lines": [{"batch_id": lot["id"], "qty": 30}], "reason": "إعدام المنتهي"})
        self.assertEqual(self.said(self.refused(r, "inventory.expired_bulk_zero")), [("يخرج من المخزون", "Tenprilex 5mg cream · 30 وحدة"), ("السبب", "إعدام المنتهي")])

    def test_what_a_customer_may_owe(self):
        said, made = self.ask("POST", "/api/customers", {"name": "عميل جديد", "credit_limit": 50000}, "customers.manage")
        self.assertEqual(said, [("العميل", "عميل جديد"), ("حد الآجل الجديد", "500.00 ج")])
        said, _ = self.ask("PATCH", f"/api/customers/{made['id']}", {"credit_limit": "900000"}, "customers.manage")
        self.assertEqual(said, [("العميل", "عميل جديد"), ("حد الآجل", "500.00 ج"), ("حد الآجل الجديد", "9,000.00 ج")])
        self.assertEqual(self.db.one("SELECT credit_limit FROM customers WHERE id=?", (made["id"],))["credit_limit"], 900000)
        said, _ = self.ask("PATCH", f"/api/customers/{made['id']}", {"notes": "شارع التجربة"}, "customers.manage")
        self.assertEqual(said, [("العميل", "عميل جديد")])

    def test_a_delivery_paid_in_cash_goes_on_his_account(self):
        c = self.s.create_customer(self.ctx, name="عميل التوصيل", credit_limit=500000)
        mine, _ = self.sell(self.actx, customer=c)
        other, _ = self.sell(self.pctx, customer=c)
        path = "/api/sales/{}/delivery/to-credit".format
        said = self.said(self.refused(self.send("POST", path(mine), {"reason": "آجل من الأول"}), "sales.delivery_to_credit"))
        self.assertEqual(said[-3:], [("العميل", "عميل التوصيل"), ("آجل على حسابه", "450.00 ج"), ("السبب", "آجل من الأول")])
        d = self.refused(self.send("POST", path(other), {"reason": "آجل من الأول"}), "sales.delivery_to_credit")       # a colleague's: as everywhere
        self.assertNotIn("450", self.told(d))
        self.assertNotIn("عميل التوصيل", self.told(d))
        # what goes on the account is exact: the rounding of the cash is not part of it
        with self.db.transaction():
            self.db.execute("UPDATE sales SET paid_cash=paid_cash+25, total=total+25, rounding=25 WHERE id=?", (mine,))
        said = self.said(self.refused(self.send("POST", path(mine), {"reason": "آجل من الأول"}), "sales.delivery_to_credit"))
        self.assertIn(("آجل على حسابه", "450.00 ج"), said)
        # and whoever may not read the invoices reads nothing of his own here either
        people.set_exception(self.db, self.ctx, self.asst, "sales.read", "deny")
        d = self.refused(self.send("POST", path(mine), {"reason": "آجل من الأول"}), "sales.delivery_to_credit")
        self.assertNotIn("450", self.told(d))
        self.assertNotIn("عميل التوصيل", self.told(d))
        d = self.refused(self.send("POST", f"/api/sales/{mine}/void", {"reason": "إلغاء"}), "sales.void")              # nor in its twin
        self.assertNotIn("450", self.told(d))

    def test_another_pharmacys_things_are_not_named(self):
        _, octx = self.second_tenant()
        sup, acc = cat.create_supplier(self.db, octx, name="STRANGER supplier"), money.ensure_account(self.db, octx, kind="bank", name="STRANGER bank")
        item, who = cat.create_item(self.db, octx, {"name_en": "STRANGER item", "public_price": 7700}), self.s.create_customer(octx, name="STRANGER customer", credit_limit=0)
        for method, path, body in (("POST", f"/api/suppliers/{sup}/pay", {"amount": 100, "source": acc}), ("POST", "/api/money/transfer", {"from": acc, "to": acc, "amount": 100}),
                                   ("POST", f"/api/money/accounts/{acc}/count", {"counted": 1}), ("PATCH", f"/api/customers/{who}", {"credit_limit": 1}),
                                   ("POST", "/api/supplier-returns", {"supplier_id": sup, "lines": [{"item_id": item, "qty_base": 1}]}),
                                   ("POST", f"/api/items/{item}/batches/x/expiry", {"expiry": "05/2030", "reason": "كتبت غلط"}), ("POST", "/api/purchases/x/cancel", {"reason": "مكررة"})):
            r = self.send(method, path, body)
            self.assertIn(r.status_code, (403, 404), (path, r.text))
            self.assertNotIn("STRANGER", r.text)
        people.set_exception(self.db, self.ctx, self.asst, "purchases.read", "deny")                 # and his own pharmacy's supplier, when he may not read purchases
        self.assertNotIn("مورد التجربة", self.send("POST", f"/api/suppliers/{self.sup}/pay", {"amount": 100}).text)
