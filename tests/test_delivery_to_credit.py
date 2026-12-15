"""A delivery invoice saved as cash by mistake, corrected to credit on the customer's account (owner 14/12/2026,
app/sales/delivery_credit.py). Three states (out, delivered, settled by mistake), the drawer with the shift open
and closed, every refusal, and the hospital claim reading the corrected invoice as on the account.
Synthetic data only."""
from pathlib import Path

from app.core import people
from app.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from app.core.permissions import DEFAULT_ROLES
from app.db import new_id
from app.inventory import service as inv
from app.reports import hikma_claim as hk
from app.sales import delivery_credit as dc
from app.sales import shift_tools
from tests.helpers import today
from tests.test_api import APICase, H
from tests.test_cashier_v2 import PW, V2

REASON = "عميل آجل والفاتورة حُفظت نقدي بالخطأ"


class Case(V2):
    def setUp(self):
        super().setUp()
        self.cust = self.s.create_customer(self.ctx, name="مستشفى تجربة", credit_limit=1_000_000)

    def delivery(self, customer="default", payments=None, units=2):
        """A completed delivery invoice of 40.00, paid in cash by default: 'out', the cash with the courier."""
        sid = self.s.create(self.ctx, self.cust if customer == "default" else customer)
        self.s.add_line(self.ctx, sid, self.pan, units=units)
        d = self.s.set_details(self.ctx, sid, {"kind": "delivery", "delivery": {"phone": "0100", "courier": "مندوب"}})
        return self.done(d, payments or [{"method": "cash", "amount": d["total"]}])

    def rows(self, table):
        return self.db.one(f"SELECT count(*) n FROM {table}")["n"]

    def snapshot(self):
        return {t: self.rows(t) for t in ("cash_movements", "stock_movements", "customer_ledger", "money_movements",
                                          "delivery_credit_corrections", "notifications")}

    def expected(self):
        return self.cd.summary(self.ctx)["expected_cash"]

    def refused(self, code, sid, reason=REASON, ctx=None, exc=Conflict, **kw):
        """The refusal, and that it wrote nothing."""
        before, audits = self.snapshot(), self.rows("audit_log")
        with self.assertRaises(exc) as e:
            dc.to_credit(self.db, ctx or self.ctx, sid, reason, **kw)
        if code:
            self.assertEqual(e.exception.code, code)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.rows("audit_log"), audits)
        self.assertRegex(e.exception.message, "[؀-ۿ]")       # an Arabic sentence
        return e.exception


