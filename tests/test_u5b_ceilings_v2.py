"""Review of the ceiling patch (05/12/2026): the hole moved, so the ceiling follows it.

1. The purchase ceiling is the item's total on the invoice, bonus included, not one line's quantity.
2. A purchase invoice's approval writes items.public_price, so the item card's price ceiling holds there too.
3. A stocktake's approval re-checks the same ceilings and the written reason, and a blind count never learns the
   system quantity.
4. A zero-price warning is not replaced by the saved confirmation.
5. A refused line is redrawn from the stored invoice instead of keeping the value that was refused.

Synthetic data only.
"""
import json
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from app.catalog import service as cat
from app.core import audit
from app.purchasing import validation
from app.core.errors import Conflict, ValidationFailed
from app.db import new_id
from app.inventory import service as inv
from app.purchasing.service import Purchasing
from app.dataimport.service import DataImport
from tests.helpers import DBTestCase
from tests.test_api import APICase, H
from tests.test_dataimport import sheet
from tests.test_counting import CountCase

EXPIRY = (date.today() + timedelta(days=700)).isoformat()
JS = (Path(__file__).resolve().parents[1] / "app" / "web" / "app.js").read_text(encoding="utf-8")


class TestInvoiceItemTotalCeiling(APICase):
    def setUp(self):
        super().setUp()
        self.http_login()
        self.purch = Purchasing(self.db, self.s)
        self.company = cat.create_supplier(self.db, self.ctx, name="Synthetic Company", supplier_type="company")
        self.inv = self.purch.create_manual(self.ctx, supplier_id=self.company)

    def line(self, **changes):
        return {"item_id": self.pan, "qty": 2, "public_price": 4000, "discount_bp": 2500,
                "expiry_date": EXPIRY, **changes}

    def test_a_bonus_above_the_ceiling_is_refused(self):
        # 2 boxes with a bonus of 500,000 is 500,002 boxes of one item, not "2"
        with self.assertRaises(ValidationFailed) as e:
            self.purch.add_line(self.ctx, self.inv, self.line(bonus_qty=500_000), None)
        self.assertIn("100,000", str(e.exception))
        state = self.purch.get(self.ctx, self.inv)
        self.assertEqual(state["lines"], [])
        self.assertFalse(state["can_approve"])

    def test_a_second_line_is_counted_against_the_first(self):
        state = self.purch.add_line(self.ctx, self.inv, self.line(qty=90_000), None)
        first = state["lines"][0]["id"]
        with self.assertRaises(ValidationFailed) as e:          # 90,000 + 90,000 = 180,000 boxes of one item
            self.purch.add_line(self.ctx, self.inv, self.line(qty=90_000), None)
        self.assertIn("180,000", str(e.exception))
        self.assertEqual(len(self.purch.get(self.ctx, self.inv)["lines"]), 1)
        self.purch.add_line(self.ctx, self.inv, self.line(qty=5_000), None)      # 95,000: still under
        self.purch.add_line(self.ctx, self.inv, self.line(qty=5_000), None)      # 100,000: exactly the ceiling
        with self.assertRaises(ValidationFailed) as e:          # one box more is 100,001
            self.purch.add_line(self.ctx, self.inv, self.line(qty=1), None)
        self.assertIn("100,001", str(e.exception))
        # raising the first line is refused by the same total
        with self.assertRaises(ValidationFailed):
            self.purch.update_line(self.ctx, self.inv, first, {"qty": 100_000}, None)

    def test_an_invoice_already_holding_270000_cannot_be_approved(self):
        self.purch.add_line(self.ctx, self.inv, self.line(qty=2), None)
        with self.db.transaction():
            self.db.execute("UPDATE purchase_invoice_lines SET qty=90000 WHERE invoice_id=?", (self.inv,))
            self.db.execute("INSERT INTO purchase_invoice_lines (id, invoice_id, org_id, line_no, raw_name, qty,"
                            " bonus_qty, public_price, discount_bp, field_sources, field_confidence,"
                            " match_status, item_id, expiry_date) SELECT ?, invoice_id, org_id, 2, raw_name,"
                            " 180000, 0, public_price, discount_bp, field_sources, field_confidence,"
                            " match_status, item_id, expiry_date"
                            " FROM purchase_invoice_lines WHERE invoice_id=?", (new_id(), self.inv))
        state = self.purch.get(self.ctx, self.inv)
        self.assertIn("qty_too_large", {i["code"] for i in state["issues"]})
        self.assertFalse(state["can_approve"])


