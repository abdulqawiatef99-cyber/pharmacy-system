"""تغيير طريقة دفع فاتورة قبل قفل الشيفت (قرار المالك 05/12/2026، المواصفة `docs/specs`):
صلاحية مستقلة، لحد قفل الشيفت وبعده أبدًا، نفس الإجمالي، سبب مكتوب، قيد عكسي + قيد جديد من غير تعديل صف قديم،
وسجل تدقيق. الآجل وجلسات الـPIN مقفولين في البناء ده. بيانات تجريبية بس."""
import json
import re
from pathlib import Path

from app.core import people
from app.core.errors import Conflict, Forbidden, ValidationFailed
from app.core.permissions import DEFAULT_ROLES, PERMISSIONS, PIN_SESSION_PERMISSIONS
from app.finance import money
from app.sales import attachments, refunds, rounding
from app.sales.service import PAYMENT_CHANGE_CREDIT
from tests.test_api import H
from tests.test_cashier_v2 import V2
from tests.test_owner_plan_priority_1_2 import PNG, PlanCase

PW = "Staff-Pass-2026"
WHY = "العميل دفع بطاقة مش نقدي"


class ChangeCase(V2):
    """A cashier's drawer (100.00 float), one card machine and one wallet, both routed to real accounts."""

    def setUp(self):
        super().setUp()
        self.bank = money.create_account(self.db, self.ctx, "إنستاباي", "bank")["id"]
        self.wallet = money.create_account(self.db, self.ctx, "فودافون كاش", "wallet")["id"]
        money.set_route(self.db, self.ctx, "card", self.visa, self.bank)
        money.set_route(self.db, self.ctx, "transfer", self.insta, self.wallet)
        # صنف بـ40.25 (وحدة واحدة) لاختبار التقريب: نص جنيه بيخلّي النقدي المطلوب 40.50
        from datetime import date, timedelta
        from decimal import Decimal
        from app.catalog import service as cat
        from app.inventory import service as inv
        self.odd = cat.create_item(self.db, self.ctx, {"name_en": "Odd 40.25", "pack_size": 1,
                                                      "public_price": 4025})
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, self.odd, "ODD-1",
                                        (date.today() + timedelta(days=400)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=self.odd, qty_delta=10, batch_id=b,
                              movement_type="purchase", unit_cost=Decimal("10"))

    def bal(self, account_id):
        return money.balance(self.db, self.ctx.org_id, account_id)

    def sell(self, payments=None, ctx=None):
        d = self.draft(ctx)
        return self.done(d, payments or [{"method": "cash", "amount": 4000}], ctx)

    def drawer_rows(self, sid):
        return [(r["kind"], r["amount"]) for r in self.db.all(
            "SELECT kind, amount FROM cash_movements WHERE ref_id=? ORDER BY rowid", (sid,))]

    def audit(self, sid):
        row = self.db.one("SELECT before_json, after_json FROM audit_log WHERE action='sale.payment_changed'"
                          " AND entity_id=?", (sid,))
        return (json.loads(row["before_json"]), json.loads(row["after_json"])) if row else (None, None)


