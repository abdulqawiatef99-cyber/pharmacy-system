"""حارس الشيفت: لا فتح ولا إغلاق قبل تشيك واستلام فواتير التوصيل — طلب المالك 10/12/2026.

Owner 10/12/2026: «المفروض منقدرش نعمل تقفيل او فتح شيفت غير لما نعمل تشيك و استلام على فواتير التوصيل».
The three decisions he left to the 30-minute rule are the shape of this guard:
1. «التشيك» is the existing «تم التسليم» button (out -> delivered): no new column, no migration.
2. A delivery paid by card or wallet (cash_due 0) never blocks the close: only the courier's cash does.
3. The owner or a manager may still close over it with his PIN, a written reason (3 characters at least), an
   audit row and a notice to the owner; otherwise yesterday's delivered invoice would shut the drawer for good.

Why the open guard is not the close guard: taking the courier's money needs an open shift
(delivery_status -> require_open_shift), so an open that waits for the cash would lock the drawer — nothing
opens, so nothing can be settled. «out» is cleared with no shift at all («تم التسليم» or «العميل لغى الأوردر»),
so the open waits for the check, never for the money.

Synthetic data only.
"""
import ast
import json
import re
from pathlib import Path

from app.core import accounts, notify, people
from app.core.errors import Conflict
from app.core.messages import MESSAGES, msg, translate
from app.db import new_id
from tests.test_cashier_v2 import V2

ROOT = Path(__file__).resolve().parents[1]
PW = "Staff-Pass-2026"
MANAGER_PIN = "2468"


class Guard(V2):
    """A shift is open (V2), so every test starts where the cashier is when he counts the drawer."""

    def delivery(self, *, card=False, cash=5000):
        """A delivery invoice of 40.00 goods + 10.00 delivery: the courier holds 50.00 in cash, or nothing at
        all when it is paid by card. It completes as «out» and no money moves into the drawer."""
        sid = self.s.create(self.ctx)
        self.s.add_line(self.ctx, sid, self.pan, units=2)
        d = self.s.set_details(self.ctx, sid, {"kind": "delivery",
                                              "delivery": {"address": "شارع الجلاء", "phone": "0100", "fee": 1000}})
        payments = ([{"method": "card", "amount": 5000, "channel_id": self.visa}] if card
                    else [{"method": "cash", "amount": cash}])
        return self.done(d, payments)

    def expected(self, ctx=None):
        return self.cd.summary(ctx or self.ctx)["expected_cash"]

    def close_shift(self, ctx=None, *, counted=None, note="فكة", **kw):
        ctx = ctx or self.ctx
        return self.cd.close(ctx, self.expected(self.ctx) if counted is None else counted, note=note,
                             float_ack=True, shift_id=self.open_shift_id(), **kw)

    def shift_status(self):
        return self.db.one("SELECT status FROM cash_shifts WHERE id=?", (self.open_shift_id(),))["status"]

    def written(self):
        """Everything a close writes, as one comparable tuple: the drawer movements, the treasury movements, the
        audit trail, the notices, the treasury balances and the shift row itself."""
        return (self.db.one("SELECT count(*) c FROM cash_movements")["c"],
                self.db.one("SELECT count(*) c FROM money_movements")["c"],
                self.db.one("SELECT count(*) c FROM audit_log")["c"],
                self.db.one("SELECT count(*) c FROM notifications")["c"],
                self.db.one("SELECT coalesce(sum(amount),0) t FROM money_movements WHERE org_id=?",
                            (self.ctx.org_id,))["t"],
                tuple(self.db.one("SELECT status, expected_cash, counted_cash, closed_at FROM cash_shifts"
                                  " WHERE id=?", (self.open_shift_id(),))))


