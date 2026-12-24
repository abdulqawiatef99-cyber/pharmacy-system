"""Every change of money, of stock, of a price or of a person's rights leaves one line in the log: what was done, by whom, on what and with which
figures (AGENTS.md: a write and its record stand in one transaction). The program writes 204 kinds of line and on 24/12/2026 no test named 96 of
them: an edit that lost the line of an approved count, of a purchase that was cancelled or of money moved out of the treasury would have passed
every test. The lines are there; this holds them, those of money and stock first. Synthetic data only."""
import json
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

from app import config
from app.catalog import card, service as cat
from app.core import accounts
from app.finance import change_count, expenses, money, payroll, reconcile, schedules
from app.inventory import hospital_store, layers, service as inv
from app.inventory.counting import Counting
from app.procurement import suppliers
from app.purchasing import entry_settings
from app.purchasing.service import Purchasing
from app.recalls.service import Recalls
from app.reports import hikma_claim
from app.sales import contracts, customers, registers, rounding, shift_tools
from app.sales.cash import CashDrawer
from app.sales.service import local_today
from tests.test_sales import SalesCase

WHY = "سبب مكتوب"
LATER = (local_today() + timedelta(days=400)).isoformat()


class Recorded(SalesCase):
    def setUp(self):
        super().setUp()
        self.p = Purchasing(self.db, replace(config.load(), upload_dir=self.tmp / "up"))
        self.sup = cat.create_supplier(self.db, self.ctx, name="مورد تجربة", supplier_type="company")
        self.cust = self.s.create_customer(self.ctx, name="عميل تجربة")
        self.bank = money.create_account(self.db, self.ctx, "بنك تجربة", "bank")["id"]
        money.post_opening(self.db, self.ctx, "treasury", 500000, source="count")
        self.safe = money.find_treasury(self.db, self.ctx.org_id)

    def left(self, call) -> list[dict]:
        """The lines that `call` leaves, in their order; each says who did it and in which pharmacy."""
        mark = self.db.one("SELECT max(seq) n FROM audit_log")["n"]
        self.got = call()
        rows = [dict(r) for r in self.db.all("SELECT * FROM audit_log WHERE seq>? ORDER BY seq", (mark,))]
        for r in rows:
            self.assertEqual((r["org_id"], r["user_id"]), (self.ctx.org_id, self.ctx.user_id), r["action"])
        return [{**r, "before": json.loads(r["before_json"] or "null"), "after": json.loads(r["after_json"] or "null")} for r in rows]

    def recorded(self, action: str, call, about=None, before=None, **after):
        """`call` leaves one line of this kind, about `about`, and it says at least these figures."""
        rows = [r for r in self.left(call) if r["action"] == action]
        self.assertEqual(len(rows), 1, f"{action}: {len(rows)} lines")
        if about is not None:
            self.assertEqual(rows[0]["entity_id"], about(self.got) if callable(about) else about, action)
        if before is not None:
            self.assertEqual(rows[0]["before"], before, action)
        self.assertEqual({k: (rows[0]["after"] or {}).get(k) for k in after}, after, action)
        return rows[0]

    def invoice(self, no="S-1", **line) -> str:
        i = self.p.create_manual(self.ctx, supplier_id=self.sup)
        self.p.update_header(self.ctx, i, {"invoice_no": no}, None)
        self.p.add_line(self.ctx, i, {"item_id": self.pan, "qty": 2, "unit_net_price": 3000, "public_price": 4000, "batch_no": "L1", "expiry_date": LATER, **line}, None)
        return i

    def approve(self, i):
        return self.p.approve(self.ctx, i, self.p.get(self.ctx, i)["invoice"]["version"])