class TestRefusals(ChangeCase):
    def test_after_the_shift_is_closed_it_is_refused_and_writes_nothing(self):
        """البند 9.1: ممنوع بعد القفل — ولا قيد ولا تدقيق ولا صف دفع جديد."""
        sid = self.sell()["id"]
        self.cd.close(self.ctx, 14000)                       # العد 140.00، الفكة 100.00 تفضل
        def counts():
            return tuple(self.db.one(f"SELECT count(*) c FROM {t}")["c"]
                         for t in ("cash_movements", "money_movements", "sale_payments", "audit_log",
                                   "sale_payment_changes"))
        before = counts()
        with self.assertRaises(Conflict) as e:
            self.s.change_payment(self.ctx, sid, [{"method": "card", "amount": 4000, "channel_id": self.visa}], WHY)
        self.assertEqual(e.exception.code, "shift_closed")
        self.assertEqual(counts(), before)
        self.assertEqual(self.s.get(self.ctx, sid)["can_change_payment"], False)

    def test_a_returned_or_voided_invoice_is_refused(self):
        """البند 9.9: فاتورة عليها مرتجع أو ملغاة."""
        done = self.sell()
        line = done["lines"][0]["id"]
        self.s.return_items(self.ctx, done["id"], {line: 1}, refund_method="cash", reason="مرتجع تجربة")
        with self.assertRaises(Conflict) as e:
            self.s.change_payment(self.ctx, done["id"], [{"method": "card", "amount": 4000, "channel_id": self.visa}], WHY)
        self.assertEqual(e.exception.code, "shift_closed")
        voided = self.sell()["id"]
        self.s.void(self.ctx, voided, "خطأ في الفاتورة")
        with self.assertRaises(Conflict) as e:
            self.s.change_payment(self.ctx, voided, [{"method": "card", "amount": 4000, "channel_id": self.visa}], WHY)
        self.assertEqual(e.exception.code, "shift_closed")

    def test_reason_total_rounding_and_the_same_payments(self):
        """البند 9.6: السبب أقل من 5 حروف، نفس الطرق، مجموع مختلف، وتقريب غلط."""
        done = self.sell()
        sid = done["id"]
        with self.assertRaises(ValidationFailed) as e:
            self.s.change_payment(self.ctx, sid, [{"method": "card", "amount": 4000, "channel_id": self.visa}], "خطأ")
        self.assertEqual(e.exception.code, "reason_required")
        with self.assertRaises(ValidationFailed) as e:        # مجموع مختلف
            self.s.change_payment(self.ctx, sid, [{"method": "cash", "amount": 3000}], WHY)
        self.assertEqual(e.exception.code, "payment_mismatch")
        same = self.s.change_payment(self.ctx, sid, [{"method": "cash", "amount": 4000}], WHY)
        self.assertTrue(same["no_change"])
        self.assertIsNone(same["change"])
        self.assertEqual(self.drawer_rows(sid), [("sale", 4000)])
        # تقريب غلط: فاتورة 40.25 وتقريب النصف جنيه بيخلّي النقدي المطلوب 40.50
        rounding.set_step(self.db, self.ctx, 50)
        odd_draft = self.s.add_line(self.ctx, self.s.create(self.ctx), self.odd, units=1)
        odd = self.done(odd_draft, [{"method": "card", "amount": 4025, "channel_id": self.visa}])
        with self.assertRaises(ValidationFailed) as e:
            self.s.change_payment(self.ctx, odd["id"], [{"method": "cash", "amount": 4025}], WHY)
        self.assertEqual((e.exception.code, e.exception.details["cash_required"]), ("payment_mismatch", 4050))
        fixed = self.s.change_payment(self.ctx, odd["id"], [{"method": "cash", "amount": 4050}], WHY)
        self.assertEqual((fixed["paid_cash"], fixed["rounding"], fixed["total"]), (4050, 25, 4025))

    def test_credit_is_out_of_scope_on_both_sides(self):
        """البند 9.7 (المفتاح مقفول): أي ذكر للآجل يترفض."""
        self.assertFalse(PAYMENT_CHANGE_CREDIT)
        cust = self.s.create_customer(self.ctx, name="عميل تجربة", credit_limit=100000)
        credit = self.done(self.s.add_line(self.ctx, self.s.create(self.ctx, cust), self.pan, units=2),
                           [{"method": "credit", "amount": 4000}])
        with self.assertRaises(Conflict) as e:
            self.s.change_payment(self.ctx, credit["id"], [{"method": "cash", "amount": 4000}], WHY)
        self.assertEqual(e.exception.code, "credit_not_supported")
        cash = self.sell()["id"]
        with self.assertRaises(Conflict) as e:
            self.s.change_payment(self.ctx, cash, [{"method": "credit", "amount": 4000}], WHY)
        self.assertEqual(e.exception.code, "credit_not_supported")

    def test_a_transfer_with_a_proof_is_refused(self):
        """البند 9.4: تحويل عليه صورة → transfer_proof_attached."""
        done = self.sell([{"method": "transfer", "amount": 4000, "channel_id": self.insta}])
        attachments.attach(self.db, self.tmp / "up", self.ctx, done["id"], PNG, "transfer.png")
        with self.assertRaises(Conflict) as e:
            self.s.change_payment(self.ctx, done["id"], [{"method": "cash", "amount": 4000}], WHY)
        self.assertEqual(e.exception.code, "transfer_proof_attached")