class TestStates(Case):
    def check_corrected(self, sid, drawer):
        s = self.s.get(self.ctx, sid)
        self.assertEqual((s["paid_cash"], s["on_credit"], s["rounding"], s["total"]), (0, 4000, 0, 4000))
        self.assertEqual(s["payments"], [{"method": "credit", "amount": 4000, "channel": None}])
        self.assertEqual((s["delivery"]["status"], s["delivery"]["cash_due"]), ("settled", 0))
        self.assertEqual(s["payment_correction"]["drawer"], drawer)
        self.assertEqual(s["payment_correction"]["reason"], REASON)
        self.assertEqual(self.s.balance(self.ctx, self.cust), 4000)
        led = [dict(r) for r in self.db.all("SELECT amount, kind, ref_id, note FROM customer_ledger WHERE customer_id=?",
                                            (self.cust,))]
        self.assertEqual([(l["amount"], l["kind"], l["ref_id"]) for l in led], [(4000, "credit_sale", sid)])
        self.assertIn(REASON, led[0]["note"])
        self.assertEqual(self.s.open_deliveries(self.ctx), [])
        a = self.db.one("SELECT after_json FROM audit_log WHERE action='delivery.to_credit' AND entity_id=?", (sid,))
        self.assertIn(REASON, a["after_json"])
        n = self.db.one("SELECT title, body, severity FROM notifications WHERE kind='delivery_to_credit' AND entity_id=?", (sid,))
        self.assertIn(str(s["sale_no"]), n["title"])
        self.assertIn(REASON, n["body"])
        self.assertEqual(inv.verify_balances(self.db, self.ctx.org_id), [])
        return s

    def test_out_no_drawer_no_stock(self):
        d = self.delivery()
        before, stock = self.snapshot(), inv.stock_for_item(self.db, self.ctx, self.pan)["total_qty"]
        self.assertEqual((self.expected(), self.cd.summary(self.ctx)["with_courier"]), (10000, 4000))
        r = dc.to_credit(self.db, self.ctx, d["id"], REASON)
        self.assertEqual((r["state_before"], r["drawer"], r["cash_amount"], r["credit_amount"], r["over_limit"]),
                         ("out", "none", 4000, 4000, False))
        self.check_corrected(d["id"], "none")
        after = self.snapshot()
        self.assertEqual(after["cash_movements"], before["cash_movements"])        # no drawer touched
        self.assertEqual(after["stock_movements"], before["stock_movements"])      # no stock movement
        self.assertEqual(after["money_movements"], before["money_movements"])      # no money account touched
        self.assertEqual(inv.stock_for_item(self.db, self.ctx, self.pan)["total_qty"], stock)
        self.assertEqual((self.expected(), self.cd.summary(self.ctx)["with_courier"]), (10000, 0))
        self.assertEqual(self.cd.summary(self.ctx)["credit_total"], 4000)          # the shift now reads it as credit

    def test_delivered_no_drawer(self):
        d = self.delivery()
        self.s.delivery_status(self.ctx, d["id"], "delivered")
        before = self.snapshot()
        r = dc.to_credit(self.db, self.ctx, d["id"], REASON)
        self.assertEqual((r["state_before"], r["drawer"]), ("delivered", "none"))
        self.check_corrected(d["id"], "none")
        self.assertEqual(self.snapshot()["cash_movements"], before["cash_movements"])
        self.assertEqual(self.snapshot()["stock_movements"], before["stock_movements"])
        self.assertEqual(self.expected(), 10000)

    def test_settled_by_mistake_shift_open_cash_is_reversed(self):
        d = self.delivery()
        self.s.delivery_status(self.ctx, d["id"], "settled")
        self.assertEqual(self.expected(), 14000)                    # cash that never came is in the drawer's books
        stock = self.snapshot()["stock_movements"]
        r = dc.to_credit(self.db, self.ctx, d["id"], REASON)
        self.assertEqual((r["state_before"], r["drawer"], r["shift_id"]), ("settled", "reversed", self.open_shift_id()))
        self.check_corrected(d["id"], "reversed")
        self.assertEqual(self.expected(), 10000)                    # back to the truth
        m = [dict(x) for x in self.db.all("SELECT amount, kind, note, shift_id FROM cash_movements WHERE ref_id=?"
                                          " ORDER BY rowid", (d["id"],))]
        self.assertEqual([(x["amount"], x["kind"]) for x in m], [(4000, "sale"), (-4000, "sale")])
        self.assertEqual(m[0]["shift_id"], m[1]["shift_id"])
        self.assertIn(REASON, m[1]["note"])
        self.assertEqual(self.snapshot()["stock_movements"], stock)
        self.assertIn("40.00", self.db.one(
            "SELECT body FROM notifications WHERE kind='delivery_to_credit'")["body"])
        # the shift then closes exact on the real cash
        closed = self.cd.close(self.ctx, 10000, "إغلاق تجربة", float_ack=True)
        self.assertEqual(closed["difference"], 0)
        self.assertEqual(closed["delivery_corrections"], [])

    def close_short(self):
        """The shift that took the wrong cash is closed on the real count: 40.00 short."""
        shift = self.open_shift_id()
        closed = self.cd.close(self.ctx, 10000, "المبلغ لم يصل", float_ack=True)
        self.assertEqual((closed["expected_cash"], closed["difference"]), (14000, -4000))
        return shift

    def test_settled_by_mistake_shift_closed_nothing_in_any_drawer(self):
        d = self.delivery()
        self.s.delivery_status(self.ctx, d["id"], "settled")
        old = self.close_short()
        self.cd.open(self.ctx, 10000)                               # today's shift
        moves = self.snapshot()["cash_movements"]
        r = dc.to_credit(self.db, self.ctx, d["id"], REASON)
        self.assertEqual((r["state_before"], r["drawer"], r["shift_id"]), ("settled", "closed_shift", old))
        self.check_corrected(d["id"], "closed_shift")
        self.assertEqual(self.snapshot()["cash_movements"], moves)  # no drawer row anywhere
        self.assertEqual(self.expected(), 10000)                    # today's drawer is not touched
        row = self.db.one("SELECT expected_cash, counted_cash, difference FROM cash_shifts WHERE id=?", (old,))
        self.assertEqual(tuple(row), (14000, 10000, -4000))         # the closed shift's figures are final
        rep = self.cd.report(self.ctx, old)
        self.assertEqual([(c["sale_id"], c["cash_amount"]) for c in rep["delivery_corrections"]], [(d["id"], 4000)])
        self.assertEqual(self.cd.report(self.ctx, self.open_shift_id())["delivery_corrections"], [])
        hunt = shift_tools.difference_hunt(self.db, self.ctx, old)
        self.assertIn("40.00", hunt["hints"][0])
        self.assertEqual(hunt["delivery_corrections"][0]["sale_id"], d["id"])
        a = self.db.one("SELECT after_json FROM audit_log WHERE action='cash.difference_explained' AND entity_id=?", (old,))
        self.assertIn(REASON, a["after_json"])
        self.assertIn("مغلق", self.db.one("SELECT body FROM notifications WHERE kind='delivery_to_credit'")["body"])

    def test_settled_by_mistake_shift_closed_and_no_shift_open_now(self):
        d = self.delivery()
        self.s.delivery_status(self.ctx, d["id"], "settled")
        old = self.close_short()
        r = dc.to_credit(self.db, self.ctx, d["id"], REASON)        # nothing is written to a drawer, so none is needed
        self.assertEqual((r["drawer"], r["shift_id"]), ("closed_shift", old))
        self.assertEqual(self.s.balance(self.ctx, self.cust), 4000)

    def test_sold_with_no_shift_open_joins_the_open_shift(self):
        self.cd.close(self.ctx, 10000, "إغلاق تجربة", float_ack=True)
        d = self.delivery()                                         # a delivery may be saved with no shift open
        self.assertIsNone(self.db.one("SELECT shift_id FROM sales WHERE id=?", (d["id"],))["shift_id"])
        self.refused("no_open_shift", d["id"])                      # a credit sale in no shift is in no report
        with self.assertRaises(Conflict) as e:                      # shift guard: no shift opens over an unchecked delivery
            self.cd.open(self.ctx, 5000)
        self.assertEqual(e.exception.code, "deliveries_unchecked_open")
        self.s.delivery_status(self.ctx, d["id"], "delivered")      # checked: handed over, its cash still to come
        self.cd.open(self.ctx, 5000)
        dc.to_credit(self.db, self.ctx, d["id"], REASON)
        self.assertEqual(self.db.one("SELECT shift_id FROM sales WHERE id=?", (d["id"],))["shift_id"], self.open_shift_id())
        self.assertEqual((self.expected(), self.cd.summary(self.ctx)["credit_total"]), (5000, 4000))

    def test_cash_rounding_leaves_with_the_cash_credit_is_exact(self):
        with self.db.transaction():                                 # the pharmacy rounds cash to 0.50
            self.db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?, 'invoice_rounding', '50')"
                            " ON CONFLICT(org_id, key) DO UPDATE SET value=excluded.value", (self.ctx.org_id,))
        sid = self.s.create(self.ctx, self.cust)
        d = self.s.add_line(self.ctx, sid, self.pan, units=2)
        self.s.update_line(self.ctx, sid, d["lines"][0]["id"], discount_amount=10)        # 39.90
        d = self.s.set_details(self.ctx, sid, {"kind": "delivery", "delivery": {"phone": "0100"}})
        self.assertEqual(d["total"], 3990)
        r = self.done(d, [{"method": "cash", "amount": 4000}])
        self.assertEqual((r["paid_cash"], r["rounding"], r["delivery"]["cash_due"]), (4000, 10, 4000))
        self.s.delivery_status(self.ctx, sid, "settled")
        self.assertEqual(self.expected(), 14000)
        out = dc.to_credit(self.db, self.ctx, sid, REASON)
        self.assertEqual((out["cash_amount"], out["credit_amount"], out["drawer"]), (4000, 3990, "reversed"))
        self.assertEqual(self.expected(), 10000)                    # the rounded cash is what leaves the drawer
        s = self.s.get(self.ctx, sid)
        self.assertEqual((s["paid_cash"], s["on_credit"], s["rounding"]), (0, 3990, 0))
        self.assertEqual(self.s.balance(self.ctx, self.cust), 3990)

    def test_mixed_card_and_cash_only_the_cash_part_moves(self):
        d = self.delivery(payments=[{"method": "cash", "amount": 1000},
                                    {"method": "card", "amount": 3000, "channel_id": self.visa}])
        r = dc.to_credit(self.db, self.ctx, d["id"], REASON)
        self.assertEqual(r["credit_amount"], 1000)
        s = self.s.get(self.ctx, d["id"])
        self.assertEqual((s["paid_cash"], s["paid_card"], s["on_credit"]), (0, 3000, 1000))
        self.assertEqual(self.s.balance(self.ctx, self.cust), 1000)

    def test_a_return_after_the_correction_goes_back_to_the_account(self):
        d = self.delivery()
        dc.to_credit(self.db, self.ctx, d["id"], REASON)
        self.s.return_items(self.ctx, d["id"], {d["lines"][0]["id"]: 2}, refund_method="credit", reason="مرتجع تجربة")
        self.assertEqual(self.s.balance(self.ctx, self.cust), 0)
        self.assertEqual(self.expected(), 10000)


