"""An approval says what it opens, and one return of a colleague's invoice asks for the PIN twice and not four times
(the testers' day at the counter, 23/12/2026).

Before: the box showed the address of the request (`/api/sales/<id>/complete`) where the customer, the goods and the
money should stand; and the owner typed his PIN to open the invoice, again for the figures of the return, again to save
it, and once more after it was saved. Now the server writes what the refused request would do, in the words of the
screen that sent it. The figures of a return write nothing, so they are read under the approval that opened its
invoice, and so is the page drawn again after it; the money still moves only on a PIN of its own, with everything the
return does in front of whoever types it. Synthetic data only."""
import json
import re
from datetime import timedelta
from decimal import Decimal

from starlette.testclient import TestClient

from app.catalog import service as cat
from app.core import accounts, approvals, people
from app.inventory import service as inv
from app.purchasing.service import Purchasing
from app.sales import channels
from app.sales.cash import CashDrawer
from app.sales.service import Sales
from tests.clockpin import pinned_day
from tests.helpers import needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase, H
from tests.test_cashier_acceptance import T
from tests.r3_debt import owe

load_tests = pinned_day(T)

PW = "Staff-Pass-2026"


class Box(APICase):
    def setUp(self):
        super().setUp()
        approvals.clear()
        self.s0, self.s = self.s, Sales(self.db)           # the program's settings, and the sales
        self.owner = self.ctx.user_id
        people.set_pin(self.db, self.ctx, self.owner, "9753")
        self.asst = people.add_user(self.db, self.ctx, username="asst", full_name="كريم", password=PW, role_code="assistant")
        self.seller = people.add_user(self.db, self.ctx, username="hany", full_name="هاني", password=PW, role_code="pharmacist")
        self.a = TestClient(self.app)
        self.http_login("asst", PW, client=self.a)
        self.actx, self.pctx = self.login("asst", PW), self.login("hany", PW)
        self.cream = self.item("Tenprilex 5mg cream", 45000)
        CashDrawer(self.db).open(self.ctx, 100000)
        self.n = 0

    def item(self, name, price, pack=1, **more):
        i = cat.create_item(self.db, self.ctx, {"name_en": name, "public_price": price, "pack_size": pack, **more})
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, i, "B1", (T + timedelta(days=500)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=i, qty_delta=30 * pack, batch_id=b, movement_type="purchase",
                              unit_cost=Decimal("5"))
        return i

    def sell(self, ctx, item=None, units=1, customer=None, credit=False, days_ago=0):
        sid = self.s.create(ctx, customer)
        d = self.s.add_line(ctx, sid, item or self.cream, units=units)
        done = self.s.complete(ctx, sid, paid_cash=0 if credit else d["total"], on_credit=d["total"] if credit else 0,
                               safety_decisions={i: "ok" for i in range(len(self.s.safety_check(ctx, sid)))})
        if days_ago:
            when = accounts.iso(accounts.parse_iso(done["completed_at"]) - timedelta(days=days_ago))
            with self.db.transaction():
                self.db.execute("UPDATE sales SET completed_at=? WHERE id=?", (when, sid))
        return sid, d["lines"][0]["id"]

    def send(self, method, path, body=None, *, token=None, client=None, key=None, lang=None):
        self.n += 1
        headers = {**H, "Idempotency-Key": key or f"k{self.n}", **({"X-Approval": token} if token else {}),
                   **({"X-UI-Lang": lang} if lang else {})}
        return (client or self.a).request(method, path, headers=headers, **({} if body is None else {"json": body}))

    def refused(self, r, permission):
        self.assertEqual(r.status_code, 403, r.text)
        d = r.json()["error"]["details"]
        self.assertEqual(d["permission"], permission)
        self.assertTrue(d["challenge"])
        return d

    @staticmethod
    def told(d):
        """All that a refusal says, without its ids, its ticket and its moments: three digits stand in one of them by chance now
        and then, and the suite was red for it twice in a night (24/12/2026)."""
        return re.sub(r'"challenge": "[^"]*"|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}|\d{4}-\d\d-\d\dT[\d:.]+Z?', "", json.dumps(d, ensure_ascii=False))

    def approve(self, d):
        """The owner types his PIN for exactly what the server says is asked."""
        r = self.a.post("/api/approvals/check", headers={**H, "X-Approver": self.owner, "X-Approver-Pin": "9753"},
                        json={"permission": d["permission"], "method": d["summary"]["method"], "path": d["summary"]["target"],
                              "challenge": d["challenge"]})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("token", r.json(), r.text)
        return r.json()

    def said(self, d):
        self.assertNotIn("/api/", json.dumps([d["summary"].get("facts"), d["summary"].get("title")]))
        return [(f["label"], " · ".join(f[k] for k in ("item", "at", "value") if k in f)) for f in d["summary"].get("facts") or []]

    def count(self, table):
        return self.db.one(f"SELECT count(*) n FROM {table}")["n"]