class TestEntries(ChangeCase):
    def test_cash_to_card_two_drawer_entries_and_the_card_account(self):
        """البند 9.2: قيدين درج (−القديم، ولا موجب)، حساب البطاقة +، المتوقع نقص، الإجمالي ثابت، التدقيق."""
        done = self.sell()
        sid = done["id"]
        before = self.cd.summary(self.ctx)["expected_cash"]
        out = self.s.change_payment(self.ctx, sid, [{"method": "card", "amount": 4000, "channel_id": self.visa}], WHY)
        self.assertEqual(self.drawer_rows(sid), [("sale", 4000), ("payment_change", -4000)])
        self.assertEqual(self.cd.summary(self.ctx)["expected_cash"], before - 4000)
        self.assertEqual(self.bal(self.bank), 4000)
        self.assertEqual((out["paid_cash"], out["paid_card"], out["total"]), (0, 4000, 4000))
        self.assertEqual(out["payments"], [{"method": "card", "amount": 4000, "channel": "جهاز البطاقات"}])
        before_json, after_json = self.audit(sid)
        self.assertEqual(before_json["payments"][0]["method"], "cash")
        self.assertEqual(after_json["payments"][0]["method"], "card")
        self.assertEqual(after_json["reason"], WHY)
        self.assertEqual(after_json["paid_cash"], 0)
        self.assertEqual(len(out["payment_changes"]), 1)
        self.assertEqual(out["payment_changes"][0]["reason"], WHY)

    def test_card_to_cash_reverses_on_the_account_the_money_really_reached(self):
        """البند 9.3: التوجيه اتغيّر بعد البيع — العكس على الحساب الأصلي، والدرج زاد."""
        done = self.sell([{"method": "card", "amount": 4000, "channel_id": self.visa}])
        self.assertEqual(self.bal(self.bank), 4000)
        other = money.create_account(self.db, self.ctx, "بنك تاني", "bank")["id"]
        money.set_route(self.db, self.ctx, "card", self.visa, other)          # الجهاز اتحوّل بعد البيع
        before = self.cd.summary(self.ctx)["expected_cash"]
        self.s.change_payment(self.ctx, done["id"], [{"method": "cash", "amount": 4000}], WHY)
        self.assertEqual(self.bal(self.bank), 0)          # اتعكس من الأصلي
        self.assertEqual(self.bal(other), 0)              # مش من التوجيه الحالي
        self.assertEqual(self.cd.summary(self.ctx)["expected_cash"], before + 4000)
        self.assertEqual(self.drawer_rows(done["id"]), [("payment_change", 4000)])

    def test_transfer_to_cash_and_cash_to_transfer(self):
        """البند 9.4: التحويل ↔ النقدي على الحساب الصح."""
        done = self.sell([{"method": "transfer", "amount": 4000, "channel_id": self.insta}])
        self.assertEqual(self.bal(self.wallet), 4000)
        self.s.change_payment(self.ctx, done["id"], [{"method": "cash", "amount": 4000}], WHY)
        self.assertEqual(self.bal(self.wallet), 0)
        self.assertEqual(self.cd.summary(self.ctx)["expected_cash"], 14000)
        back = self.sell()
        self.s.change_payment(self.ctx, back["id"], [{"method": "transfer", "amount": 4000, "channel_id": self.insta}], WHY)
        self.assertEqual(self.bal(self.wallet), 4000)
        self.assertEqual(self.cd.summary(self.ctx)["expected_cash"], 14000)   # البيع التاني نقدي ثم اتحوّل
        self.assertEqual(self.s.get(self.ctx, back["id"])["paid_transfer"], 4000)

    def test_void_and_partial_return_after_the_change_use_the_new_way(self):
        """البند 9.10: إلغاء بعد التغيير بيرجّع الصافي الصح (لا ازدواج)، والمرتجع الجزئي بالطريقة الجديدة."""
        done = self.sell()
        sid = done["id"]
        self.s.change_payment(self.ctx, sid, [{"method": "card", "amount": 4000, "channel_id": self.visa}], WHY)
        self.s.void(self.ctx, sid, "خطأ في الفاتورة")
        self.assertEqual(self.cd.summary(self.ctx)["expected_cash"], 10000)   # النقدي رجع بالتغيير، مش مرتين
        self.assertEqual(self.bal(self.bank), 0)                              # البطاقة رجعت مرة واحدة
        keep = self.sell()
        self.s.change_payment(self.ctx, keep["id"], [{"method": "card", "amount": 4000, "channel_id": self.visa}], WHY)
        line = self.s.get(self.ctx, keep["id"])["lines"][0]["id"]
        r = self.s.return_items(self.ctx, keep["id"], {line: 1}, refund_method="card", reason="مرتجع تجربة")
        self.assertEqual(r["refund"], 2000)
        self.assertEqual(self.bal(self.bank), 2000)                           # رجع على البطاقة الجديدة
        self.assertEqual(self.cd.summary(self.ctx)["expected_cash"], 10000)

    def test_delivery_before_and_after_handover(self):
        """البند 9.8: توصيل لسه ما اتسلّمش — cash_due بيتحدّث ومفيش قيد درج؛ وبعد التسليم على الجديد."""
        d = self.s.add_line(self.ctx, self.s.create(self.ctx), self.pan, units=2)
        d = self.s.set_details(self.ctx, d["id"], {"kind": "delivery", "delivery": {"address": "شارع تجربة",
                                                                                  "phone": "0100", "fee": 1000}})
        done = self.done(d, [{"method": "cash", "amount": 5000}])
        sid = done["id"]
        self.assertEqual(done["delivery"]["cash_due"], 5000)
        self.assertEqual(self.drawer_rows(sid), [])
        out = self.s.change_payment(self.ctx, sid, [{"method": "card", "amount": 5000, "channel_id": self.visa}], WHY)
        self.assertEqual(out["delivery"]["cash_due"], 0)
        self.assertEqual(self.drawer_rows(sid), [])
        self.assertEqual(self.bal(self.bank), 5000)
        self.assertEqual(self.cd.summary(self.ctx)["expected_cash"], 10000)   # الدرج ما اتلمسش
        self.s.delivery_status(self.ctx, sid, "delivered")
        self.s.delivery_status(self.ctx, sid, "settled")                      # ما فيش نقدي يتسلّم
        self.assertEqual(self.cd.summary(self.ctx)["expected_cash"], 10000)

    def test_delivery_whose_cash_shift_is_closed_is_refused(self):
        """البند 9.8: توصيل متسلّم في شيفت اتقفل — ممنوع حتى لو فيه شيفت تاني مفتوح."""
        d = self.s.add_line(self.ctx, self.s.create(self.ctx), self.pan, units=2)
        d = self.s.set_details(self.ctx, d["id"], {"kind": "delivery", "delivery": {"phone": "0100", "fee": 1000}})
        sid = self.done(d, [{"method": "cash", "amount": 5000}])["id"]
        self.s.delivery_status(self.ctx, sid, "delivered")
        self.s.delivery_status(self.ctx, sid, "settled")            # الكاش دخل الدرج في الشيفت ده
        self.cd.close(self.ctx, 15000)
        self.cd.open(self.ctx, 10000)                               # شيفت جديد مفتوح
        with self.assertRaises(Conflict) as e:
            self.s.change_payment(self.ctx, sid, [{"method": "card", "amount": 5000, "channel_id": self.visa}], WHY)
        self.assertEqual(e.exception.code, "shift_closed")
        self.assertEqual(self.bal(self.bank), 0)

    def test_shift_report_keeps_the_totals_and_ignores_the_superseded_rows(self):
        """البند 9.11: تقرير الشيفت صح بعد التغيير، والصفوف القديمة ما بتتحسبش في أي قارئ."""
        done = self.sell([{"method": "card", "amount": 4000, "channel_id": self.visa}])
        sid = done["id"]
        self.s.change_payment(self.ctx, sid, [{"method": "transfer", "amount": 4000, "channel_id": self.insta}], WHY)
        sm = self.cd.summary(self.ctx)
        self.assertEqual((sm["card_total"], sm["transfer_total"], sm["expected_cash"]), (0, 4000, 10000))
        self.assertEqual({(c["method"], c["channel"]): c["amount"] for c in sm["by_channel"]},
                         {("transfer", "إنستاباي"): 4000})
        rep = self.cd.report(self.ctx, sm["id"])
        self.assertEqual((rep["sales_total"], rep["sales_count"]), (4000, 1))
        sale = dict(self.db.one("SELECT * FROM sales WHERE id=?", (sid,)))
        # كل قارئ في القائمة بيشوف الدفعة الحيّة بس
        self.assertEqual([p["method"] for p in self.s.get(self.ctx, sid)["payments"]], ["transfer"])
        caps = dict(refunds.original_capacity(self.db, self.ctx, sale, 0, rules=refunds.rule_settings(self.db, self.ctx.org_id)))
        # المحفظة بقت الطريقة الحيّة، بس صورة التحويل ما اتأكدتش فمفيش مبلغ يرجع منها لسه
        self.assertEqual(caps, {("transfer", self.insta): 0, ("cash", None): 0, ("credit", None): 0})
        self.assertFalse(refunds.has_multiple_tenders(self.db, self.ctx.org_id, sale))
        self.assertEqual(attachments.transfer_state(self.db, self.ctx.org_id, sid, 4000)["fresh_total"], 4000)
        self.assertEqual(money.legacy_wallet_refund_reserve(self.db, self.ctx, sid), ({}, 0, 0))
        self.assertEqual(self.db.all("SELECT 1 FROM sale_payments WHERE org_id=? AND sale_id=?"
                                     " AND superseded_by IS NULL AND method='card'", (self.ctx.org_id, sid)), [])

    def test_every_reader_of_sale_payments_skips_the_superseded_rows(self):
        """حارس: أي SELECT على sale_payments في الملفات دي لازم يستثني الصفوف المعوّضة."""
        root = Path(__file__).resolve().parent.parent
        for name in ("app/sales/cash.py", "app/sales/service.py", "app/sales/refunds.py", "app/sales/attachments.py",
                     "app/finance/money.py", "app/core/device_settings.py"):
            src = (root / name).read_text(encoding="utf-8")
            for m in re.finditer(r"FROM sale_payments", src):
                window = src[m.start():m.start() + 320]
                self.assertIn("superseded_by", window, f"{name}: قارئ للمدفوعات ما بيستثنيش المعوّض")


