"""An invented shift close — every number, name and amount below is made up for this test, not a real shift: the
screen told the closer that the float left for the next shift was short, then the program closed the shift anyway
and wrote the shortfall with nothing else said.

The float left in the drawer is what the next shift gives change from, and the owner sets its target per note. A
close below that target is now a named fact of the shift: an audit row (cash.float_short), a line in the closing
report and on its printed copy, and a warning to the owner. The close does not pass on its own: without a written
reason it is refused and nothing moves, so a cashier at midnight can still close by saying why. The money itself is
untouched either way — what moves to the treasury is still the counted cash less the float actually left. Synthetic
data only."""
import json
import re

from app.printing import documents as docs, settings as rs
from app.sales import shift_tools
from app.sales.cash import CashDrawer
from tests.test_owner_plan_priority_1_2 import PlanCase

TARGET = sum(shift_tools.DEFAULT_TARGET.values())          # the owner's own float, as the app ships it


class TestFloatShortfall(PlanCase):
    def test_a_short_float_is_named_on_the_shift(self):
        self.call("POST", "/api/cash/open", 201, json={"opening_cash": 10000})       # 100.00 in the drawer
        r = self.call("POST", "/api/cash/close", json={"shift_id": self.open_shift_id(), "float_ack": True, "denominations": {"10000": 1}, "note": "نقص فكة"})
        self.assertEqual(r["float_left"], 10000)              # the money moved: unchanged
        self.assertEqual(r["float_short"], TARGET - 10000)    # short of the target by the invented gap
        again = self.call("GET", f"/api/cash/shifts/{r['id']}")                      # read back from the shift
        self.assertEqual(again["float_short"], TARGET - 10000)
        rows = docs.shift_rows("صيدلية الاختبار", CashDrawer(self.db).report(self.ctx, r["id"]),
                               rs.get(self.db, self.ctx.org_id))
        self.assertTrue(any("الفكة للشيفت الجاي ناقصة" in label for _k, label, _v in rows), rows[-8:])
        self.assertTrue(any("الفكة المطلوبة" in label for _k, label, _v in rows), rows[-8:])
        notes = self.call("GET", "/api/notifications?limit=20")["items"]
        self.assertTrue(any("الفكة ناقصة" in n["title"] for n in notes), notes)

    def test_the_shortfall_is_measured_on_the_float_the_notes_could_leave(self):
        """Invented amounts, and a case that tells the two readings apart. 780.00 opened and 1,900.00 counted; the
        notes can only leave 750.00, so the float is 750.00 and the gap is read off that — reading the gap off the
        780.00 typed before the notes would record a different number, which is exactly the defect."""
        self.call("POST", "/api/cash/open", 201, json={"opening_cash": 78000})
        r = self.call("POST", "/api/cash/close", json={"shift_id": self.open_shift_id(), "float_ack": True, "denominations": {"10000": 18, "5000": 2}, "note": "عدّ الفلوس"})
        self.assertEqual(r["float_left"], 75000)                              # what the notes could leave, not 78,000
        self.assertEqual(r["float_short"], TARGET - 75000)
        self.assertNotEqual(r["float_short"], TARGET - 78000)                 # the reading this test is about
        row = self.db.one("SELECT after_json FROM audit_log WHERE action='cash.float_short'")["after_json"]
        got = json.loads(row)
        self.assertEqual((got["short"], got["target"], got["float_left"]), (TARGET - 75000, TARGET, 75000))
        self.assertEqual(got["target"] - got["float_left"], got["short"])     # the row never contradicts itself
        notes = self.call("GET", "/api/notifications?limit=20")["items"]
        gap = f"{(TARGET - 75000) / 100:,.2f}"
        self.assertTrue(any(gap in n["title"] for n in notes), notes)

    def test_a_count_that_cannot_make_the_target_is_never_a_silent_zero(self):
        """Invented amounts: the drawer opens with the owner's float and the notes counted can only leave 950.00, so
        the float comes up 200.00 short — the case that used to record nothing and tell nobody."""
        self.call("POST", "/api/cash/open", 201, json={"opening_cash": TARGET})
        r = self.call("POST", "/api/cash/close", json={"shift_id": self.open_shift_id(), "float_ack": True, "denominations": {"10000": 9, "5000": 1}, "note": "عدّ الفلوس"})
        self.assertEqual((r["float_left"], r["float_short"], r["float_target"]), (95000, TARGET - 95000, TARGET))
        self.assertEqual(self.db.one("SELECT count(*) n FROM audit_log WHERE action='cash.float_short'")["n"], 1)
        notes = self.call("GET", "/api/notifications?limit=20")["items"]
        self.assertTrue(any("الفكة ناقصة" in n["title"] and "200.00" in n["title"] for n in notes), notes)

    def page(self, r):
        return self.c.get(f"/shift-report/{r['id']}", headers={"X-Requested-With": "pharm"}).text

    def test_the_report_page_the_owner_keeps_says_it_too(self):
        """A pharmacy with no printer keeps this page as its paper — and it said nothing about the gap.
        Each number is checked in its own cell: the gap under «ناقصة» and the target under «المطلوبة», never swapped."""
        self.call("POST", "/api/cash/open", 201, json={"opening_cash": 10000})
        r = self.call("POST", "/api/cash/close", json={"shift_id": self.open_shift_id(), "float_ack": True, "denominations": {"10000": 1}, "note": "نقص فكة"})
        page = self.page(r)
        short = re.search(r"⚠ الفكة للشيفت الجاي ناقصة</td>\s*<td>([\d,]+\.\d\d)</td>", page)
        target = re.search(r"الفكة المطلوبة للشيفت الجاي</td>\s*<td>([\d,]+\.\d\d)</td>", page)
        self.assertIsNotNone(short, page)
        self.assertIsNotNone(target, page)
        self.assertEqual(short.group(1), f"{(TARGET - 10000) / 100:,.2f}")   # what was missing, in its own cell
        self.assertEqual(target.group(1), f"{TARGET / 100:,.2f}")            # what the next shift needs, its own cell

    def test_a_page_of_a_shift_that_left_the_float_right_never_says_short(self):
        """A met float and a float above the target say nothing about a gap: the line is a fact, not a decoration."""
        self.call("POST", "/api/cash/open", 201, json={"opening_cash": TARGET})
        met = self.call("POST", "/api/cash/close", json={"shift_id": self.open_shift_id(), "float_ack": True, "denominations": {"10000": 11, "5000": 1}})
        self.assertEqual((met["float_left"], met["float_short"]), (TARGET, 0))
        self.assertNotIn("ناقصة", self.page(met))
        self.call("POST", "/api/cash/open", 201, json={"opening_cash": TARGET})
        over = self.call("POST", "/api/cash/close", json={"shift_id": self.open_shift_id(), "float_ack": True, "denominations": {"10000": 12, "2000": 1},
                                                          "float_left": 120000, "note": "عدّ الفلوس"})
        self.assertEqual((over["float_left"], over["float_short"]), (120000, 0))     # above the target, not short
        self.assertNotIn("ناقصة", self.page(over))

    def test_a_met_float_records_nothing(self):
        self.call("POST", "/api/cash/open", 201, json={"opening_cash": TARGET})
        r = self.call("POST", "/api/cash/close", json={"shift_id": self.open_shift_id(), "float_ack": True, "denominations": {"10000": 11, "5000": 1}})
        self.assertEqual((r["float_left"], r["float_short"]), (TARGET, 0))
        self.assertEqual(self.db.one("SELECT count(*) n FROM audit_log WHERE action='cash.float_short'")["n"], 0)
        notes = self.call("GET", "/api/notifications?limit=20")["items"]
        self.assertFalse(any("الفكة ناقصة" in n["title"] for n in notes))

    # ------------------------------------------------- the reason (section 7: confirm and write why it is short)
    # Every amount in these tests is invented for the test; the float target is the app's own default.
    def open_shift(self, opening=10000):
        self.call("POST", "/api/cash/open", 201, json={"opening_cash": opening})
        return self.call("GET", "/api/cash/current")["id"]

    def test_a_close_below_the_float_without_a_reason_is_refused_and_changes_nothing(self):
        """A short float is recorded and warned about, but the close does not pass on its own — a written reason
        comes first. The refusal lands before anything moves, so the shift is still open, the drawer still holds its
        money and nothing was written to the audit trail."""
        sid = self.open_shift()
        before = self.drawer()
        r = self.call("POST", "/api/cash/close", 409,
                      json={"shift_id": self.open_shift_id(), "denominations": {"10000": 1}, "float_ack": True})
        self.assertEqual(r["error"]["code"], "float_short_needs_reason")
        self.assertEqual(r["error"]["details"], {"short": TARGET - 10000, "target": TARGET})
        self.assertEqual(self.call("GET", "/api/cash/current")["id"], sid)                  # still the open shift
        self.assertEqual(self.call("GET", "/api/cash/current")["status"], "open")
        self.assertEqual(self.drawer(), before)                                             # no money moved
        self.assertEqual(self.db.one("SELECT count(*) n FROM cash_movements WHERE shift_id=?", (sid,))["n"], 0)
        self.assertEqual(self.db.one("SELECT count(*) n FROM audit_log WHERE entity_id=? AND action IN"
                                     " ('cash.shift_close','cash.float_short')", (sid,))["n"], 0)
        self.assertEqual(self.db.one("SELECT status FROM cash_shifts WHERE id=?", (sid,))["status"], "open")

    def test_the_reason_is_stored_on_the_shift_and_shown_in_the_report_and_on_the_paper(self):
        """The words the person closing writes are part of the record: the audit row carries them, the closing
        report gives them back, the page the owner keeps prints them and so does the 80mm copy."""
        self.open_shift()
        why = "الفكة خلصت من الدرج"
        r = self.call("POST", "/api/cash/close", json={"shift_id": self.open_shift_id(), "float_ack": True, "denominations": {"10000": 1}, "note": why})
        self.assertEqual(r["float_short"], TARGET - 10000)
        self.assertEqual(r["float_reason"], why)
        row = json.loads(self.db.one("SELECT after_json FROM audit_log WHERE action='cash.float_short'")["after_json"])
        self.assertEqual(row["reason"], why)                       # never a shortfall with no words beside it
        self.assertEqual(self.call("GET", f"/api/cash/shifts/{r['id']}")["float_reason"], why)
        page = self.page(r)
        self.assertIn("سبب النقص", page)
        self.assertIn(why, page)
        rows = docs.shift_rows("صيدلية الاختبار", CashDrawer(self.db).report(self.ctx, r["id"]),
                               rs.get(self.db, self.ctx.org_id))
        self.assertIn(("row", "سبب النقص", why), rows)

    def test_a_reason_under_three_characters_is_refused_like_a_cash_movement(self):
        """CashDrawer.movement asks for three characters before it records a payout; the close asks the same, and
        the third character is the line between refused and recorded."""
        self.open_shift()
        short = self.call("POST", "/api/cash/close", 409,
                          json={"shift_id": self.open_shift_id(), "denominations": {"10000": 1}, "note": "اب", "float_ack": True})
        self.assertEqual(short["error"]["code"], "float_short_needs_reason")
        self.assertEqual(self.db.one("SELECT status FROM cash_shifts")["status"], "open")
        blank = self.call("POST", "/api/cash/close", 409,
                          json={"shift_id": self.open_shift_id(), "denominations": {"10000": 1}, "note": "   ", "float_ack": True})
        self.assertEqual(blank["error"]["code"], "float_short_needs_reason")
        ok = self.call("POST", "/api/cash/close", json={"shift_id": self.open_shift_id(), "float_ack": True, "denominations": {"10000": 1}, "note": "فكة"})
        self.assertEqual((ok["float_short"], ok["float_reason"]), (TARGET - 10000, "فكة"))

    def test_a_met_float_needs_no_reason_at_all(self):
        """Only a short float asks for words: a close that leaves the target, or more, goes through untouched."""
        self.open_shift(TARGET)
        r = self.call("POST", "/api/cash/close", json={"shift_id": self.open_shift_id(), "float_ack": True, "denominations": {"10000": 11, "5000": 1}})
        self.assertEqual((r["float_short"], r["float_reason"]), (0, ""))

    def test_the_acknowledgement_alone_does_not_let_a_close_through(self):
        """The owner's words are a confirmation AND a written reason, so acknowledging the warning is not a way past
        it: with float_ack and no reason the close is refused exactly the same, and nothing moves."""
        self.open_shift()
        r = self.call("POST", "/api/cash/close", 409,
                      json={"shift_id": self.open_shift_id(), "denominations": {"10000": 1}, "float_ack": True})
        self.assertEqual(r["error"]["code"], "float_short_needs_reason")
        self.assertEqual(self.db.one("SELECT status FROM cash_shifts")["status"], "open")
        self.assertEqual(self.db.one("SELECT count(*) n FROM cash_movements")["n"], 0)
        ok = self.call("POST", "/api/cash/close",
                       json={"shift_id": self.open_shift_id(), "denominations": {"10000": 1}, "float_ack": True, "note": "الفكة خلصت"})
        self.assertEqual((ok["float_short"], ok["float_reason"]), (TARGET - 10000, "الفكة خلصت"))

    def test_a_written_note_is_no_substitute_for_the_confirmation(self):
        """The owner's rule (07/12): a short float needs the confirmation AND the reason, and a note written for
        another reason — a counting difference, say — used to let the close through with nobody having seen the
        warning. That same close is refused now, note and all, until float_ack comes with it; the note is then kept
        as the reason and the confirmation is recorded beside it. Invented amounts."""
        sid = self.open_shift()
        note = "فرق عد في الخزينة"
        r = self.call("POST", "/api/cash/close", 409, json={"shift_id": self.open_shift_id(), "denominations": {"10000": 1}, "note": note})
        self.assertEqual(r["error"]["code"], "float_short_needs_ack")
        self.assertEqual(r["error"]["details"], {"short": TARGET - 10000, "target": TARGET})
        self.assertEqual(self.db.one("SELECT status FROM cash_shifts WHERE id=?", (sid,))["status"], "open")
        self.assertEqual(self.db.one("SELECT count(*) n FROM cash_movements WHERE shift_id=?", (sid,))["n"], 0)
        self.assertEqual(self.db.one("SELECT count(*) n FROM audit_log WHERE action IN"
                                     " ('cash.shift_close','cash.float_short')")["n"], 0)
        ok = self.call("POST", "/api/cash/close",
                       json={"shift_id": self.open_shift_id(), "denominations": {"10000": 1}, "note": note, "float_ack": True})
        self.assertEqual((ok["float_short"], ok["float_reason"]), (TARGET - 10000, note))
        row = json.loads(self.db.one("SELECT after_json FROM audit_log WHERE action='cash.float_short'")["after_json"])
        self.assertEqual((row["reason"], row["ack"]), (note, True))

    def test_a_reason_typed_as_html_comes_back_as_text_never_as_a_tag(self):
        """The reason is the closer's own words, so it is escaped wherever it is printed: a reason that looks like a
        tag stays text on the page the owner keeps."""
        self.open_shift()
        why = "<script>alert(1)</script> الفكة ناقصة"
        r = self.call("POST", "/api/cash/close", json={"shift_id": self.open_shift_id(), "float_ack": True, "denominations": {"10000": 1}, "note": why})
        page = self.page(r)
        self.assertIn("سبب النقص", page)
        self.assertNotIn("<script>alert(1)</script>", page)                 # raw_script_in_page is False
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", page)