class TestWhatIsApproved(Box):
    def test_a_sale_on_account_names_the_customer_and_what_he_will_owe(self):
        c = self.s.create_customer(self.ctx, name="إبراهيم السيد", credit_limit=200000)
        owe(self.db, self.ctx, c, 6000)
        sid = self.s.create(self.actx, c)
        d = self.s.add_line(self.actx, sid, self.item("Bisoprolol 5mg", 6400), units=1)
        body = {"payments": [{"method": "credit", "amount": 6400}], "version": d["version"], "request_id": "r1"}
        asked = self.refused(self.send("POST", f"/api/sales/{sid}/complete", body), "sales.credit")
        self.assertEqual(self.said(asked), [
            ("العميل", "إبراهيم السيد"), ("إجمالي الفاتورة", "64.00 ج"), ("آجل على حسابه", "64.00 ج"),
            ("عليه الآن", "60.00 ج"), ("عليه بعدها", "124.00 ج"), ("حد الآجل", "2,000.00 ج")])
        done = self.send("POST", f"/api/sales/{sid}/complete", body, key=f"k{self.n}", token=self.approve(asked)["token"])
        self.assertEqual(done.status_code, 200, done.text)
        self.assertEqual(self.s.balance(self.ctx, c), 12400)              # what the box had said

    def test_the_english_screen_is_told_in_english(self):
        sid, _ = self.sell(self.pctx)
        d = self.refused(self.send("GET", f"/api/sales/{sid}", lang="en"), "sales.return_others")
        self.assertEqual(d["summary"]["title"], "Open an invoice someone else sold")
        self.assertEqual([f["label"] for f in d["summary"]["facts"]], ["Invoice", "Sold by", "Sold at"])

    def test_a_colleagues_invoice_is_its_number_seller_and_time_until_it_is_opened(self):
        c = self.s.create_customer(self.ctx, name="عميل زميله", credit_limit=0)
        sid, _ = self.sell(self.pctx, customer=c)
        s = self.s.get(self.ctx, sid)
        d = self.refused(self.send("GET", f"/api/sales/{sid}"), "sales.return_others")
        self.assertEqual(d["summary"]["title"], "فتح فاتورة باعها شخص آخر")
        self.assertEqual(self.said(d), [("رقم الفاتورة", str(s["sale_no"])), ("البائع", "هاني"), ("وقت البيع", s["completed_at"])])
        for hidden in ("450", "Tenprilex", "عميل زميله"):
            self.assertNotIn(hidden, self.told(d))

    def test_the_drawer_handed_over_says_how_much_and_from_whom(self):
        body = {"counted_cash": 100000, "float_left": 40000, "handover": True, "shift_id": self.open_shift_id(),
                "note": "تسليم", "float_ack": True}
        d = self.refused(self.send("POST", "/api/cash/close", body), "cash.manage")
        self.assertEqual(self.said(d), [("المبلغ", "600.00 ج"), ("يسلّمه", "كريم")])

    def test_a_discount_names_the_item_and_its_value(self):
        sid = self.s.create(self.actx)
        line = self.s.add_line(self.actx, sid, self.cream, units=2)["lines"][0]["id"]
        d = self.refused(self.send("PATCH", f"/api/sales/{sid}/lines/{line}", {"discount_bp": 1000}), "discount")
        self.assertEqual(self.said(d), [("الصنف", "Tenprilex 5mg cream · 2 وحدة"), ("القيمة قبل الخصم", "900.00 ج")])
        d = self.refused(self.send("PUT", f"/api/sales/{sid}/invoice-discount", {"amount": 5000}), "discount")
        self.assertEqual(self.said(d), [("القيمة قبل الخصم", "900.00 ج")])
        self.s.update_line(self.ctx, sid, line, discount_bp=1000)                        # given by the owner, for two
        d = self.refused(self.send("PATCH", f"/api/sales/{sid}/lines/{line}", {"qty_base": 5}), "discount")
        self.assertEqual(self.said(d), [("الصنف", "Tenprilex 5mg cream · 5 وحدة")])     # what is asked, not the value of the two

    def two_lots(self):
        """A box of three strips: one lot at 90.00 that ends first, one at 100.00 that ends after it. An open invoice of the
        assistant with one box: (the later lot, the invoice, its line, the words of both dates)."""
        item, lots = cat.create_item(self.db, self.ctx, {"name_en": "Two Lots 30 tab", "public_price": 9000, "pack_size": 3}), []
        with self.db.transaction():
            for no, days, price in (("A", 200, 9000), ("B", 400, 10000)):
                day = (T + timedelta(days=days)).isoformat()
                b = inv.get_or_create_batch(self.db, self.ctx, item, no, day)
                self.db.execute("UPDATE batches SET public_price=? WHERE id=?", (price, b))
                inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=30, batch_id=b, movement_type="purchase", unit_cost=Decimal("5"))
                lots.append((b, f"{day[5:7]}/{day[:4]}"))
        sid = self.s.create(self.actx)
        return lots[1][0], sid, self.s.add_line(self.actx, sid, item, packs=1)["lines"][0]["id"], (lots[0][1], lots[1][1])

    def test_a_price_inside_the_invoice_is_said_beside_the_registered_one(self):
        _, sid, line = self.two_lots()[:3]
        path, name = f"/api/sales/{sid}/lines/{line}", "Two Lots 30 tab"
        d = self.refused(self.send("PATCH", path, {"price": 6500}), "sales.price")
        self.assertEqual(self.said(d), [("الصنف", f"{name} · 1 علبة"), ("السعر المسجل", "90.00 ج"), ("السعر في هذه الفاتورة", "65.00 ج")])
        done = self.send("PATCH", path, {"price": 6500}, key=f"k{self.n}", token=self.approve(d)["token"])
        self.assertEqual((done.status_code, done.json()["total"]), (200, 6500), done.text)
        # more boxes of it go at the same price: the box says both, not only how many
        d = self.refused(self.send("PATCH", path, {"qty_base": 6}), "sales.price")
        self.assertEqual(self.said(d), [("الصنف", f"{name} · 2 علبة"), ("السعر المسجل", "90.00 ج"), ("السعر في هذه الفاتورة", "65.00 ج")])
        d = self.refused(self.send("PATCH", path, {"price": 9900, "price_note": "سعر جديد"}), "sales.price")
        self.assertEqual(self.said(d)[1:], [("السعر المسجل", "90.00 ج"), ("السعر في هذه الفاتورة", "99.00 ج"), ("السبب", "سعر جديد")])
        d = self.refused(self.send("PATCH", path, {"price": None}, lang="en"), "sales.price")                # the registered one again
        self.assertEqual(self.said(d)[1:], [("Registered price", "90.00 ج"), ("Price in this invoice", "90.00 ج")])
        d = self.refused(self.send("PATCH", path, {"discount_bp": 500}), "discount")                          # a discount is told as before
        self.assertEqual(self.said(d)[1:], [("القيمة قبل الخصم", "65.00 ج")])

    def test_a_chosen_expiry_is_said_beside_the_nearest(self):
        later, sid, line, (near, far) = self.two_lots()
        d = self.refused(self.send("PATCH", f"/api/sales/{sid}/lines/{line}", {"lot": later}), "sales.pick_lot")
        self.assertEqual(self.said(d), [("الصنف", "Two Lots 30 tab · 1 علبة"), ("الصلاحية المختارة", far), ("الأقرب صلاحية", near)])
        for lot in ("x", ["x"], 5):                              # no lot of this item: nothing is made up for it
            r = self.send("PATCH", f"/api/sales/{sid}/lines/{line}", {"lot": lot})
            self.assertNotIn("الصلاحية المختارة", [label for label, _ in self.said(self.refused(r, "sales.pick_lot"))])
        item = self.s.get(self.ctx, sid)["lines"][0]["item_id"]                  # a new line sold from the expiry he chose
        d = self.refused(self.send("POST", f"/api/sales/{sid}/lines", {"item_id": item, "packs": 2, "units": 1, "lot": later}), "sales.pick_lot")
        self.assertEqual(self.said(d), [("الصنف", "Two Lots 30 tab · 2 علبة + 1 وحدة"), ("الصلاحية المختارة", far), ("الأقرب صلاحية", near)])

    def test_what_he_chose_before_his_right_was_closed_is_said_at_the_payment(self):
        later, sid, line, (near, far) = self.two_lots()
        for right, change, told in (("sales.price", {"price": 6500}, [("السعر المسجل", "Two Lots 30 tab · 90.00 ج"), ("السعر في هذه الفاتورة", "65.00 ج")]),
                                    ("sales.pick_lot", {"price": None, "lot": later}, [("الصلاحية المختارة", f"Two Lots 30 tab · {far}"), ("الأقرب صلاحية", near)])):
            for r in ("sales.price", "sales.pick_lot"):
                people.set_exception(self.db, self.ctx, self.asst, r, "grant")
            draft = self.send("PATCH", f"/api/sales/{sid}/lines/{line}", change).json()
            people.set_exception(self.db, self.ctx, self.asst, right, "deny")
            d = self.refused(self.send("POST", f"/api/sales/{sid}/complete", {"payments": [{"method": "cash", "amount": draft["cash_total"]}],
                                                                              "version": draft["version"], "request_id": right}), right)
            self.assertEqual(self.said(d), [("إجمالي الفاتورة", f"{draft['total'] // 100}.00 ج"), *told])

    def test_the_prices_are_those_of_the_units_he_asks_for_and_not_of_the_ones_on_the_line_now(self):
        """Codex on 989: more units reach the next lot, at another price; the box says what will be sold, and that is what is sold."""
        later, sid, line, _ = self.two_lots()                    # ten boxes at 90.00, then ten at 100.00
        path, both = f"/api/sales/{sid}/lines/{line}", "90.00 ج / 100.00 ج"
        prices = lambda d: dict(self.said(d)[1:])
        self.s.update_line(self.ctx, sid, line, price=6500)
        for body, listed, here in (({"qty_base": 33}, both, "65.00 ج"),
                                   ({"qty_base": 33, "price": None}, both, both),
                                   ({"qty_base": 30, "price": None}, "90.00 ج", "90.00 ج"),
                                   ({"qty_base": 99}, "90.00 ج", "65.00 ج")):      # more than there is: refused later, the lots of now
            with self.subTest(body):
                self.assertEqual(prices(self.refused(self.send("PATCH", path, body), "sales.price")),
                                 {"السعر المسجل": listed, "السعر في هذه الفاتورة": here})
        people.set_exception(self.db, self.ctx, self.asst, "sales.pick_lot", "grant")
        self.assertEqual(prices(self.refused(self.send("PATCH", path, {"lot": later, "price": 9000}), "sales.price")),
                         {"السعر المسجل": "100.00 ج", "السعر في هذه الفاتورة": "90.00 ج"})
        # the eleventh box is not in the lot he chose: it stays at the price the line has already, and the box says that one too
        body = {"qty_base": 33, "lot": later, "rest": True, "price": 9000}
        d = self.refused(self.send("PATCH", path, body), "sales.price")
        self.assertEqual(prices(d), {"السعر المسجل": both, "السعر في هذه الفاتورة": "65.00 ج / 90.00 ج"})
        done = self.send("PATCH", path, body, key=f"k{self.n}", token=self.approve(d)["token"])
        self.assertEqual(done.status_code, 200, done.text)
        self.assertEqual(sorted((l["qty_base"], l["price_set"]) for l in done.json()["lines"]), [(3, 6500), (30, 9000)])

    def test_the_other_lines_of_the_item_take_their_units_first(self):
        later, sid, line, (near, far) = self.two_lots()
        item = self.s.get(self.ctx, sid)["lines"][0]["item_id"]
        nearest = self.s.lots(self.ctx, sid, line)["lots"][0]["key"]
        second = self.s.add_line(self.ctx, sid, item, packs=10, lot=nearest)      # all ten of the nearest are tied to another line
        self.assertEqual(len(second["lines"]), 2)
        d = self.refused(self.send("PATCH", f"/api/sales/{sid}/lines/{line}", {"price": 6500}), "sales.price")
        self.assertEqual(self.said(d)[1:], [("السعر المسجل", "100.00 ج"), ("السعر في هذه الفاتورة", "65.00 ج")])
        d = self.refused(self.send("PATCH", f"/api/sales/{sid}/lines/{line}", {"lot": later}), "sales.pick_lot")
        self.assertEqual(self.said(d)[1:], [("الصلاحية المختارة", far), ("الأقرب صلاحية", far)])

    def test_what_is_written_in_the_payment_does_not_change_what_the_box_says(self):
        later, sid, line, (near, far) = self.two_lots()
        nearest = self.s.lots(self.ctx, sid, line)["lots"][0]["key"]
        for right in ("sales.price", "sales.pick_lot"):
            people.set_exception(self.db, self.ctx, self.asst, right, "grant")
        draft = self.send("PATCH", f"/api/sales/{sid}/lines/{line}", {"price": 6500, "lot": later}).json()
        pay = {"payments": [{"method": "cash", "amount": draft["cash_total"]}], "version": draft["version"], "price": 10000, "lot": nearest, "qty_base": 1}
        for right, told in (("sales.price", [("السعر المسجل", "Two Lots 30 tab · 100.00 ج"), ("السعر في هذه الفاتورة", "65.00 ج")]),
                            ("sales.pick_lot", [("الصلاحية المختارة", f"Two Lots 30 tab · {far}"), ("الأقرب صلاحية", near)])):
            people.set_exception(self.db, self.ctx, self.asst, right, "deny")
            d = self.refused(self.send("POST", f"/api/sales/{sid}/complete", {**pay, "request_id": right}), right)
            self.assertEqual(self.said(d)[1:], told)
            people.set_exception(self.db, self.ctx, self.asst, right, "grant")

    def test_at_the_payment_only_what_he_chose_himself_is_told(self):
        """Codex on 989: the owner's own six stood first and filled the box; the one that asks for the approval was not in it."""
        sid = self.s.create(self.actx)
        lines = [self.s.add_line(self.actx, sid, self.item(f"Row {n} syrup", 10000), units=1)["lines"] for n in range(9)][-1]
        plain, *owners = sorted(lines, key=lambda l: l["line_no"])[:7]                      # the first is sold at its own price
        for l in owners:
            lot = self.s.lots(self.ctx, sid, l["id"])["lots"][0]["key"]
            self.s.update_line(self.ctx, sid, l["id"], price=9500, lot=lot)

        def box(right, mine, change):
            people.set_exception(self.db, self.ctx, self.asst, right, "grant")
            for l in mine:
                draft = self.send("PATCH", f"/api/sales/{sid}/lines/{l['id']}", change(l)).json()
            people.set_exception(self.db, self.ctx, self.asst, right, "deny")
            return self.said(self.refused(self.send("POST", f"/api/sales/{sid}/complete", {
                "payments": [{"method": "cash", "amount": draft["cash_total"]}], "version": draft["version"], "request_id": f"{right}{len(mine)}"}), right))[1:]
        last = max(lines, key=lambda l: l["line_no"])
        self.assertEqual(box("sales.price", [last], lambda l: {"price": 6500}), [("السعر المسجل", "Row 8 syrup · 100.00 ج"), ("السعر في هذه الفاتورة", "65.00 ج")])
        told = box("sales.price", [last, *owners, plain][:7], lambda l: {"price": 6600})     # now seven are his: six by name, and one more
        self.assertEqual((len(told), told[-1]), (13, ("وأصناف أخرى", "1")))
        self.send("PATCH", f"/api/sales/{sid}/lines/{last['id']}", {"price": None})
        with self.db.transaction():
            self.db.execute("UPDATE sale_lines SET price_by=? WHERE sale_id=?", (self.owner, sid))
        told = box("sales.pick_lot", [last], lambda l: {"lot": self.s.lots(self.ctx, sid, l["id"])["lots"][0]["key"]})
        self.assertEqual([label for label, _ in told], ["الصلاحية المختارة", "الأقرب صلاحية"])
        self.assertIn("Row 8 syrup", told[0][1])

    def test_a_new_line_names_no_item_that_is_not_his_to_see(self):
        """Another pharmacy's item, or a hidden one: the sale refuses it, and the words name nothing by themselves either."""
        from app.core import approval_words
        _, octx = self.second_tenant()
        strange, hidden = cat.create_item(self.db, octx, {"name_en": "STRANGER item", "public_price": 7700}), self.item("Hidden Thing", 5000)
        with self.db.transaction():
            self.db.execute("UPDATE items SET hidden=1 WHERE id=?", (hidden,))
        sid = self.s.create(self.actx)
        for item in (strange, hidden, None, 5):
            self.assertEqual(approval_words.describe(self.db, self.actx, "POST", f"/api/sales/{sid}/lines", {"item_id": item, "packs": 1, "lot": "x"},
                                                     {"permission": "sales.pick_lot"}), {}, item)

    def test_a_purchase_a_price_and_a_payment(self):
        self.http_login()
        sup = cat.create_supplier(self.db, self.ctx, name="مورد التجربة")
        p = self.c.post("/api/purchases", headers=H, json={"supplier_id": sup}).json()["invoice"]
        with self.db.transaction():
            self.db.execute("UPDATE purchase_invoices SET invoice_no='K-40', declared_total=123450 WHERE id=?", (p["id"],))
        r = self.send("POST", f"/api/purchases/{p['id']}/approve", {"version": p["version"]})
        self.assertEqual(self.said(self.refused(r, "purchases.approve")), [
            ("المورد", "مورد التجربة"), ("رقم الفاتورة", "K-40"), ("عدد الأصناف", "0"), ("إجمالي الفاتورة", "1,234.50 ج")])
        people.set_exception(self.db, self.ctx, self.asst, "items.write", "grant")
        r = self.send("PATCH", f"/api/items/{self.cream}", {"public_price": 50000})
        self.assertEqual(self.said(self.refused(r, "items.price")), [
            ("الصنف", "Tenprilex 5mg cream"), ("السعر الآن", "450.00 ج"), ("السعر الجديد", "500.00 ج")])
        c = self.s.create_customer(self.ctx, name="عميل يدفع", credit_limit=0)
        r = self.send("POST", f"/api/customers/{c}/payments", {"amount": 1500, "method": "cash"})
        self.assertEqual(self.said(self.refused(r, "customers.manage")), [("العميل", "عميل يدفع"), ("المبلغ", "15.00 ج")])

    def test_an_item_he_may_not_see_is_not_named_to_him(self):
        secret = self.item("Hidden Thing", 5000)
        with self.db.transaction():
            self.db.execute("UPDATE items SET hidden=1 WHERE id=?", (secret,))
        r = self.send("PATCH", f"/api/items/{secret}", {"public_price": 6000})
        self.assertNotIn("Hidden", r.text)

    def test_another_pharmacys_things_have_no_words_here(self):
        other, octx = self.second_tenant()
        sid = self.s.create(octx)
        customer = self.s.create_customer(octx, name="STRANGER customer", credit_limit=0)
        item = cat.create_item(self.db, octx, {"name_en": "STRANGER item", "public_price": 7700})
        invoice = Purchasing(self.db, self.s0).create_manual(octx, supplier_id=cat.create_supplier(self.db, octx, name="STRANGER supplier"))
        for method, path, body in (("POST", f"/api/customers/{customer}/payments", {"amount": 100, "method": "cash"}),
                                   ("PATCH", f"/api/items/{item}", {"public_price": 100}), ("POST", f"/api/purchases/{invoice}/approve", {}),
                                   ("POST", f"/api/items/{item}/adjust", {"qty_delta": 5, "reason": "found"})):
            r = self.send(method, path, body)
            self.assertIn(r.status_code, (403, 404), (path, r.text))
            self.assertNotIn("STRANGER", r.text)
        for method, path, body in (("GET", f"/api/sales/{sid}", None), ("POST", f"/api/sales/{sid}/return", {"lines": {"x": 1}, "preview": True}),
                                   ("POST", f"/api/sales/{sid}/return", {"lines": {"x": 1}, "refund_method": "cash", "reason": "تجربة"})):
            r = self.send(method, path, body)
            self.assertEqual(r.status_code, 404, r.text)

    def test_an_action_without_words_still_asks_and_a_fault_in_the_words_never_stops_the_box(self):
        from unittest import mock

        from app.core import approval_words
        d = self.refused(self.send("GET", "/api/money/accounts"), "cash.see_expected")
        self.assertEqual(d["summary"], {"method": "GET", "target": "/api/money/accounts"})
        sid, _ = self.sell(self.pctx)
        with mock.patch.object(approval_words, "describe", side_effect=RuntimeError("x")), self.assertLogs("pharm", "ERROR"):
            d = self.refused(self.send("GET", f"/api/sales/{sid}"), "sales.return_others")
        self.assertEqual(d["summary"], {"method": "GET", "target": f"/api/sales/{sid}"})