class TestPermission(ChangeCase):
    def test_the_permission_is_its_own_and_not_in_the_default_roles(self):
        """البند 9.5 (جزء 1): صلاحية مستقلة، مش في أي دور افتراضي غير المالك، ومش في جلسة PIN."""
        self.assertIn("sales.change_payment", PERMISSIONS)
        self.assertNotIn("sales.change_payment", PIN_SESSION_PERMISSIONS)
        for code in ("manager", "pharmacist", "assistant"):
            self.assertNotIn("sales.change_payment", DEFAULT_ROLES[code][1])
        self.assertIn("sales.change_payment", DEFAULT_ROLES["owner"][1])

    def test_without_the_permission_it_needs_an_approver_and_records_who_approved(self):
        """البند 9.5 (جزء 2): 403 approval_required، وموافقة معتمد عنده الصلاحية بتنفّذ وبتتكتب approved_by."""
        from dataclasses import replace
        people.add_user(self.db, self.ctx, username="asst2", full_name="موظف", password=PW, role_code="assistant")
        actx = self.login("asst2", PW)
        self.assertFalse(actx.can("sales.change_payment"))
        done = self.sell(ctx=actx)                      # فاتورة باعها هو: الموظف ما بيفتحش فواتير غيره
        with self.assertRaises(Forbidden) as e:
            self.s.change_payment(actx, done["id"], [{"method": "card", "amount": 4000, "channel_id": self.visa}], WHY)
        self.assertEqual(e.exception.code, "approval_required")
        boss = replace(actx, approver_id=self.ctx.user_id,
                       approver_permissions=frozenset({"sales.change_payment"}))
        self.s.change_payment(boss, done["id"], [{"method": "card", "amount": 4000, "channel_id": self.visa}], WHY)
        _, after_json = self.audit(done["id"])
        self.assertEqual(after_json["approved_by"], self.ctx.user_id)
        self.assertEqual(self.db.one("SELECT approver_id FROM sale_payment_changes WHERE sale_id=?",
                                     (done["id"],))["approver_id"], self.ctx.user_id)

    def test_opened_for_one_employee_it_works_for_him(self):
        """البند 9.5 (جزء 3): المالك بيفتحها لموظف فبتشتغل له هو بس."""
        uid = people.add_user(self.db, self.ctx, username="asst3", full_name="موظف تاني", password=PW,
                              role_code="assistant")
        actx = self.login("asst3", PW)
        people.set_exception(self.db, self.ctx, uid, "sales.change_payment", "grant")
        actx = self.login("asst3", PW)
        self.assertTrue(actx.can("sales.change_payment"))
        done = self.sell(ctx=actx)
        out = self.s.change_payment(actx, done["id"], [{"method": "card", "amount": 4000, "channel_id": self.visa}], WHY)
        self.assertEqual(out["paid_card"], 4000)