class TestPurchasePriceCeiling(APICase):
    def setUp(self):
        super().setUp()
        self.http_login()
        self.purch = Purchasing(self.db, self.s)
        self.company = cat.create_supplier(self.db, self.ctx, name="Synthetic Company", supplier_type="company")
        self.inv = self.purch.create_manual(self.ctx, supplier_id=self.company)

    def line(self, **changes):
        return {"item_id": self.pan, "qty": 2, "public_price": 4000, "discount_bp": 2500,
                "expiry_date": EXPIRY, **changes}

    def test_a_line_price_above_the_ceiling_is_refused_when_typed(self):
        state = self.purch.add_line(self.ctx, self.inv, self.line(), None)
        with self.assertRaises(ValidationFailed) as e:
            self.purch.update_line(self.ctx, self.inv, state["lines"][0]["id"],
                                   {"public_price": 600_000_000}, None)
        self.assertIn("1,000,000", str(e.exception))
        self.assertEqual(self.purch.get(self.ctx, self.inv)["lines"][0]["public_price"], 4000)

    def test_an_imported_line_above_the_ceiling_cannot_be_approved(self):
        state = self.purch.add_line(self.ctx, self.inv, self.line(), None)
        before = cat.get_item(self.db, self.ctx, self.pan)["public_price"]
        # an imported or older draft carries it: approval is the moment it would become the item's price
        with self.db.transaction():
            self.db.execute("UPDATE purchase_invoice_lines SET public_price=600000000 WHERE invoice_id=?",
                            (self.inv,))
        version = self.purch.get(self.ctx, self.inv)["invoice"]["version"]
        with self.assertRaises(ValidationFailed) as e:
            self.purch.approve(self.ctx, self.inv, version)
        self.assertIn("1,000,000", str(e.exception))
        self.assertEqual(cat.get_item(self.db, self.ctx, self.pan)["public_price"], before)
        self.assertFalse(self.db.one("SELECT 1 FROM stock_movements WHERE ref_id=?", (self.inv,)))

    def test_a_zero_line_price_at_approve_is_as_before_this_patch(self):
        # owner 14:35 / 15:39: the ceiling check adds no zero refusal at approve, but a zero public price on a purchase
        # line stays refused there by the pre-existing rule in validation.impossible_line (public == 0), because
        # approval would write the zero into the item card. The sentence is the price one (owner 15:39).
        self.purch.add_line(self.ctx, self.inv, self.line(), None)
        with self.db.transaction():
            self.db.execute("UPDATE purchase_invoice_lines SET public_price=0 WHERE invoice_id=?", (self.inv,))
        with self.assertRaises(Conflict) as e:
            self.purch.approve(self.ctx, self.inv, self.purch.get(self.ctx, self.inv)["invoice"]["version"])
        self.assertEqual(e.exception.code, "has_blocking_issues")
        self.assertIn(validation.MESSAGES["zero_public_price"], str(e.exception))
        # the ceiling check itself accepts zero and refuses only negative / above the ceiling
        cat.check_public_price(0)
        for bad in (-1, cat.PRICE_MAX + 1):
            with self.assertRaises(ValidationFailed):
                cat.check_public_price(bad)

    def test_a_zero_line_price_passes_the_range_check_and_meets_the_zero_price_rule(self):
        # owner 14:35: the generic range refusal of zero is gone from the purchase line. Owner 15:39: a zero public
        # price on a purchase line is still refused at save, with the price sentence (zero_public_price), by the
        # check that runs before impossible_line. This test pins that it is that sentence, not the range message.
        state = self.purch.add_line(self.ctx, self.inv, self.line(), None)
        line = state["lines"][0]["id"]
        with self.assertRaises(ValidationFailed) as e:
            self.purch.update_line(self.ctx, self.inv, line, {"public_price": 0}, None)
        self.assertEqual(e.exception.code, "zero_public_price")
        self.assertNotIn("9007199254740991", str(e.exception))
        for bad in (-1, cat.PRICE_MAX + 1):               # negative and above the ceiling stay refused
            with self.assertRaises(ValidationFailed):
                self.purch.update_line(self.ctx, self.inv, line, {"public_price": bad}, None)
        self.assertEqual(self.purch.get(self.ctx, self.inv)["lines"][0]["public_price"], 4000)

    def test_a_negative_line_price_says_what_is_wrong(self):
        state = self.purch.add_line(self.ctx, self.inv, self.line(), None)
        line = state["lines"][0]["id"]
        with self.assertRaises(ValidationFailed) as e:
            self.purch.update_line(self.ctx, self.inv, line, {"public_price": -5}, None)
        message = str(e.exception)
        self.assertIn("سعر الجمهور", message)
        self.assertIn("بالسالب", message)
        self.assertNotIn("9007199254740991", message)     # not the generic range wording
        self.assertEqual(self.purch.get(self.ctx, self.inv)["lines"][0]["public_price"], 4000)

    def test_a_normal_price_still_reaches_the_item(self):
        state = self.purch.add_line(self.ctx, self.inv, self.line(public_price=5000), None)
        self.purch.approve(self.ctx, self.inv, state["invoice"]["version"])
        self.assertEqual(cat.get_item(self.db, self.ctx, self.pan)["public_price"], 5000)