class TestRefusals(Case):
    def staff(self, role):
        people.add_user(self.db, self.ctx, username=role, full_name=role, password=PW, role_code=role)
        return self.login(role, PW)

    def test_permission_is_the_owners_and_the_managers_only(self):
        self.assertIn(dc.PERMISSION, DEFAULT_ROLES["owner"][1])
        self.assertIn(dc.PERMISSION, DEFAULT_ROLES["manager"][1])
        self.assertNotIn(dc.PERMISSION, DEFAULT_ROLES["pharmacist"][1])
        self.assertNotIn(dc.PERMISSION, DEFAULT_ROLES["assistant"][1])
        d = self.delivery()
        for role in ("assistant", "pharmacist"):
            e = self.refused("approval_required", d["id"], ctx=self.staff(role), exc=Forbidden)
            self.assertEqual(e.details["permission"], dc.PERMISSION)
        dc.to_credit(self.db, self.staff("manager"), d["id"], REASON)
        self.assertEqual(self.s.balance(self.ctx, self.cust), 4000)

    def test_written_reason_is_required(self):
        d = self.delivery()
        for bad in (None, "", "   ", "خطأ", "a b", 12345, ["سبب طويل كفاية"], True):
            self.refused("reason_required", d["id"], reason=bad, exc=ValidationFailed)

    def test_unknown_invoice_and_another_pharmacys_invoice(self):
        self.refused(None, new_id(), exc=NotFound)
        d = self.delivery()
        _, other = self.second_tenant()
        self.refused(None, d["id"], ctx=other, exc=NotFound)

    def test_not_a_delivery(self):
        sid = self.s.create(self.ctx, self.cust)
        d = self.s.add_line(self.ctx, sid, self.pan, units=2)
        self.done(d, [{"method": "cash", "amount": 4000}])
        self.refused("not_delivery", sid)
        self.assertEqual(self.expected(), 14000)                    # a store sale's cash is real cash

    def test_draft_and_voided(self):
        sid = self.s.create(self.ctx, self.cust)
        self.s.add_line(self.ctx, sid, self.pan, units=2)
        self.s.set_details(self.ctx, sid, {"kind": "delivery", "delivery": {"phone": "0100"}})
        self.refused("not_completed", sid)
        d = self.delivery()
        self.s.void(self.ctx, d["id"], "العميل لغى الأوردر")
        self.refused("not_completed", d["id"])

    def test_no_customer(self):
        d = self.delivery(customer=None)
        self.refused("customer_required", d["id"])

    def test_no_cash_part(self):
        d = self.delivery(payments=[{"method": "credit", "amount": 4000}])
        self.refused("no_cash_part", d["id"])
        d = self.delivery(payments=[{"method": "card", "amount": 4000, "channel_id": self.visa}])
        self.refused("no_cash_part", d["id"])

    def test_invoice_with_a_return(self):
        d = self.delivery()
        self.s.delivery_status(self.ctx, d["id"], "settled")
        self.s.return_items(self.ctx, d["id"], {d["lines"][0]["id"]: 1}, refund_method="cash", reason="مرتجع تجربة")
        self.refused("has_return", d["id"])

    def test_twice(self):
        d = self.delivery()
        dc.to_credit(self.db, self.ctx, d["id"], REASON)
        self.refused("already_corrected", d["id"])
        self.assertEqual(self.s.balance(self.ctx, self.cust), 4000)

    def test_over_the_credit_limit_needs_a_confirmation_and_tells_the_owner(self):
        small = self.s.create_customer(self.ctx, name="عميل حد صغير", credit_limit=3000)
        d = self.delivery(customer=small)
        e = self.refused("credit_limit_confirm", d["id"])
        self.assertEqual(e.details, {"balance": 0, "amount": 4000, "limit": 3000})
        for bad in (1, "yes", None):
            self.refused(None, d["id"], exc=ValidationFailed, confirm_over_limit=bad)
        r = dc.to_credit(self.db, self.ctx, d["id"], REASON, confirm_over_limit=True)
        self.assertTrue(r["over_limit"])
        self.assertEqual(self.s.balance(self.ctx, small), 4000)
        self.assertIn("حد الآجل", self.db.one("SELECT body FROM notifications WHERE kind='delivery_to_credit'")["body"])
        self.assertEqual(self.db.one("SELECT over_limit FROM delivery_credit_corrections")["over_limit"], 1)

    def test_amounts_that_do_not_match_the_mistake_change_nothing(self):
        d = self.delivery()
        with self.db.transaction():                                 # a courier amount that disagrees with the invoice
            self.db.execute("UPDATE sale_deliveries SET cash_due=3000 WHERE sale_id=?", (d["id"],))
        self.refused("needs_review", d["id"])
        d2 = self.delivery()
        self.s.delivery_status(self.ctx, d2["id"], "settled")
        with self.db.transaction():                                 # part of the settled cash already taken back
            self.db.execute("INSERT INTO cash_movements (id, org_id, shift_id, amount, kind, ref_id, created_by)"
                            " VALUES (?,?,?,?, 'sale', ?, ?)", (new_id(), self.ctx.org_id, self.open_shift_id(),
                                                                -1000, d2["id"], self.ctx.user_id))
        self.refused("needs_review", d2["id"])

    def test_history_rows_are_append_only(self):
        d = self.delivery()
        dc.to_credit(self.db, self.ctx, d["id"], REASON)
        for sql in ("UPDATE delivery_credit_corrections SET reason='x'", "DELETE FROM delivery_credit_corrections"):
            with self.assertRaises(Exception) as e:
                with self.db.transaction():
                    self.db.execute(sql)
            self.assertIn("append-only", str(e.exception))