class TestOneReturn(Box):
    def back(self, sid, line, qty=1, **more):
        """The two requests of the return screen: the figures, then what is saved."""
        base = {"lines": {line: qty}, "refund_method": "auto", "channel_id": None}
        return {**base, "preview": True}, {**base, "reason": "العميل رجعها", "expected_refund": 45000 * qty,
                                          "expected_change_back": 0,
                                          "expected_payments": [{"method": "cash", "channel_id": None, "amount": 45000 * qty}], **more}

    def test_a_colleagues_invoice_asks_twice_to_open_it_and_to_give_the_money(self):
        sid, line = self.sell(self.pctx)
        no, when = (self.s.get(self.ctx, sid)[k] for k in ("sale_no", "completed_at"))
        look, save = self.back(sid, line)
        opened = self.approve(self.refused(self.send("GET", f"/api/sales/{sid}"), "sales.return_others"))
        self.assertGreater(opened["expires_in"], 300)                     # as long as a customer needs to make up his mind
        self.assertEqual(self.send("GET", f"/api/sales/{sid}", token=opened["token"]).status_code, 200)
        q = self.send("POST", f"/api/sales/{sid}/return", look, token=opened["token"])
        self.assertEqual((q.status_code, q.json().get("refund")), (200, 45000), q.text)      # no second PIN for the figures
        d = self.refused(self.send("POST", f"/api/sales/{sid}/return", save), "sales.return_others")
        self.assertEqual(self.said(d), [
            ("رقم الفاتورة", str(no)), ("البائع", "هاني"), ("وقت البيع", when), ("يرجع للمخزون", "Tenprilex 5mg cream · 1 وحدة"),
            ("يُرد للعميل", "450.00 ج"), ("السبب", "العميل رجعها")])
        self.assertEqual(self.count("sale_returns"), 0)
        done = self.send("POST", f"/api/sales/{sid}/return", save, key=f"k{self.n}", token=self.approve(d)["token"])
        self.assertEqual((done.status_code, done.json().get("refund")), (200, 45000), done.text)
        again = self.send("GET", f"/api/sales/{sid}", token=opened["token"])        # the page drawn again: no PIN
        self.assertEqual((again.status_code, again.json()["returned_total"]), (200, 45000))
        row = self.db.one("SELECT after_json FROM audit_log WHERE action='sale.return' AND entity_id=?", (sid,))
        self.assertEqual(json.loads(row["after_json"])["approved_by"], self.owner)

    def test_the_approval_that_opened_the_invoice_moves_no_money(self):
        sid, line = self.sell(self.pctx)
        other, other_line = self.sell(self.pctx)
        look, save = self.back(sid, line)
        token = self.approve(self.refused(self.send("GET", f"/api/sales/{sid}"), "sales.return_others"))["token"]
        tries = [("POST", f"/api/sales/{sid}/return", save), ("POST", f"/api/sales/{sid}/return", {**save, "preview": False}),
                 ("POST", f"/api/sales/{sid}/return", {**save, "preview": "true"}), ("POST", f"/api/sales/{sid}/void", {"reason": "غلط خالص"}),
                 ("GET", f"/api/sales/{other}", None), ("POST", f"/api/sales/{other}/return", {**look, "lines": {other_line: 1}}),
                 ("POST", f"/api/sales/{sid}/exchange", {**save, "new_sale_id": other})]
        for method, path, body in tries:
            r = self.send(method, path, body, token=token)
            self.assertEqual((r.status_code, r.json()["error"]["code"]), (403, "approval_mismatch"), (method, path, body))
        self.assertEqual((self.count("sale_returns"), self.count("sales")), (0, 2))
        stranger = TestClient(self.app)                                   # the same person signed in somewhere else
        self.http_login("asst", PW, client=stranger)
        self.assertEqual(self.send("GET", f"/api/sales/{sid}", token=token, client=stranger).status_code, 403)

    def test_the_figures_of_an_exchange_show_nothing_of_another_invoice(self):
        """The replacement is his own open invoice: neither his own rights nor an approval for one invoice tells him the
        total of a colleague's other one."""
        mine, line = self.sell(self.actx)
        theirs, their_line = self.sell(self.pctx)
        other, _ = self.sell(self.pctx, self.item("Dear Thing", 98700))
        token = self.approve(self.refused(self.send("GET", f"/api/sales/{theirs}"), "sales.return_others"))["token"]
        for sid, l, t in ((mine, line, None), (theirs, their_line, token)):
            r = self.send("POST", f"/api/sales/{sid}/exchange", {"preview": True, "lines": {l: 1}, "new_sale_id": other,
                                                                "refund_method": "cash"}, token=t)
            self.assertEqual(r.status_code, 403, r.text)
            self.assertNotIn("987", self.told(r.json()))
        new = self.s.create(self.actx)
        self.s.add_line(self.actx, new, self.cream, units=1)
        r = self.send("POST", f"/api/sales/{theirs}/exchange", {"preview": True, "lines": {their_line: 1}, "new_sale_id": new,
                                                               "refund_method": "cash"}, token=token)
        self.assertEqual((r.status_code, r.json().get("net")), (200, 0), r.text)

    def test_the_figures_of_an_invoice_he_may_not_open_are_not_given(self):
        sid, line = self.sell(self.pctx)
        d = self.refused(self.send("POST", f"/api/sales/{sid}/return", self.back(sid, line)[0]), "sales.return_others")
        self.assertEqual((d["summary"]["method"], d["summary"]["target"]), ("GET", f"/api/sales/{sid}"))   # what a PIN here opens
        self.assertNotIn("450", self.told(d))

    def test_a_late_return_shows_its_figures_and_asks_once_at_the_save(self):
        sid, line = self.sell(self.actx, days_ago=30)
        look, save = self.back(sid, line)
        q = self.send("POST", f"/api/sales/{sid}/return", look)
        self.assertEqual((q.status_code, q.json().get("refund")), (200, 45000), q.text)
        d = self.refused(self.send("POST", f"/api/sales/{sid}/return", save), "sales.return_late")
        self.assertIn(("مدة المرتجع", "مرّ 30 يومًا، والمدة 14"), self.said(d))
        self.assertNotIn("البائع", [label for label, _ in self.said(d)])               # his own invoice
        done = self.send("POST", f"/api/sales/{sid}/return", save, key=f"k{self.n}", token=self.approve(d)["token"])
        self.assertEqual(done.status_code, 200, done.text)

    def test_the_figures_write_nothing(self):
        sid, line = self.sell(self.actx, days_ago=30)
        before = [self.count(t) for t in ("sale_returns", "stock_movements", "cash_movements", "audit_log", "notifications")]
        self.assertEqual(self.send("POST", f"/api/sales/{sid}/return", self.back(sid, line)[0]).status_code, 200)
        self.assertEqual(before, [self.count(t) for t in ("sale_returns", "stock_movements", "cash_movements", "audit_log", "notifications")])

    def test_card_money_turns_into_cash_with_an_approval_in_the_figures_too(self):
        """Codex P1 on #403 stays as it was: this one is asked for before a figure is shown."""
        channels.ensure_defaults(self.db)
        visa = next(c["id"] for c in channels.listing(self.db, self.ctx) if c["kind"] == "card")
        sid = self.s.create(self.actx)
        d = self.s.add_line(self.actx, sid, self.cream, units=1)
        self.s.complete(self.actx, sid, payments=[{"method": "card", "amount": d["total"], "channel_id": visa}], safety_decisions={})
        look = {**self.back(sid, d["lines"][0]["id"])[0], "refund_method": "cash"}
        self.refused(self.send("POST", f"/api/sales/{sid}/return", look), "sales.refund_other_method")

    def test_many_items_are_counted_after_the_sixth(self):
        sid = self.s.create(self.pctx)
        for n in range(8):
            d = self.s.add_line(self.pctx, sid, self.item(f"Thing {n}", 1000, pack=2), units=3)
        self.s.complete(self.pctx, sid, paid_cash=d["total"], safety_decisions={i: "ok" for i in range(len(self.s.safety_check(self.pctx, sid)))})
        lines = {l["id"]: 3 for l in d["lines"]}
        r = self.send("POST", f"/api/sales/{sid}/return", {"lines": lines, "refund_method": "cash", "reason": "كلها"})
        said = self.said(self.refused(r, "sales.return_others"))
        goods = [v for label, v in said if label == "يرجع للمخزون"]
        self.assertEqual((len(goods), goods[0]), (6, "Thing 0 · 1 علبة + 1 وحدة"))
        self.assertIn(("وأصناف أخرى", "2"), said)

    def test_whoever_recorded_a_return_prints_its_paper(self):
        sid, line = self.sell(self.pctx)
        d = self.refused(self.send("POST", f"/api/sales/{sid}/return", self.back(sid, line)[1]), "sales.return_others")
        rid = self.send("POST", f"/api/sales/{sid}/return", self.back(sid, line)[1], key=f"k{self.n}",
                        token=self.approve(d)["token"]).json()["return_id"]
        page = self.a.get(f"/return-receipt/{rid}", headers=H)
        self.assertEqual(page.status_code, 200, page.text[:300])
        self.assertIn("450.00", page.text)
        own = self.s.return_items(self.ctx, self.sell(self.pctx)[0], {self.db.one(
            "SELECT id FROM sale_lines ORDER BY rowid DESC LIMIT 1")["id"]: 1}, refund_method="cash", reason="المالك سجّله")
        self.assertEqual(self.a.get(f"/return-receipt/{own['return_id']}", headers=H).status_code, 403)    # not his: as before