class TestCountApprovalRecheck(CountCase):
    def stored_entry(self, sid, qty, at="2026-12-05T09:00:00Z"):
        eid = new_id()
        with self.db.transaction():
            self.db.execute("INSERT INTO count_entries (id, session_id, org_id, item_id, batch_key, location,"
                            " qty, counted_by, device, counted_at, ledger_seq) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                            (eid, sid, self.ctx.org_id, self.b, "", "", qty, self.ctx.user_id, None, at, 0))
        return eid

    def test_a_stored_entry_above_the_ceiling_cannot_be_approved(self):
        sid = self.cnt.create(self.ctx, title="جرد")
        self.stored_entry(sid, 5_000_000)          # stored before the patch: no recording step checked it
        with self.assertRaises(Conflict) as e:
            self.cnt.approve(self.ctx, sid, reasons={f"{self.b}|": "found"})
        self.assertEqual(e.exception.code, "count_problems")
        line = e.exception.details["lines"][0]
        self.assertEqual(line["problem"], "count_qty_over_ceiling")
        self.assertIn("100,000", line["problem_message"])
        self.assertFalse(self.db.one("SELECT 1 FROM stock_movements WHERE ref_id=?", (sid,)))

    def test_a_stored_entry_above_10000_without_a_reason_cannot_be_approved(self):
        sid = self.cnt.create(self.ctx, title="جرد")
        eid = self.stored_entry(sid, 20_000)
        with self.assertRaises(Conflict) as e:
            self.cnt.approve(self.ctx, sid, reasons={f"{self.b}|": "found"})
        self.assertEqual(e.exception.details["lines"][0]["problem"], "count_reason_required")
        # the recording step's own reason is the record: with it the same entry approves
        with self.db.transaction():
            audit.record(self.db, self.ctx, "count.large_entry", "count_session", sid,
                         after={"entry_id": eid, "item_id": self.b, "batch_id": None, "qty": 20_000,
                                "system_qty": 5, "reason": "جردنا المخزن كله مرتين"})
        report = self.cnt.approve(self.ctx, sid, reasons={f"{self.b}|": "found"})
        self.assertEqual(report["adjustment_lines"], 1)

    def test_a_count_recorded_now_still_approves(self):
        sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.actx, sid, item_id=self.b, qty=20_000, reason="جردنا المخزن كله مرتين",
                        confirm_big_difference=True)
        self.assertEqual(self.cnt.approve(self.ctx, sid, reasons={f"{self.b}|": "found"})["adjustment_lines"], 1)

    def test_a_large_count_accepted_with_a_reason_notifies_the_owner(self):
        sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.actx, sid, item_id=self.b, qty=20_000, reason="جردنا المخزن كله مرتين",
                        confirm_big_difference=True)
        self.cnt.approve(self.ctx, sid, reasons={f"{self.b}|": "found"})
        note = self.db.one("SELECT kind, severity, entity_id, body FROM notifications"
                           " WHERE kind='count_large_accepted'")
        self.assertIsNotNone(note)
        self.assertEqual((note["severity"], note["entity_id"]), ("warning", sid))
        self.assertIn("20,000", note["body"])