class TestChangeAPI(PlanCase):
    def test_the_endpoint_previews_then_changes_once_per_key(self):
        """البند 9.12: معاينة من غير كتابة، وتكرار نفس الـIdempotency-Key = تنفيذ واحد."""
        self.call("POST", "/api/cash/open", 201, json={"opening_cash": 10000})
        sid = self.sell(self.pan, [{"method": "cash", "amount": 4000}], units=2)["id"]
        card = self.channel("card")
        preview = self.call("POST", f"/api/sales/{sid}/payment-change", json={
            "payments": [{"method": "card", "amount": 4000, "channel_id": card}], "preview": True})
        self.assertTrue(preview["preview"])
        self.assertEqual((preview["drawer_delta"], preview["card_delta"]), (-4000, 4000))
        self.assertEqual(self.db.all("SELECT 1 FROM sale_payment_changes WHERE sale_id=?", (sid,)), [])
        body = {"payments": [{"method": "card", "amount": 4000, "channel_id": card}], "reason": WHY}
        key = {"Idempotency-Key": "pc-one"}
        first = self.call("POST", f"/api/sales/{sid}/payment-change", json=body, headers=key)
        second = self.call("POST", f"/api/sales/{sid}/payment-change", json=body, headers=key)
        self.assertEqual(first["paid_card"], 4000)
        self.assertEqual(second["paid_card"], 4000)
        self.assertEqual(len(self.db.all("SELECT 1 FROM sale_payment_changes WHERE sale_id=?", (sid,))), 1)
        self.assertEqual(len(self.db.all("SELECT 1 FROM cash_movements WHERE ref_id=? AND kind='payment_change'",
                                         (sid,))), 1)
        self.assertEqual(self.call("GET", f"/api/sales/{sid}")["can_change_payment"], True)

    def test_the_button_is_gone_once_the_shift_is_closed(self):
        self.call("POST", "/api/cash/open", 201, json={"opening_cash": 10000})
        sid = self.sell(self.pan, [{"method": "cash", "amount": 4000}], units=2)["id"]
        self.call("POST", "/api/cash/close", json={"counted_cash": 14000, "float_left": 10000})
        self.assertEqual(self.call("GET", f"/api/sales/{sid}")["can_change_payment"], False)
        r = self.c.post(f"/api/sales/{sid}/payment-change", headers={**H, "Idempotency-Key": "pc-closed"},
                        json={"payments": [{"method": "card", "amount": 4000, "channel_id": self.channel("card")}],
                              "reason": WHY})
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (409, "shift_closed"))