class TestClose(Guard):
    """١) التقفيل: نقدية المندوب تمنع، والفاتورة اللي وصلت فلوسها تسمح."""

    def test_close_refused_while_the_courier_holds_cash(self):
        self.delivery()
        with self.assertRaises(Conflict) as e:
            self.close_shift()
        self.assertEqual(e.exception.code, "deliveries_unsettled")
        self.assertEqual(self.shift_status(), "open")

    def test_the_refusal_writes_nothing(self):
        self.delivery()
        before = self.written()
        with self.assertRaises(Conflict):
            self.close_shift()
        self.assertEqual(self.written(), before)      # no status, no movement, no audit, no transfer, no notice

    def test_close_goes_through_after_the_money_is_handed_in(self):
        d = self.delivery()
        with self.assertRaises(Conflict):               # the control: the same invoice blocks until it is handed in
            self.close_shift()
        self.s.delivery_status(self.ctx, d["id"], "delivered")
        self.s.delivery_status(self.ctx, d["id"], "settled")
        r = self.close_shift()
        self.assertEqual(r["status"], "closed")
        self.assertEqual(r["expected_cash"], 15000)    # the 50.00 the courier handed in reached the drawer

    def test_close_refused_when_delivered_but_the_money_never_came(self):
        d = self.delivery()
        self.s.delivery_status(self.ctx, d["id"], "delivered")
        with self.assertRaises(Conflict) as e:
            self.close_shift()
        self.assertEqual(e.exception.code, "deliveries_unsettled")
        self.assertEqual(self.shift_status(), "open")

    def test_a_cashless_delivery_on_the_road_does_not_block_the_close(self):
        card = self.delivery(card=True)
        cash = self.delivery()
        with self.assertRaises(Conflict) as e:          # the control: the cash one blocks, and only it is counted
            self.close_shift()
        self.assertEqual(e.exception.details["count"], 1)
        self.s.delivery_status(self.ctx, cash["id"], "delivered")
        self.s.delivery_status(self.ctx, cash["id"], "settled")
        r = self.close_shift()
        self.assertEqual(r["status"], "closed")
        self.assertEqual([x["sale_id"] for x in self.s.open_deliveries(self.ctx)], [card["id"]])

    def test_a_settled_or_cancelled_delivery_does_not_block(self):
        settled = self.delivery()
        cancelled = self.delivery()
        with self.assertRaises(Conflict) as e:          # the control: both are counted while they are open
            self.close_shift()
        self.assertEqual(e.exception.details["count"], 2)
        self.s.delivery_status(self.ctx, settled["id"], "delivered")
        self.s.delivery_status(self.ctx, settled["id"], "settled")
        self.s.void(self.ctx, cancelled["id"], "العميل لغى الأوردر")
        r = self.close_shift()
        self.assertEqual(r["status"], "closed")

    def test_another_branch_delivery_does_not_block(self):
        other = new_id()
        with self.db.transaction():
            self.db.execute("INSERT INTO branches (id, org_id, name) VALUES (?,?,?)",
                            (other, self.ctx.org_id, "فرع تاني"))
        d = self.delivery()
        with self.assertRaises(Conflict):               # the control: it blocks while it is this branch's
            self.close_shift()
        with self.db.transaction():     # the invoice belongs to the other branch: not this drawer's money
            self.db.execute("UPDATE sales SET branch_id=? WHERE id=?", (other, d["id"]))
        r = self.close_shift()
        self.assertEqual(r["status"], "closed")

    def test_the_refusal_is_the_catalog_sentence(self):
        self.delivery()
        with self.assertRaises(Conflict) as e:
            self.close_shift()
        self.assertEqual(e.exception.code, "deliveries_unsettled")
        self.assertEqual(str(e.exception), msg("cash.deliveries_unsettled", count=1, amount="50.00"))
        self.assertEqual(str(e.exception), MESSAGES["cash.deliveries_unsettled"]["ar"].format(count=1, amount="50.00"))
        self.assertIn("وصل المبلغ إلى الخزينة", str(e.exception))
        self.assertIn("شاشة «الشيفت»", str(e.exception))

    def test_the_blind_cashier_is_refused_without_the_amount(self):
        people.add_user(self.db, self.ctx, username="asst", full_name="A", password=PW, role_code="assistant")
        cashier = self.login("asst", PW)
        self.assertFalse(cashier.can("cash.see_expected"))
        counted = self.expected()
        self.delivery()
        with self.assertRaises(Conflict) as e:
            self.close_shift(cashier, counted=counted)
        self.assertEqual(e.exception.code, "deliveries_unsettled")
        self.assertEqual(str(e.exception), msg("cash.deliveries_unsettled_blind", count=1))
        self.assertNotIn("50.00", str(e.exception))                       # never the drawer's figure
        self.assertIsNone(e.exception.details["amount"])                  # nor in the refusal's details (v3)
        self.assertIn("وصل المبلغ إلى الخزينة", str(e.exception))
        self.assertEqual(self.shift_status(), "open")

    def test_the_number_in_the_refusal_is_the_shift_screen_number(self):
        self.delivery()
        handed_over = self.delivery()
        self.s.delivery_status(self.ctx, handed_over["id"], "delivered")
        shown = self.cd.summary(self.ctx)
        with self.assertRaises(Conflict) as e:
            self.close_shift()
        self.assertEqual(e.exception.details["count"], shown["with_courier_count"])
        self.assertEqual(e.exception.details["amount"], shown["with_courier"])
        self.assertEqual(e.exception.details["count"], 2)
        self.assertIn("فواتير التوصيل (2)", str(e.exception))

    def test_owner_override_closes_with_a_written_reason_and_is_audited(self):
        manager = people.add_user(self.db, self.ctx, username="mgr", full_name="Manager", password=PW,
                                  role_code="manager", pin=MANAGER_PIN)
        approved = accounts.with_approval(self.db, self.ctx, manager, MANAGER_PIN)
        self.delivery()
        reason = "المندوب سافر والفلوس هتتحصل بكرة"
        r = self.close_shift(approved, note=reason)
        self.assertEqual(r["status"], "closed")
        row = self.db.one("SELECT after_json FROM audit_log WHERE action='cash.delivery_override'")
        data = json.loads(row["after_json"])
        self.assertEqual((data["count"], data["amount"], data["authorized_by"]), (1, 5000, manager))
        self.assertEqual(data["reason"], reason)
        notices = [n for n in notify.listing(self.db, self.ctx)["items"] if n["kind"] == "cash_delivery_override"]
        self.assertEqual(len(notices), 1)
        self.assertEqual(notices[0]["severity"], "warning")

    def test_the_override_needs_a_reason_and_the_right_role(self):
        people.add_user(self.db, self.ctx, username="asst", full_name="A", password=PW, role_code="assistant")
        cashier = self.login("asst", PW)
        counted = self.expected()
        self.delivery()
        with self.assertRaises(Conflict) as e:          # a cashier writes a reason and still cannot pass
            self.close_shift(cashier, counted=counted, note="سبب مكتوب")
        self.assertEqual(e.exception.code, "deliveries_unsettled")
        manager = people.add_user(self.db, self.ctx, username="mgr", full_name="Manager", password=PW,
                                  role_code="manager", pin=MANAGER_PIN)
        approved = accounts.with_approval(self.db, self.ctx, manager, MANAGER_PIN)
        before = self.written()
        with self.assertRaises(Conflict) as e:          # his PIN is not a reason
            self.close_shift(approved, note="اب")
        self.assertEqual(e.exception.code, "deliveries_override_reason")
        self.assertEqual(str(e.exception), msg("cash.deliveries_override_reason"))
        self.assertEqual(self.written(), before)
        self.assertEqual(self.shift_status(), "open")