class TestCountAcrossLocations(CountCase):
    """M1 (money review 05/12): an item counted in two places is one figure for the ceiling, and the person is told
    which place to fix — not left with approval as the only place that notices."""

    def test_the_second_location_is_told_the_item_total_and_the_place(self):
        sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.actx, sid, item_id=self.b, qty=8_000, location="A1")
        with self.assertRaises(Conflict) as e:
            self.cnt.record(self.actx, sid, item_id=self.b, qty=8_000, location="B2")
        self.assertEqual(e.exception.code, "count_reason_required")
        self.assertIn("16,000", str(e.exception))
        self.assertIn("B2", str(e.exception))
        self.assertEqual(e.exception.details["elsewhere_qty"], 8_000)

    def test_a_reason_at_the_second_location_lets_the_count_through(self):
        sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.actx, sid, item_id=self.b, qty=8_000, location="A1")
        self.cnt.record(self.actx, sid, item_id=self.b, qty=8_000, location="B2",
                        reason="جردنا المخزن كله مرتين", confirm_big_difference=True)
        self.assertEqual(self.cnt.approve(self.ctx, sid, reasons={f"{self.b}|": "found"})["adjustment_lines"], 1)

    def test_recounting_one_location_under_the_ceiling_is_accepted(self):
        sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.actx, sid, item_id=self.b, qty=8_000, location="A1")
        with self.assertRaises(Conflict):
            self.cnt.record(self.actx, sid, item_id=self.b, qty=8_000, location="B2")
        self.cnt.record(self.actx, sid, item_id=self.b, qty=1_000, location="B2", recount=True)   # 9,000 total
        self.assertEqual(self.cnt.approve(self.ctx, sid, reasons={f"{self.b}|": "found"})["adjustment_lines"], 1)

    def test_a_place_that_pushes_the_item_over_100000_is_refused_with_the_total(self):
        sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.actx, sid, item_id=self.b, qty=60_000, location="A1",
                        reason="جردنا المخزن كله مرتين", confirm_big_difference=True)
        with self.assertRaises(ValidationFailed) as e:
            self.cnt.record(self.actx, sid, item_id=self.b, qty=60_000, location="B2",
                            reason="جردنا المخزن كله مرتين")
        self.assertIn("120,000", str(e.exception))
        self.assertIn("B2", str(e.exception))

    def test_the_approve_message_names_both_places(self):
        sid = self.cnt.create(self.ctx, title="جرد")
        for loc in ("A1", "B2"):
            with self.db.transaction():
                self.db.execute("INSERT INTO count_entries (id, session_id, org_id, item_id, batch_key, location,"
                                " qty, counted_by, device, counted_at, ledger_seq) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                                (new_id(), sid, self.ctx.org_id, self.b, "", loc, 8_000, self.ctx.user_id,
                                 None, "2026-12-05T09:00:00Z", 0))
        with self.assertRaises(Conflict) as e:
            self.cnt.approve(self.ctx, sid, reasons={f"{self.b}|": "found"})
        message = e.exception.details["lines"][0]["problem_message"]
        self.assertIn("16,000", message)
        self.assertIn("A1", message)
        self.assertIn("B2", message)