class TestScreen(ChangeCase):
    def test_the_button_the_preview_and_the_reason_are_on_the_screen(self):
        """البند 8: الزرار مقفول على can_change_payment، ولوحة فيها السبب الإجباري والمعاينة والتأكيد."""
        js = Path("app/web/app.js").read_text(encoding="utf-8")
        self.assertIn('${s.can_change_payment ? `<div class="panel mt" id="pcBox">', js)
        self.assertIn('id="pcPrev">معاينة', js)
        self.assertIn('id="pcGo">تأكيد التغيير', js)
        self.assertIn('id="pcWhy"', js)                       # the reason is typed, never assumed
        self.assertIn("الإجمالي ثابت", js)                    # the total does not move
        self.assertIn('"الدرج", "هيزيد", "هيقل"', js)          # «الدرج هيقل N ج»
        self.assertIn('"البطاقة", "هتزيد", "هتقل"', js)        # «البطاقة هتزيد N ج»
        self.assertIn("تعديلات الدفع", js)                     # the history under the items
        # a double press replays the change instead of posting it twice; a preview is never replayed
        self.assertIn("/^\\/api\\/sales\\/[^/]+\\/payment-change$/]", js)
        self.assertIn('!/"preview"\\s*:\\s*true/.test', js)
        # the same button in the deliveries list, only where the server says it would be accepted
        self.assertIn('${d.can_change_payment ? `<a class="btn small secondary" href="#/sales/${esc(d.sale_id)}">تغيير طريقة الدفع</a>` : ""}', js)