class TestOpen(Guard):
    """٢) الفتح: يتوقف على التشيك («تم التسليم») فقط، ولا يتوقف أبدًا على الكاش — عشان الدرج ما يقفلش."""

    def no_shift(self):
        """The shift this test class needs closed first, with nothing held: then the courier's invoices are the
        only thing between the cashier and the open form."""
        self.close_shift()
        self.assertIsNone(self.open_shift_id())

    def test_open_refused_while_a_delivery_is_still_out(self):
        self.no_shift()
        self.delivery()
        with self.assertRaises(Conflict) as e:
            self.cd.open(self.ctx, 0)
        self.assertEqual(e.exception.code, "deliveries_unchecked_open")
        self.assertEqual(e.exception.details["count"], 1)
        self.assertIn("تم التسليم", str(e.exception))
        self.assertIn("شاشة البيع", str(e.exception))
        self.assertIsNone(self.open_shift_id())         # no shift was opened

    def test_open_goes_through_once_the_out_delivery_is_marked_delivered(self):
        self.no_shift()
        d = self.delivery()
        with self.assertRaises(Conflict):
            self.cd.open(self.ctx, 0)
        self.s.delivery_status(self.ctx, d["id"], "delivered")     # «تم التسليم», and no shift is needed for it
        self.cd.open(self.ctx, 0)
        self.assertIsNotNone(self.open_shift_id())

    def test_open_is_not_blocked_by_a_delivered_delivery_waiting_for_cash(self):
        self.no_shift()
        d = self.delivery()
        with self.assertRaises(Conflict):               # the control: out blocks the open
            self.cd.open(self.ctx, 0)
        self.s.delivery_status(self.ctx, d["id"], "delivered")
        self.cd.open(self.ctx, 0)                       # the lock this guard must not create
        # owner 15/12 (review P1-1): an invoice sold in no shift settles into the first shift opened after it,
        # so it asks first; the cashier's yes is what the screen sends back
        self.s.delivery_status(self.ctx, d["id"], "settled", confirm_old=True)
        self.assertEqual(self.expected(), 5000)

    def test_a_delivery_sold_with_no_shift_does_not_lock_the_drawer(self):
        self.no_shift()
        d = self.delivery()                             # sold while no shift was open: shift_id IS NULL
        self.assertIsNone(self.db.one("SELECT shift_id FROM sales WHERE id=?", (d["id"],))["shift_id"])
        with self.assertRaises(Conflict):               # the control: the check is what the open waits for
            self.cd.open(self.ctx, 0)
        self.s.delivery_status(self.ctx, d["id"], "delivered")
        self.cd.open(self.ctx, 0)
        self.s.delivery_status(self.ctx, d["id"], "settled", confirm_old=True)   # P1-1: sold in no shift, asks first
        row = self.db.one("SELECT status, settled_at FROM sale_deliveries WHERE sale_id=?", (d["id"],))
        self.assertEqual(row["status"], "settled")
        self.assertEqual(self.db.one("SELECT shift_id FROM sales WHERE id=?", (d["id"],))["shift_id"],
                         self.open_shift_id())

    def test_open_is_not_blocked_by_a_cancelled_delivery(self):
        self.no_shift()
        d = self.delivery()
        with self.assertRaises(Conflict):               # the control: the same invoice blocks while it is out
            self.cd.open(self.ctx, 0)
        self.s.void(self.ctx, d["id"], "العميل لغى الأوردر")
        self.cd.open(self.ctx, 0)
        self.assertIsNotNone(self.open_shift_id())