class TestBlindCountHidesSystemQuantity(CountCase):
    def test_a_blind_count_never_learns_the_system_quantity(self):
        sid = self.cnt.create(self.ctx, title="جرد")            # blind by default
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=self.b, qty_delta=50_000, movement_type="opening",
                              unit_cost=Decimal("2"))
        with self.assertRaises(Conflict) as e:
            self.cnt.record(self.actx, sid, item_id=self.b, qty=20)
        self.assertEqual(e.exception.code, "count_big_difference")
        self.assertNotIn("50,005", str(e.exception))
        self.assertNotIn("system_qty", e.exception.details)
        self.assertNotIn("difference", e.exception.details)

    def test_a_visible_count_still_shows_it(self):
        sid = self.cnt.create(self.ctx, title="جرد صنف", scope="items", item_ids=[self.b], blind=False)
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=self.b, qty_delta=50_000, movement_type="opening",
                              unit_cost=Decimal("2"))
        with self.assertRaises(Conflict) as e:
            self.cnt.record(self.actx, sid, item_id=self.b, qty=20)
        self.assertEqual(e.exception.details["system_qty"], 50_005)


class TestAnAcceptedIssueTellsTheOwner(APICase):
    """Owner 14:01: anything illogical that passes with a written reason notifies the owner and the managers, the
    same way the short-expiry acceptance does (app/purchasing/service.py _notify_very_short_expiry)."""

    def setUp(self):
        super().setUp()
        self.http_login()
        self.purch = Purchasing(self.db, self.s)
        self.company = cat.create_supplier(self.db, self.ctx, name="Synthetic Company", supplier_type="company")
        self.inv = self.purch.create_manual(self.ctx, supplier_id=self.company)

    def notes(self):
        return [dict(r) for r in self.db.all(
            "SELECT kind, severity, title, body, entity_type, entity_id FROM notifications ORDER BY rowid")]

    def test_a_quantity_accepted_with_a_reason_notifies(self):
        line = {"item_id": self.pan, "qty": 10001, "public_price": 4000, "discount_bp": 2500, "expiry_date": EXPIRY}
        state = self.purch.add_line(self.ctx, self.inv, line, None)
        self.purch.acknowledge(self.ctx, self.inv, "unusual_qty", "شحنة كبيرة متفق عليها مع المورد",
                               state["lines"][0]["id"], None)
        notes = self.notes()
        self.assertEqual([n["kind"] for n in notes], ["purchase_issue_accepted"])
        self.assertEqual(notes[0]["severity"], "warning")
        self.assertEqual((notes[0]["entity_type"], notes[0]["entity_id"]), ("purchase_invoice", self.inv))
        self.assertIn("شحنة كبيرة متفق عليها مع المورد", notes[0]["body"])

    def test_the_short_expiry_acceptance_still_notifies_through_the_same_table(self):
        soon = (date.today() + timedelta(days=30)).isoformat()
        line = {"item_id": self.pan, "qty": 2, "public_price": 4000, "discount_bp": 2500, "expiry_date": soon}
        state = self.purch.add_line(self.ctx, self.inv, line, None)
        self.assertIn("very_short_expiry", {i["code"] for i in state["issues"]})
        self.purch.acknowledge(self.ctx, self.inv, "very_short_expiry", "المورد مش هيستبدلها",
                               state["lines"][0]["id"], None)
        self.assertEqual([n["kind"] for n in self.notes()], ["very_short_expiry_accepted"])