class TestMigration(ChangeCase):
    def test_the_rebuilt_table_keeps_its_triggers_and_its_rows(self):
        """البند 9.13: بعد إعادة بناء cash_movements — مفيش تعديل ولا حذف، والبيانات القديمة سليمة."""
        import sqlite3
        sid = self.sell()["id"]
        conn = sqlite3.connect(self.db.path)
        try:
            names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
            self.assertIn("cash_movements_no_update", names)
            self.assertIn("cash_movements_no_delete", names)
            n = conn.execute("SELECT count(*) FROM cash_movements").fetchone()[0]
            self.assertGreater(n, 0)
            with self.assertRaises(sqlite3.DatabaseError):
                conn.execute("UPDATE cash_movements SET amount=amount WHERE rowid=(SELECT min(rowid) FROM cash_movements)")
            conn.rollback()
            with self.assertRaises(sqlite3.DatabaseError):
                conn.execute("DELETE FROM cash_movements WHERE rowid=(SELECT min(rowid) FROM cash_movements)")
            conn.rollback()
            self.assertEqual(conn.execute("SELECT count(*) FROM cash_movements").fetchone()[0], n)
            # النوع الجديد مسموح في الـCHECK، والقديم زي ما هو
            conn.execute("INSERT INTO cash_movements (id, org_id, shift_id, amount, kind, created_by) VALUES"
                         " ('m-1', ?, (SELECT shift_id FROM cash_movements LIMIT 1), 1, 'payment_change', 'x')",
                         (self.ctx.org_id,))
            conn.commit()
            self.assertEqual(conn.execute("SELECT count(*) FROM cash_movements").fetchone()[0], n + 1)
        finally:
            conn.close()