class TestMoney(Recorded):
    def test_the_money_places(self):
        self.recorded("money.transfer", lambda: money.transfer(self.db, self.ctx, self.safe, self.bank, 12345, WHY),
                      **{"from": self.safe, "to": self.bank, "amount": 12345, "note": WHY})
        self.recorded("money.count", lambda: money.count(self.db, self.ctx, self.safe, 487000, WHY), self.safe,
                      expected=487655, counted=487000, difference=-655, reason=WHY)
        self.recorded("money.account_update", lambda: money.update_account(self.db, self.ctx, self.bank, {"name": "بنك تاني"}), self.bank,
                      before={"name": "بنك تجربة"}, name="بنك تاني")
        self.recorded("money.route", lambda: money.set_route(self.db, self.ctx, "card", None, self.bank), account_id=self.bank)

    def test_the_drawer(self):
        self.recorded("cash.deposit", lambda: CashDrawer(self.db).movement(self.ctx, 5000, "deposit", WHY), amount=5000, note=WHY)
        self.recorded("cash.float_target", lambda: shift_tools.save_target(self.db, self.ctx, {"10000": 20000, "coins": 500}), self.ctx.org_id, **{"10000": 20000, "coins": 500})
        self.recorded("cash.change_count_days", lambda: change_count.set_every_days(self.db, self.ctx, 3), before={"every_days": 0}, every_days=3)
        self.recorded("cash.change_count", lambda: change_count.record(self.db, self.ctx, {"10000": 2}, None), total=20000)

    def test_the_cashiers_rounding(self):
        r = self.recorded("settings.invoice_rounding", lambda: rounding.set_step(self.db, self.ctx, 50))
        self.assertEqual((r["before"], r["after"]), (0, 50))
        r = self.recorded("settings.manual_rounding_limit", lambda: rounding.set_manual_limit(self.db, self.ctx, 75))
        self.assertEqual((r["before"], r["after"]), (100, 75))

    def test_an_expense_and_what_is_due_every_month(self):
        rent = expenses.add_category(self.db, self.ctx, "إيجار")[0]
        self.recorded("expense.record", lambda: expenses.record(self.db, self.ctx, category_id=rent["id"], amount=4000, paid_from=self.safe, note=WHY),
                      lambda got: got["id"], amount=4000, category=rent["name"], **{"from": self.safe}, approved=True)
        month = local_today().isoformat()[:7]
        self.recorded("expense_schedule.create", lambda: schedules.save(self.db, self.ctx, {
            "name": "إيجار", "category_id": rent["id"], "amount": 90000, "day_of_month": 5, "start_month": month, "paid_from": self.safe}), amount=90000, account_id=self.safe)
        sid = self.db.one("SELECT id FROM expense_schedules")["id"]
        self.recorded("expense_schedule.skip", lambda: schedules.skip(self.db, self.ctx, sid, month), sid, period=month)

    def test_a_salary(self):
        uid = accounts.add_user(self.db, self.ctx, username="worker", full_name="موظف تجربة", password="Worker-Pass-2026", role_code="assistant")
        month = local_today().isoformat()[:7]
        self.recorded("payroll.set_pay", lambda: payroll.set_pay(self.db, self.ctx, uid, 300000, 26), uid, salary=300000, work_days=26)
        self.recorded("payroll.advance", lambda: payroll.add_advance(self.db, self.ctx, uid, 20000, month, None, self.safe), uid,
                      amount=20000, month=month, **{"from": self.safe})
        self.recorded("attendance.fix", lambda: payroll.fix_attendance(self.db, self.ctx, uid, f"{month}-01", "09:00", "17:00", WHY), uid,
                      **{"day": f"{month}-01", "in": "09:00", "out": "17:00", "note": WHY})
        self.recorded("payroll.approve", lambda: payroll.approve(self.db, self.ctx, uid, month, bonus=5000), uid, month=month, base=300000, advances=20000)

    def test_a_balance_that_was_corrected(self):
        for party, who in (("supplier", self.sup), ("customer", self.cust)):
            with self.subTest(party):
                self.recorded(f"{party}.reconcile", lambda: reconcile.post_adjustment(self.db, self.ctx, party, who, 700, "correction", note=WHY), who,
                              before={"balance": 0}, difference=700, type="correction", note=WHY)


class TestBuyingAndStock(Recorded):
    def test_a_supplier_and_his_invoice(self):
        self.recorded("supplier.create", lambda: cat.create_supplier(self.db, self.ctx, name="مورد تاني", supplier_type="warehouse"), lambda got: got, name="مورد تاني")
        self.recorded("supplier.update", lambda: suppliers.update(self.db, self.ctx, self.sup, {"phone": "0100"}), self.sup, before={"phone": None}, phone="0100")
        i = self.invoice(public_price=4400)
        self.recorded("purchase.catalog_price", lambda: self.approve(i), self.pan, before={"public_price": 4000}, public_price=4400, invoice_id=i)
        v = self.p.get(self.ctx, i)["invoice"]["version"]
        self.recorded("purchase.cancel", lambda: self.p.cancel(self.ctx, i, "فاتورة مكررة", v), i, before={"status": "approved"}, reason="فاتورة مكررة", reversed_units=4)

    def test_a_count(self):
        c = Counting(self.db)
        self.recorded("count.create", lambda: c.create(self.ctx, title="جرد"), lambda got: got, scope="full")
        sid = self.got
        for lot in self.db.all("SELECT id, batch_no FROM batches WHERE item_id=?", (self.pan,)):
            c.record(self.ctx, sid, item_id=self.pan, qty={"OLD": 1, "NEW": 10}[lot["batch_no"]], batch_id=lot["id"])
        # two strips missing, at the 15.77 that three at 15.00 and ten at 16.00 come to
        r = self.recorded("count.approve", lambda: c.approve(self.ctx, sid, shortage_reason="lost"), sid, adjustment_lines=1, shortage_reason="lost")
        self.assertEqual({k: r["after"]["summary"][k] for k in ("shortage_units", "shortage_value_piasters", "excess_units")},
                         {"shortage_units": 2, "shortage_value_piasters": 3154, "excess_units": 0})

    def test_the_hospitals_store(self):
        hospital_store.set_enabled(self.db, self.ctx, True)
        line = {"item_id": self.pan, "units": 6, "expiry_date": LATER, "batch_no": "H1", "unit_cost": "12.50", "pack_price": None}
        self.recorded("hospital_store.opening", lambda: hospital_store.post_opening(self.db, self.ctx, [line], hospital_store.new_ref(), WHY),
                      lines=1, units=6, cost_piastres=7500, note=WHY)

    def test_a_recall(self):
        r = Recalls(self.db)
        rows = self.left(lambda: r.add_notice(self.ctx, title="نشرة تجربة", items=[{"product_name": "Panadol 500mg 24 tab", "batch_numbers": ["NEW"], "action": "recall"}]))
        self.assertEqual([(x["action"], x["entity_id"]) for x in rows], [("recall.notice_add", self.got), ("recall.matched", self.got)])
        self.assertEqual(rows[1]["after"], {"new_matches": 1})
        found = self.db.one("SELECT id FROM recall_matches")["id"]
        self.recorded("recall.decide", lambda: r.decide(self.ctx, found, "handled", WHY), found, status="handled", note=WHY)
        lot = self.db.one("SELECT id FROM batches WHERE batch_no='NEW'")["id"]
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=self.pan, qty_delta=5, batch_id=lot, movement_type="purchase", unit_cost=Decimal("16"))
        self.recorded("recall.reopened", lambda: r.match_new_batches(self.ctx), batch_id=lot, qty=15)

    def test_the_owners_switches(self):
        self.recorded("settings.purchase_vat_button", lambda: entry_settings.save_vat_button(self.db, self.ctx, {"vat_button": True}), before={"vat_button": False}, vat_button=True)
        self.recorded("settings.stock_reprice", lambda: cat.save_stock_reprice(self.db, self.ctx, {"stock_reprice": True}), before={"stock_reprice": False}, stock_reprice=True)
        self.recorded("settings.cost_per_lot", lambda: layers.choose(self.db, self.ctx, True), self.ctx.org_id, **{"from": layers.next_month(local_today()).isoformat()})