class TestAShortageOfNothing(APICase):
    pass


class TestOneImpossiblePriceDoesNotKillTheFile(DBTestCase):
    """H1 (money review 05/12): a legacy price list with one zero killed the whole file, atomically, and the error
    named no row. Analyze must refuse the row by number and value, and apply must import the rest."""

    ROWS = [
        ["كود الصنف", "اسم الصنف", "الاسم العربي", "باركود", "سعر الجمهور", "عدد الوحدات", "الشركة"],
        [201, "Zero Price 10mg Tab", None, None, 0, 2, None],
        [202, "Fine Price 20mg Tab", None, None, 25, 2, None],
        [203, "Huge Price 30mg Tab", None, None, 2_000_000, 2, None],
    ]

    def setUp(self):
        super().setUp()
        self.di = DataImport(self.db)

    def test_analyze_names_the_bad_rows_and_apply_imports_the_good_one(self):
        run = self.di.analyze(self.ctx, sheet(self.ROWS), "legacy_prices.xlsx")
        rows = {r["data"]["code"]: r for r in self.di.get(self.ctx, run)["rows"]}
        for code, value in (("203", 2_000_000),):
            self.assertEqual(rows[code]["action"], "error", code)
            issue = next(i for i in rows[code]["issues"] if i["code"] == "public_price_impossible")
            self.assertEqual(Decimal(str(issue["value"])), Decimal(value))
        self.assertEqual(rows["201"]["action"], "create")      # zero is accepted as before
        self.assertEqual(rows["202"]["action"], "create")
        self.assertEqual(self.db.one("SELECT count(*) FROM items")[0], 0)      # analyze writes no item
        done = self.di.apply(self.ctx, run)["applied"]
        self.assertEqual(done["created"], 2, done)
        names = [r["name_en"] for r in self.db.all("SELECT name_en FROM items")]
        self.assertEqual(sorted(names), ["Fine Price 20mg Tab", "Zero Price 10mg Tab"])


class TestScreenAfterRefusal(APICase):
    def test_the_price_inputs_let_the_browser_submit_zero(self):
        # a min above zero makes the browser refuse to submit 0 before the route is ever reached
        import re
        for needle in ('name="public_price" type="number" step="0.01"', 'id="qaPrice"'):
            tag = re.search(r"<input[^>]*" + re.escape(needle) + r"[^>]*>", JS)
            self.assertTrue(tag, needle)
            self.assertIn('min="0"', tag.group(0), needle)
            self.assertNotIn('min="0.01"', tag.group(0), needle)

    def test_the_zero_price_warning_is_not_replaced_by_the_saved_toast(self):
        # the warning used to be toasted first, and "تم الحفظ" replaced it in the same instant
        self.assertNotIn("if (saved?.warning) toast(", JS)
        self.assertNotIn("if (made.warning) toast(", JS)
        self.assertLess(JS.index('toast("تم الحفظ");'),
                        JS.index('if (warn) toast(warn, "warn", 8000);'))
        self.assertLess(JS.index('toast("✓ اتضاف الصنف");'),
                        JS.index('if (created?.warning) toast(created.warning, "warn", 8000);'))

    def test_a_refused_line_is_redrawn_from_the_stored_invoice(self):
        start = JS.index("async function savePurchase")
        body = JS[start:JS.index("\nasync function viewInvoice", start)]
        self.assertIn("renderInvoice(false)", body)      # the refused value does not stay on screen
        self.assertIn("toast(e.message, true)", body)


if __name__ == "__main__":
    import unittest
    unittest.main()