class TestMigrationGivesTheManagerThePermission(Case):
    def test_existing_pharmacy_roles(self):
        sql = (Path(__file__).resolve().parent.parent / "app" / "migrations"
               / "0063_delivery_credit_corrections.sql").read_text(encoding="utf-8")
        update = "UPDATE roles" + sql.split("UPDATE roles", 1)[1].rstrip().rstrip(";")
        import json
        with self.db.transaction():                                 # a pharmacy installed before this migration
            for r in self.db.all("SELECT id, permissions FROM roles"):
                self.db.execute("UPDATE roles SET permissions=? WHERE id=?",
                                (json.dumps([p for p in json.loads(r["permissions"]) if p != dc.PERMISSION]), r["id"]))
            self.db.execute(update)
            self.db.execute(update)                                 # twice: never listed twice
        got = {r["code"]: json.loads(r["permissions"]).count(dc.PERMISSION)
               for r in self.db.all("SELECT code, permissions FROM roles WHERE org_id=?", (self.ctx.org_id,))}
        self.assertEqual(got, {"owner": 1, "manager": 1, "pharmacist": 0, "assistant": 0})


class TestHospitalClaim(Case):
    def test_claim_reads_the_corrected_invoice_as_on_the_account(self):
        hosp = new_id()
        with self.db.transaction():
            self.db.execute("INSERT INTO customers (id, org_id, name, credit_limit, notes) VALUES (?,?,?,?,?)",
                            (hosp, self.ctx.org_id, "مستشفى تجربة شبين", 10_000_000, "كود إي ستوك: 50"))
        d = self.delivery(customer=hosp)
        before = hk.claim(self.db, self.ctx, "shibin", today(), today())
        self.assertEqual(before["invoices"], 1)                   # the invoice is in the period's list
        self.assertEqual((before["account"]["debit"], before["account"]["paid_not_on_account"]), (0, 4000))
        # the claim reads the invoice's tender (hikma-claim-payment): paid at the counter means the hospital already
        # paid it, so nothing is claimed for it — the two sides of the account agree at zero, and the invoice is owed
        # only after it is corrected to credit
        self.assertEqual(before["due"], 0)
        self.assertEqual(before["account"]["matched_bp"], 10000)
        dc.to_credit(self.db, self.ctx, d["id"], REASON)
        after = hk.claim(self.db, self.ctx, "shibin", today(), today())
        self.assertEqual((after["account"]["debit"], after["account"]["net"], after["account"]["paid_not_on_account"]),
                         (4000, 4000, 0))
        self.assertEqual(after["account"]["matched_bp"], 10000)
        # the same invoice, now owed by the hospital: it is the claim's to collect
        self.assertEqual((after["invoices"], before["invoices"]), (1, 1))
        self.assertGreater(after["due"], before["due"])


    def test_a_correction_after_the_claim_was_issued_reverses_nothing_until_that_claim_is_regenerated(self):
        """Codex P1 on 807. January left the cash delivery out as paid. It is corrected to credit after January was
        issued, then returned: January never charged it, so nothing comes off this period for it. Once January is
        regenerated - it now charges the invoice - the same return is reversed."""
        import time
        hosp = new_id()
        with self.db.transaction():
            self.db.execute("INSERT INTO customers (id, org_id, name, credit_limit, notes) VALUES (?,?,?,?,?)",
                            (hosp, self.ctx.org_id, "مستشفى تجربة شبين", 10_000_000, "كود إي ستوك: 50"))
        d = self.delivery(customer=hosp)
        with self.db.transaction():
            self.db.execute("UPDATE sales SET completed_at='2026-01-05T10:00:00.000000Z' WHERE id=?", (d["id"],))
        jan = hk.claim(self.db, self.ctx, "shibin", "2026-01-01", "2026-01-31")
        self.assertEqual(jan["due"], 0)                                  # paid at the counter: not in the claim
        saved = hk.issue(self.db, self.ctx, "shibin", "2026-01-01", "2026-01-31", expected=jan["fingerprint"])["saved"]
        time.sleep(0.01)                                                 # the correction is stamped after the issue
        dc.to_credit(self.db, self.ctx, d["id"], REASON)
        self.s.return_items(self.ctx, d["id"], {d["lines"][0]["id"]: 2}, refund_method="credit", reason="مرتجع تجربة")
        now = hk.claim(self.db, self.ctx, "shibin", today(), today())
        self.assertEqual((now["previous_returns"]["due"], now["previous_returns"]["rows"]), (0, []))
        self.assertGreaterEqual(now["due"], 0)                           # and never a negative claim out of it
        time.sleep(0.01)
        again = hk.claim(self.db, self.ctx, "shibin", "2026-01-01", "2026-01-31", regen=saved["id"])
        self.assertGreater(again["due"], 0)                              # January now charges the corrected invoice
        hk.issue(self.db, self.ctx, "shibin", "2026-01-01", "2026-01-31", note="تصحيح طريقة الدفع بعد التسجيل",
                 regen=saved["id"], expected=again["fingerprint"])
        after = hk.claim(self.db, self.ctx, "shibin", today(), today())
        self.assertEqual(after["previous_returns"]["due"], again["due"])  # what January charged comes back off


