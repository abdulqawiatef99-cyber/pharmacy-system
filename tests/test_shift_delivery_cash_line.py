"""Review of 15/12/2026 (shift-cash-close-review.md, P1-2): a shift's cash from courier hand-ins is its own line,
not folded into «مبيعات نقدي». The two lines add up to the old subtotal, the expected cash is not touched, and no
amount is counted twice. Synthetic data only."""
import inspect
import unittest
from dataclasses import replace
from pathlib import Path

from app.core import accounts, people
from app.printing import documents
from tests.test_cashier_acceptance import Base

PW = "Staff-Pass-2026"
PIN = "2468"


class TestSplit(Base):
    def delivery(self, units=2):
        sid = self.s.create(self.ctx)
        self.s.add_line(self.ctx, sid, self.pan, units=units)
        d = self.s.set_details(self.ctx, sid, {"kind": "delivery", "delivery": {"phone": "0100"}})
        f = self.s.safety_check(self.ctx, sid)
        return self.s.complete(self.ctx, sid, payments=[{"method": "cash", "amount": d["total"]}],
                               safety_decisions={i: "ok" for i in range(len(f))})

    def test_no_delivery_keeps_one_line_and_the_old_number(self):
        self.cd.open(self.ctx, 10000)
        self.sell(units=2)
        s = self.cd.summary(self.ctx)
        self.assertEqual((s["delivery_in"], s["delivery_in_count"]), (0, 0))
        self.assertEqual(s["store_cash_sales"], s["cash_by_kind"]["sale"])

    def test_store_plus_delivery_equals_the_old_cash_sales_and_expected_is_unchanged(self):
        self.cd.open(self.ctx, 10000)
        self.sell(units=2)                                           # 40.00 over the counter
        d = self.delivery()
        self.s.delivery_status(self.ctx, d["id"], "delivered")
        self.s.delivery_status(self.ctx, d["id"], "settled")        # same shift: no question, cash in
        s = self.cd.summary(self.ctx)
        k = s["cash_by_kind"]
        self.assertEqual(s["delivery_in"], d["delivery"]["cash_due"])
        self.assertEqual(s["delivery_in_count"], 1)
        self.assertEqual(s["store_cash_sales"], 4000)
        self.assertEqual(s["store_cash_sales"] + s["delivery_in"], k["sale"])
        self.assertEqual(s["expected_cash"], 10000 + sum(k.values()))
        self.assertEqual((s["delivery_in_old"], s["delivery_in_old_count"]), (0, 0))

    def test_an_invoice_from_a_closed_shift_is_marked_old_and_counted_once(self):
        a = self.cd.open(self.ctx, 10000)
        d = self.delivery()
        mgr = people.add_user(self.db, self.ctx, username="m-cl", full_name="مدير", password=PW,
                              role_code="manager", pin=PIN)
        self.cd.close(accounts.with_approval(self.db, self.ctx, mgr, PIN), 10000, note="المندوب لسه معه الفلوس",
                      float_ack=True, shift_id=a)
        self.s.delivery_status(self.ctx, d["id"], "delivered")
        b = self.cd.open(self.ctx, 10000)
        # independent of the old-delivery question (P1-1): it is passed only where the service takes it
        ok = {"confirm_old": True} if "confirm_old" in inspect.signature(self.s.delivery_status).parameters else {}
        self.s.delivery_status(self.ctx, d["id"], "settled", **ok)
        s = self.cd.summary(self.ctx)
        due = d["delivery"]["cash_due"]
        self.assertEqual((s["delivery_in"], s["delivery_in_old"], s["delivery_in_old_count"]), (due, due, 1))
        self.assertEqual(s["store_cash_sales"], 0)
        self.assertEqual(s["store_cash_sales"] + s["delivery_in"], s["cash_by_kind"]["sale"])
        self.assertEqual(s["expected_cash"], 10000 + due)
        r = self.cd.report(self.ctx, b)
        self.assertEqual((r["delivery_in"], r["delivery_in_old"], r["store_cash_sales"]), (due, due, 0))

    def test_a_blind_shift_is_handed_no_amount(self):
        self.cd.open(self.ctx, 10000)
        d = self.delivery()
        self.s.delivery_status(self.ctx, d["id"], "delivered")
        self.s.delivery_status(self.ctx, d["id"], "settled")
        people.add_user(self.db, self.ctx, username="asst-bl", full_name="A", password=PW, role_code="assistant")
        blind = self.login("asst-bl", PW)
        s = self.cd.summary(blind)
        for key in ("store_cash_sales", "delivery_in", "delivery_in_old", "expected_cash"):
            self.assertNotIn(key, s)

    def test_the_receipt_printer_report_shows_both_lines_and_they_add_up(self):
        self.cd.open(self.ctx, 10000)
        self.sell(units=2)
        d = self.delivery()
        self.s.delivery_status(self.ctx, d["id"], "delivered")
        self.s.delivery_status(self.ctx, d["id"], "settled")
        shift = self.open_shift_id()
        counted = self.cd.summary(self.ctx)["expected_cash"]
        self.cd.close(self.ctx, counted, float_ack=True, note="سبب تجربة", shift_id=shift)
        r = self.cd.report(self.ctx, shift)
        rows = documents.shift_rows("صيدلية", r, {"time_format": "24"})
        labels = {row[1]: row[2] for row in rows}
        self.assertIn("مبيعات الصيدلية النقدية", labels)
        self.assertIn("فلوس توصيل استلمتها", labels)
        self.assertTrue(all("(" not in row[1] and ")" not in row[1] for row in rows
                            if row[1].startswith("منها من شيفتات")))     # the receipt font draws brackets as boxes
        self.assertNotIn("مبيعات نقدي", labels)                   # never the folded line next to the split ones
        self.assertEqual(r["store_cash_sales"] + r["delivery_in"], r["cash_by_kind"]["sale"])
        self.assertEqual(r["difference"], 0)

    def test_a_hand_in_landing_between_two_reads_cannot_split_the_figures(self):
        """Review blocker: the screen is read while sales keep writing. The cash by kind and the split come from one
        statement, so a courier's hand-in recorded right after the first drawer read is in both figures or in
        neither, and the two lines always add up to the cash-sales subtotal."""
        self.cd.open(self.ctx, 10000)
        self.sell(units=2)
        d = self.delivery()
        self.s.delivery_status(self.ctx, d["id"], "delivered")
        calls = {"n": 0}
        real = self.db.all

        def interleaved(sql, params=()):
            rows = real(sql, params)
            if "cash_movements" in sql and not calls["n"]:
                calls["n"] += 1
                self.s.delivery_status(self.ctx, d["id"], "settled")      # the receipt lands after the first read
            return rows

        self.db.all = interleaved
        try:
            s = self.cd.summary(self.ctx)
        finally:
            self.db.all = real
        self.assertEqual(calls["n"], 1)
        self.assertEqual(s["store_cash_sales"] + s["delivery_in"], s["cash_by_kind"]["sale"])
        self.assertEqual(s["store_cash_sales"], 4000)                     # the counter sale, whatever the receipt did
        self.assertIn(s["delivery_in"], (0, d["delivery"]["cash_due"]))   # the receipt is in the line or not yet, whole
        self.assertEqual(s["expected_cash"], 10000 + sum(s["cash_by_kind"].values()))
        after = self.cd.summary(self.ctx)                                  # the next read has the receipt, in full
        self.assertEqual(after["delivery_in"], d["delivery"]["cash_due"])
        self.assertEqual(after["store_cash_sales"] + after["delivery_in"], after["cash_by_kind"]["sale"])

    def test_the_figures_are_the_same_inside_a_close_and_outside_it(self):
        a = self.cd.open(self.ctx, 10000)
        self.sell(units=2)
        d = self.delivery()
        self.s.delivery_status(self.ctx, d["id"], "delivered")
        self.s.delivery_status(self.ctx, d["id"], "settled")
        before = self.cd.report(self.ctx, a)
        with self.db.read_snapshot():                                      # nested in a snapshot: joins it, no error
            inside = self.cd.summary(self.ctx)
        self.assertEqual(inside["delivery_in"], before["delivery_in"])
        self.cd.close(self.ctx, before["expected_cash"], note="تجربة", float_ack=True, shift_id=a)
        closed = self.cd.report(self.ctx, a)
        for key in ("store_cash_sales", "delivery_in", "delivery_in_count", "expected_cash"):
            self.assertEqual(closed[key], before[key], key)               # closing writes nothing to these lines


class TestScreen(unittest.TestCase):
    def test_the_open_shift_screen_shows_the_split_and_keeps_the_plain_line_without_deliveries(self):
        js = Path("app/web/app.js").read_text(encoding="utf-8")
        self.assertIn("sh.delivery_in_count ?", js)
        self.assertIn("مبيعات الصيدلية النقدية", js)
        self.assertIn("فلوس توصيل استلمتها", js)
        self.assertIn("<div>مبيعات نقدي<b>${money(k.sale || 0)}</b></div>", js)   # the old line, when no delivery
        en = Path("app/web/i18n-en.js").read_text(encoding="utf-8")
        for ar in ("مبيعات الصيدلية النقدية", "فلوس توصيل استلمتها"):
            self.assertIn(f'"{ar}":', en)