class TestCountItemTotalAcrossRuns(CountCase):
    """Review v12 P1: the ceiling, the reason and the approval are the item's, not one batch's. Two runs of one item
    at 60,000 each are 120,000 of that item."""
    REASON = "جردنا المخزن كله مرتين"

    def test_a_second_run_that_pushes_the_item_over_100000_is_refused(self):
        sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.actx, sid, item_id=self.a, batch_id=self.ba1, qty=60_000,
                        reason=self.REASON, confirm_big_difference=True)
        with self.assertRaises(ValidationFailed) as e:
            self.cnt.record(self.actx, sid, item_id=self.a, batch_id=self.ba2, qty=60_000,
                            reason=self.REASON, confirm_big_difference=True)
        self.assertIn("120,000", str(e.exception))
        self.assertFalse(self.db.all("SELECT 1 FROM count_entries WHERE item_id=? AND batch_key=?",
                                     (self.a, self.ba2)))

    def test_the_reason_is_asked_when_the_runs_together_pass_10000(self):
        sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.actx, sid, item_id=self.a, batch_id=self.ba1, qty=6_000)
        with self.assertRaises(Conflict) as e:
            self.cnt.record(self.actx, sid, item_id=self.a, batch_id=self.ba2, qty=6_000)
        self.assertEqual(e.exception.code, "count_reason_required")

    def test_stored_runs_over_100000_together_cannot_be_approved(self):
        sid = self.cnt.create(self.ctx, title="جرد")
        with self.db.transaction():
            for bk in (self.ba1, self.ba2):          # stored before the patch: each run was under the ceiling
                self.db.execute("INSERT INTO count_entries (id, session_id, org_id, item_id, batch_key, location,"
                                " qty, counted_by, device, counted_at, ledger_seq) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                                (new_id(), sid, self.ctx.org_id, self.a, bk, "", 60_000, self.ctx.user_id, None,
                                 "2026-12-05T09:00:00Z", 0))
        with self.assertRaises(Conflict) as e:
            self.cnt.approve(self.ctx, sid, reasons={f"{self.a}|{self.ba1}": "found", f"{self.a}|{self.ba2}": "found"})
        problems = {ln["problem"] for ln in e.exception.details["lines"]}
        self.assertIn("count_qty_over_ceiling", problems)
        self.assertFalse(self.db.one("SELECT 1 FROM stock_movements WHERE ref_id=?", (sid,)))

    def test_one_run_under_the_ceiling_still_approves(self):
        sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.actx, sid, item_id=self.a, batch_id=self.ba1, qty=11)
        self.cnt.record(self.actx, sid, item_id=self.a, batch_id=self.ba2, qty=11)
        self.assertEqual(self.cnt.approve(self.ctx, sid, reasons={f"{self.a}|{self.ba1}": "found",
                                                                 f"{self.a}|{self.ba2}": "found"})["adjustment_lines"], 2)


class TestCountDifferenceIsTheItemTotal(CountCase):
    """Review v12 P2: the difference from the system is the counted total across places, not the quantity of the
    place being typed."""
    REASON = "جردنا المخزن كله مرتين"

    def test_two_places_that_together_differ_by_over_10000_need_the_confirmation(self):
        sid = self.cnt.create(self.ctx, title="جرد", blind=False)           # system: 5
        self.cnt.record(self.actx, sid, item_id=self.b, qty=6_000, location="A1")   # 5,995 off: no confirmation
        with self.assertRaises(Conflict) as e:
            self.cnt.record(self.actx, sid, item_id=self.b, qty=6_000, location="B2", reason=self.REASON)
        self.assertEqual(e.exception.code, "count_big_difference")
        self.assertEqual(e.exception.details["difference"], 11_995)        # |12,000 - 5|, not |6,000 - 5|
        self.assertEqual(e.exception.details["system_qty"], 5)
        self.assertIn("12,000", str(e.exception))

    def test_the_difference_log_has_the_total_against_the_system(self):
        sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.actx, sid, item_id=self.b, qty=6_000, location="A1")
        self.cnt.record(self.actx, sid, item_id=self.b, qty=6_000, location="B2", reason=self.REASON,
                        confirm_big_difference=True)
        rows = [json.loads(r["after_json"]) for r in self.db.all(
            "SELECT after_json FROM audit_log WHERE action='count.large_difference'")]
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["difference"], rows[0]["counted_total"], rows[0]["system_qty"]),
                         (11_995, 12_000, 5))

    def test_a_blind_count_is_asked_without_the_system_figure(self):
        sid = self.cnt.create(self.ctx, title="جرد")                       # blind by default
        self.cnt.record(self.actx, sid, item_id=self.b, qty=6_000, location="A1")
        with self.assertRaises(Conflict) as e:
            self.cnt.record(self.actx, sid, item_id=self.b, qty=6_000, location="B2", reason=self.REASON)
        self.assertEqual(e.exception.code, "count_big_difference")
        self.assertNotIn("system_qty", e.exception.details)
        self.assertNotIn("difference", e.exception.details)
        self.assertNotIn("11,995", str(e.exception))

    def test_two_batches_are_not_compared_with_one_batch_balance(self):
        sid = self.cnt.create(self.ctx, title="جرد")                       # each batch holds 10
        self.cnt.record(self.actx, sid, item_id=self.a, batch_id=self.ba1, qty=9)
        self.cnt.record(self.actx, sid, item_id=self.a, batch_id=self.ba2, qty=9)    # no false confirmation