class TestAPI(APICase):
    def setUp(self):
        super().setUp()
        from datetime import timedelta
        from decimal import Decimal
        from app.sales.cash import CashDrawer
        from app.sales.service import Sales, local_today
        self.sales, self.cd = Sales(self.db), CashDrawer(self.db)
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, self.pan, "B1", (local_today() + timedelta(days=400)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=self.pan, qty_delta=20, batch_id=b,
                              movement_type="purchase", unit_cost=Decimal("15"))
        self.cd.open(self.ctx, 10000)
        self.cust = self.sales.create_customer(self.ctx, name="مستشفى تجربة", credit_limit=1_000_000)
        sid = self.sales.create(self.ctx, self.cust)
        self.sales.add_line(self.ctx, sid, self.pan, units=2)
        d = self.sales.set_details(self.ctx, sid, {"kind": "delivery", "delivery": {"phone": "0100"}})
        f = self.sales.safety_check(self.ctx, sid)
        self.sales.complete(self.ctx, sid, payments=[{"method": "cash", "amount": d["total"]}],
                            safety_decisions={i: "ok" for i in range(len(f))})
        self.sid = sid

    def test_route_corrects_once_and_a_retry_replays(self):
        self.http_login()
        url = f"/api/sales/{self.sid}/delivery/to-credit"
        r = self.c.post(url, json={"reason": "قصير"}, headers=H)
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (422, "reason_required"))
        key = {**H, "Idempotency-Key": "dc-" + new_id()}
        r = self.c.post(url, json={"reason": REASON}, headers=key)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual((r.json()["credit_amount"], r.json()["drawer"]), (4000, "none"))
        again = self.c.post(url, json={"reason": REASON}, headers=key)          # the same click, sent again
        self.assertEqual((again.status_code, again.json()["credit_amount"]), (200, 4000))
        self.assertEqual(self.sales.balance(self.ctx, self.cust), 4000)         # on the account once
        fresh = self.c.post(url, json={"reason": REASON}, headers={**H, "Idempotency-Key": "dc-" + new_id()})
        self.assertEqual((fresh.status_code, fresh.json()["error"]["code"]), (409, "already_corrected"))
        page = self.c.get(f"/api/sales/{self.sid}").json()
        self.assertEqual((page["paid_cash"], page["on_credit"], page["payment_correction"]["reason"]), (0, 4000, REASON))

    def test_route_refuses_a_seller(self):
        people.add_user(self.db, self.ctx, username="asst", full_name="A", password=PW, role_code="assistant")
        self.http_login("asst", PW)
        r = self.c.post(f"/api/sales/{self.sid}/delivery/to-credit", json={"reason": REASON}, headers=H)
        self.assertEqual(r.status_code, 403, r.text)
        self.assertEqual(self.sales.balance(self.ctx, self.cust), 0)