class TestTheRest(Recorded):
    def test_the_hospitals_claim(self):
        """What was asked of the hospital, as it stood when it was recorded: branch, days, figures."""
        hikma_claim.save_settings(self.db, self.ctx, "shibin", self.cust)
        with self.db.transaction():
            self.db.execute("UPDATE customers SET credit_limit=1000000 WHERE id=?", (self.cust,))
        sid = self.s.create(self.ctx, self.cust)
        d = self.s.add_line(self.ctx, sid, self.pan, units=2)
        done = self.s.complete(self.ctx, sid, on_credit=d["total"], safety_decisions=self.ack_all(sid))
        with self.db.transaction():
            self.db.execute("UPDATE sales SET completed_at='2026-01-10T10:00:00.000000Z' WHERE id=?", (done["id"],))
        seen = hikma_claim.claim(self.db, self.ctx, "shibin", "2026-01-01", "2026-01-31")
        self.recorded("hikma_claim.issue", lambda: hikma_claim.issue(self.db, self.ctx, "shibin", "2026-01-01", "2026-01-31", expected=seen["fingerprint"]),
                      lambda got: got["saved"]["id"], branch="shibin", total=seen["total"], net=seen["net"], **{"from": "2026-01-01", "to": "2026-01-31"})

    def test_a_contract(self):
        self.recorded("contract.create", lambda: contracts.save(self.db, self.ctx, {"name": "تعاقد", "discount_local_bp": 500, "discount_imported_bp": 0}),
                      name="تعاقد", discount_local_bp=500)
        kid = self.db.one("SELECT id FROM contracts")["id"]
        self.recorded("customer.contract", lambda: contracts.link_customer(self.db, self.ctx, self.cust, kid), self.cust, before={"contract": None}, contract=kid)

    def test_a_customers_medicine(self):
        self.recorded("customer.refill_save", lambda: customers.save_refill(self.db, self.ctx, self.cust, self.pan, 2, 30), self.cust, item=self.pan, qty=2, days=30)
        self.recorded("customer.refill_remove", lambda: customers.remove_refill(self.db, self.ctx, self.cust, self.pan), self.cust, item=self.pan)

    def test_an_item(self):
        self.recorded("item.barcode_add", lambda: cat.add_barcode(self.db, self.ctx, self.pan, "6221000000017"), self.pan, barcode="6221000000017")
        self.recorded("item.barcode_remove", lambda: card.remove_barcode(self.db, self.ctx, self.pan, "6221000000017"), self.pan, before={"barcode": "6221000000017"})
        self.recorded("item.shortage", lambda: card.set_shortage(self.db, self.ctx, self.pan, True), self.pan, on=True)
        self.recorded("category.save", lambda: card.save_category(self.db, self.ctx, {"name": "قسم تجربة"}), name="قسم تجربة")

    def test_a_person_and_a_drawer(self):
        self.recorded("user.create", lambda: accounts.add_user(self.db, self.ctx, username="seller", full_name="بائع تجربة", password="Seller-Pass-2026", role_code="assistant"),
                      lambda got: got, username="seller", role="assistant")
        self.recorded("register.save", lambda: registers.save(self.db, self.ctx, {"name": "خزينة 2"}), name="خزينة 2")
        rid = self.db.one("SELECT max(id) i FROM registers")["i"]
        self.recorded("register.bind", lambda: registers.bind(self.db, self.ctx, rid), str(rid), name="خزينة 2")