class TestOtherOrganisationRowsNeverCount(CountCase):
    """Review v12 P1: the new queries carry org_id. Ids are unique today, so this plants rows the way a bad
    import or a restored backup could, and asserts they are not read."""

    def _other_org(self):
        with self.db.transaction():
            self.db.execute("INSERT INTO organizations (id, name, org_type) VALUES ('o2', 'x', 'pharmacy')")
            self.db.execute("INSERT INTO branches (id, org_id, name) VALUES ('b2', 'o2', 'b')")

    def _plant(self, sid, item, bk, qty):   # another place name: the unique index on a place has no org_id
        with self.db.transaction():
            self.db.execute("INSERT INTO count_entries (id, session_id, org_id, item_id, batch_key, location,"
                            " qty, counted_by, device, counted_at, ledger_seq) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                            (new_id(), sid, "o2", item, bk, "Z9", qty, self.ctx.user_id, None, "2026-12-05T09:00:00Z", 0))

    def test_another_organisations_count_rows_are_not_in_the_item_total(self):
        self._other_org()
        sid = self.cnt.create(self.ctx, title="جرد")
        self._plant(sid, self.b, "", 90_000)
        self.cnt.record(self.actx, sid, item_id=self.b, qty=20_000, reason="جردنا المخزن كله مرتين",
                        confirm_big_difference=True)                    # 110,000 if the foreign row were read
        self.assertEqual(self.cnt.approve(self.ctx, sid, reasons={f"{self.b}|": "found"})["adjustment_lines"], 1)

    def test_the_item_total_query_names_the_organisation(self):
        import inspect
        from app.inventory import counting
        src = inspect.getsource(counting.Counting)
        for part in src.split("FROM count_entries")[1:]:
            self.assertIn("org_id", part[:260])

    def test_the_refused_prices_read_ignores_another_organisations_run(self):
        from app.dataimport import estock_db
        self._other_org()
        rid = new_id()
        with self.db.transaction():
            self.db.execute("INSERT INTO import_runs (id, org_id, branch_id, kind, filename, file_sha256, mapping,"
                            " report) VALUES (?,?,?,?,?,?,?,?)",
                            (rid, "o2", "b2", "items", "f", "h", "{}", json.dumps({"refused_price": [{"code": "X", "value": 9}]})))
        self.assertEqual(estock_db._refused_prices(self.db, self.ctx, rid), [])
        with self.db.transaction():
            self.db.execute("UPDATE import_runs SET org_id=?, branch_id=? WHERE id=?",
                            (self.ctx.org_id, self.ctx.branch_id, rid))
        self.assertEqual(len(estock_db._refused_prices(self.db, self.ctx, rid)), 1)