class TestWordingAndScreen(Guard):
    """٣) النص من الكتالوج، والسطر في شاشة الشيفت، والرقم من دالة واحدة."""

    def test_both_sentences_have_english_and_name_the_buttons(self):
        for key in ("cash.deliveries_unsettled", "cash.deliveries_unsettled_blind",
                    "cash.deliveries_unchecked_open", "cash.deliveries_override_reason"):
            entry = MESSAGES[key]
            self.assertTrue(entry["ar"].strip() and entry["en"].strip(), key)
            self.assertNotEqual(entry["ar"], entry["en"], key)
            self.assertIsNone(re.search(r"[\u0600-\u06FF]", entry["en"]), key)
            self.assertEqual(translate(entry["ar"]), entry["en"], key)
        for key in ("cash.deliveries_unsettled", "cash.deliveries_unsettled_blind"):
            text = MESSAGES[key]["ar"]
            self.assertIn("وصل المبلغ إلى الخزينة", text)
            self.assertIn("التوصيلات المفتوحة", text)
            self.assertIn("شاشة «الشيفت»", text)
        opened = MESSAGES["cash.deliveries_unchecked_open"]["ar"]
        self.assertIn("تم التسليم", opened)
        self.assertIn("العميل لغى الأوردر", opened)
        self.assertIn("شاشة البيع", opened)
        self.assertIn("Delivered", MESSAGES["cash.deliveries_unchecked_open"]["en"])

    def test_the_open_screen_offers_the_deliveries_link_with_no_shift(self):
        js = (ROOT / "app" / "web" / "app.js").read_text(encoding="utf-8")
        start = js.index("if (!sh) {")
        branch = js[start:js.index("const k = sh.cash_by_kind", start)]
        self.assertIn('id="shDeliv"', branch)                       # the line itself
        self.assertIn('id="shDelivBox"', branch)                    # and the box it opens into
        self.assertIn("/api/deliveries", branch)                    # counted straight from the API
        self.assertIn('openDeliveries("#shDelivBox")', branch)      # the same screen, never a copy
        self.assertIn("مفيش كاش مع المندوب", branch)
        en = (ROOT / "app" / "web" / "i18n-en.js").read_text(encoding="utf-8")
        self.assertIn('"كاش مع المندوب لكل الأدراج"', en)
        self.assertIn('"مفيش كاش مع المندوب"', en)

    def test_the_guard_reads_one_predicate(self):
        src = (ROOT / "app" / "sales" / "cash.py").read_text(encoding="utf-8")
        self.assertEqual(src.count("d.status IN ('out','delivered') AND d.cash_due>0"), 1)
        tree = ast.parse(src)

        def body(name):
            for node in ast.walk(tree):
                if isinstance(node, ast.FunctionDef) and node.name == name:
                    return ast.get_source_segment(src, node)
            raise AssertionError(name)

        self.assertIn("courier_cash(", body("courier_cash"))
        self.assertIn("courier_cash(", body("summary"))     # the number on the screen
        self.assertIn("courier_cash(", body("close"))       # is the number that blocks