class TestTheBoxAndTheActionReadOneRequest(Box):
    """However a request writes a figure, the box says the one the action will take; a figure the action is not held to is told as
    not written. The screens of the program always write them the plain way."""

    def money_back(self, body, lang=None, **headers):
        """A return of a colleague's sale of two boxes: (its goods and its money in the box, what was given back by it)."""
        sid, line = self.sell(self.pctx, units=2)
        body = {"lines": {line: 2}, "refund_method": "cash", "reason": "رجعها", **{k: {line: 2 if v is None else v} if k == "lines" else v for k, v in body.items()}}
        self.n += 1
        sent = {**H, "Idempotency-Key": f"m{self.n}", "Content-Type": "application/json", **({"X-UI-Lang": lang} if lang else {}), **headers}
        ask = lambda **more: self.a.post(f"/api/sales/{sid}/return", content=json.dumps(body), headers={**sent, **more})      # noqa: E731
        d = self.refused(ask(), "sales.return_others")
        done = ask(**{"X-Approval": self.approve(d)["token"]})
        self.assertEqual(done.status_code, 200, done.text)
        told = dict(self.said(d))
        return [told.get(x) for x in (("Back to stock", "Refund to the customer") if lang else ("يرجع للمخزون", "يُرد للعميل"))], done.json()["refund"]

    def test_a_return(self):
        two, all_of_it, not_said = "Tenprilex 5mg cream · 2 وحدة", "900.00 ج", "غير مكتوب في الطلب"
        for body, headers, said in (({"expected_refund": 90000}, {}, [two, all_of_it]),
                                    ({"expected_refund": "90000", "lines": "2"}, {}, [two, all_of_it]),
                                    ({"expected_refund": 90000.0, "lines": 2.0}, {}, [two, all_of_it]),
                                    ({"expected_refund": "٩٠٠٠٠", "lines": " ٢ "}, {}, [two, all_of_it]),
                                    ({"expected_refund": 90000}, {"Content-Type": "text/plain"}, [two, all_of_it]),
                                    ({}, {}, [two, not_said]),
                                    ({"expected_refund_due": [{"method": "cash", "amount": 1000}]}, {}, [two, not_said])):     # an exchange's field
            with self.subTest(body, **headers):
                self.assertEqual(self.money_back(body, **headers), (said, 90000))
        self.assertEqual(self.money_back({}, lang="en")[0][1], "not written in the request")

    def test_an_exchange(self):
        sid, line = self.sell(self.pctx, units=2)
        new = self.s.create(self.actx)
        self.s.add_line(self.actx, new, self.cream, units=1)
        body = {"lines": {line: 2}, "new_sale_id": new, "refund_method": "cash", "reason": "بدّلها"}
        money = lambda more: [dict(self.said(self.refused(self.send("POST", f"/api/sales/{sid}/exchange", {**body, **more}), "sales.return_others"))).get(x)      # noqa: E731
                              for x in ("فاتورة الاستبدال", "يُرد للعميل")]
        self.assertEqual(money({"expected_new_total": "45000", "expected_refund_due": [{"method": "cash", "amount": 45000}]}), ["450.00 ج", "450.00 ج"])
        self.assertEqual(money({"expected_refund": 1000}), ["غير مكتوب في الطلب"] * 2)

    def test_money_in_and_out_and_the_stock(self):
        c = self.s.create_customer(self.ctx, name="عميل الدفعة", credit_limit=500000)
        sid = self.s.create(self.actx, c)
        self.s.add_line(self.actx, sid, self.cream, units=1)
        for method, path, body, right, said in (
                ("POST", f"/api/customers/{c}/payments", {"amount": "150000", "method": "cash"}, "customers.manage", ("المبلغ", "1,500.00 ج")),
                ("POST", f"/api/customers/{c}/payments", {"method": "cash"}, "customers.manage", ("المبلغ", "غير مكتوب في الطلب")),
                ("POST", f"/api/sales/{sid}/complete", {"on_credit": "45000"}, "sales.credit", ("آجل على حسابه", "450.00 ج")),
                ("POST", "/api/cash/movements", {"kind": "payout", "amount": "5000", "note": "شاي"}, "cash.manage", ("يخرج من الخزينة", "50.00 ج")),
                ("POST", "/api/cash/movements", {"kind": "deposit", "amount": 5000, "note": "فكة"}, "cash.manage", ("يدخل الخزينة", "50.00 ج")),
                ("POST", f"/api/items/{self.cream}/adjust", {"qty_delta": "-5", "reason": "damaged"}, "inventory.adjust", ("تغيير الرصيد", "- 5 وحدة")),
                ("POST", f"/api/items/{self.cream}/adjust", {"set_to": 0, "qty_delta": 5, "reason": "missing"}, "inventory.adjust", ("تغيير الرصيد", "يصبح 0")),
                ("PATCH", f"/api/items/{self.cream}", {"public_price": "51000"}, "items.write", ("السعر الجديد", "510.00 ج"))):
            with self.subTest(path, **body):
                self.assertIn(said, self.said(self.refused(self.send(method, path, body), right)))

    def test_the_goods_of_an_old_invoice_and_the_reason_of_a_warning(self):
        from unittest import mock

        from app.core import approval_words
        told = lambda path, body, **refusal: [(f["label"], f.get("item"), f.get("value")) for f in approval_words.describe(      # noqa: E731
            self.db, self.actx, "POST", path, body, refusal).get("facts", [])]
        rows = [{"line_key": n, "item": f"Old {n}"} for n in range(1, 9)]
        with mock.patch("app.sales.estock_returns.invoice_lines", return_value=rows):
            out = told("/api/estock/sales/77/return", {"lines": {str(n): f" {n} " for n in range(1, 9)}, "reason": "قديمة"})
        self.assertEqual((out[1], out[6], out[7]), (("يرجع للمخزون", "Old 1", "1 وحدة"), ("يرجع للمخزون", "Old 6", "6 وحدة"), ("وأصناف أخرى", None, "2")))
        sid = self.s.create(self.actx)
        self.s.add_line(self.actx, sid, self.cream, units=1)
        self.assertIn(("السبب", None, "الدكتور عارف"), told(f"/api/sales/{sid}/complete", {"safety_decisions": {"٠": "الدكتور عارف"}},
                                                             findings=[{"requires": "override", "message": "تعارض"}]))


SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, sid, pin] = process.argv.slice(1);
""" + LOGIN + r"""
  const boxes = [];
  const approve = async () => {                      // the owner beside him: what does the box say, and his PIN
    await p.waitForSelector('#approveDlg[open]', { timeout: 15000 });
    boxes.push(await p.locator('#approveDlg').innerText());
    await p.locator('#approveDlg [name=pin]').fill(pin);
    await p.locator('#approveDlg button[value=ok]').click();
    await p.waitForSelector('#approveDlg[open]', { state: 'detached', timeout: 15000 }).catch(() => {});
  };
  await p.goto(base + '/#/sales/' + sid);
  await approve();
  await p.locator('[data-ret]').fill('1');
  await p.locator('#rReason').fill('العميل رجعها');
  await p.locator('#rGo').click();
  await p.waitForSelector('#rConfirm[open], #approveDlg[open]');
  const figures = await p.locator('#rConfirm[open]').count();      // the figures come with no box between
  await p.locator('#rConfirm button[value=ok]').click();
  await approve();
  await p.waitForFunction(() => document.querySelectorAll('[data-print=return]').length === 1, null, { timeout: 15000 });
  await p.waitForTimeout(400);
  const after = await p.locator('#approveDlg[open]').count();      // the page is drawn again without a question
  await p.goto(base + '/#/sales'); await p.waitForSelector('#sGo');
  await p.goto(base + '/#/sales/' + sid);                          // he left it: the next time is another approval
  await p.waitForSelector('#approveDlg[open]', { timeout: 15000 });
  console.log(JSON.stringify({ boxes, figures, after }));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestOnTheScreen(Box):
    def test_a_return_of_a_colleagues_invoice_opens_two_boxes_that_can_be_read(self):
        sid, _ = self.sell(self.pctx)
        out = run_node(self, SCRIPT, "asst", PW, sid, "9753")
        self.assertEqual((len(out["boxes"]), out["figures"], out["after"]), (2, 1, 0), out)
        opened, paid = out["boxes"]
        for words in ("فتح فاتورة باعها شخص آخر", "هاني"):
            self.assertIn(words, opened)
        for words in ("مرتجع فاتورة باعها شخص آخر", "هاني", "TENPRILEX 5MG CREAM", "450.00 ج", "العميل رجعها"):
            self.assertIn(words, paid)
        self.assertNotIn("450", opened)
        self.assertNotIn("/api/", opened + paid)
        self.assertEqual(self.count("sale_returns"), 1)
