"""718 (count-precheck), fix 1: two P1s from the independent review, each with a test that fails before it.

P1-1 — the screen's pre-approval check never sent the zeroing note. Approve() asks for it (the approver writes a
note of 5 characters before «تصفير الأصناف اللي ماتجردتش») and the check refuses without it, so the moment the
approver picked a zeroing reason the check came back with «تصفير الأصناف غير المجرودة يحتاج إلى سبب مكتوب» and the
button was disabled: the note could only be written inside the approval that the disabled button never reached.
The check now sends the note written on the screen, and the approval sends the same note instead of asking twice.

P1-2 — counting.py, the counter's lot choice for an item-level increase: the read of the choice and the update of
it had no org filter (app/inventory/counting.py, `assign_surplus_batch`). Every statement that touches pharmacy
data filters by org_id (AGENTS.md), and the same statement in 715 is the same statement here: one fix covers both.

Synthetic data only; no pharmacy's own names, amounts or quantities.
"""
import json
import shutil
import sqlite3
import subprocess
import unittest
from decimal import Decimal
from pathlib import Path

from app.catalog import service as cat
from app.db import new_id
from app.inventory import service as inv
from app.inventory.counting import Counting
from tests.helpers import DBTestCase

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "app" / "web" / "app.js").read_text(encoding="utf-8")


def cut(start, end):
    a = JS.index(start)
    return JS[a:JS.index(end, a) + len(end)]


# the check itself, and the approval press that follows it (both inside the count screen's own closure)
CHECK = cut("const refreshPrecheck = async () => {",
            "never locks the button\n      };")
PRESS = cut('$("#cntApprove").addEventListener("click", async () => {',
            # the press now also re-reads the report when the count changed under it (Codex audit 10/12/2026 S3):
            # the slice follows the new catch, its assertions are the same
            "if (err.code === \"count_changed\") showVariances();\n        }\n      });")

HARNESS = r"""
const out = {calls: [], prompts: []};
let fields = {};
const handlers = {};
function elem(sel) {
  return {
    get value() { return fields[sel] === undefined ? "" : fields[sel]; },
    set value(v) { fields[sel] = v; },
    get innerHTML() { return this._html || ""; }, set innerHTML(v) { this._html = v; },
    addEventListener(name, fn) { handlers[sel + "|" + name] = fn; },
    focus() {},
  };
}
const $ = (sel) => (sel && sel[0] === "#" ? elem(sel) : null);
const box = {querySelectorAll: () => [], querySelector: () => null};
const id = "S1";
const v = {lines: [], summary: {uncounted_items: 2, shortage_units: 0, excess_units: 0},
           uncounted_with_stock: [{item_id: "i1:rev1"}, {item_id: "i2"}]};
const location = {hash: ""};
async function api(path, opts = {}) { out.calls.push([path, opts.body]); return {blocking: [], warnings: []}; }
function toast() {}
function countPrecheckHtml() { return ""; }
function countNeedsReason() { return []; }
function countLargeAdjustment() { return {large: false, lines: []}; }
function countLargeMessage() { return ""; }
let ANSWER = null;
function prompt(msg) { out.prompts.push(msg); return ANSWER; }
function confirm() { return true; }
const pressedHere = () => () => true;           // he is still on the count when the answer comes
function screen() {
  let PRE = null;
  /*CHECK*/
  /*PRESS*/
  return {refreshPrecheck: refreshPrecheck, press: () => handlers["#cntApprove|click"]()};
}
const last = () => out.calls[out.calls.length - 1];
(async () => {
  const s = screen();
  // 1. zeroing chosen and the note written on the screen: the check sends that note
  fields = {"#cntZero": "zero:expired", "#cntZeroNote": "  مش على الرف خالص  ", "#cntWhy": ""};
  await s.refreshPrecheck();
  out.zero_with_note = last();
  // 2. zeroing chosen, the note still empty: nothing invented, the check keeps refusing
  fields = {"#cntZero": "zero:expired", "#cntZeroNote": "", "#cntWhy": ""};
  await s.refreshPrecheck();
  out.zero_no_note = last();
  // 3. no zeroing: no note in the request
  fields = {"#cntZero": "", "#cntZeroNote": "مش على الرف خالص", "#cntWhy": "expired"};
  await s.refreshPrecheck();
  out.no_zero = last();
  // 4. the approval with the note already written: the same note, and no second question
  fields = {"#cntZero": "zero:expired", "#cntZeroNote": "مش على الرف خالص", "#cntWhy": ""};
  ANSWER = "من البرومبت";
  await s.press();
  out.press_with_note = last();
  out.prompts_with_note = out.prompts.length;
  // 5. the approval with no note written: the question stays exactly as it was
  fields = {"#cntZero": "zero:expired", "#cntZeroNote": "", "#cntWhy": ""};
  ANSWER = "  من البرومبت  ";
  await s.press();
  out.press_prompted = last();
  out.prompts_all = out.prompts;
  console.log(JSON.stringify(out));
})().catch((e) => { console.error(e); process.exit(1); });
"""


def js_program():
    return HARNESS.replace("/*CHECK*/", CHECK).replace("/*PRESS*/", PRESS)


@unittest.skipUnless(shutil.which("node"), "Node not available")
class TestTheCheckSendsTheZeroingNote(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        r = subprocess.run([shutil.which("node"), "-e", js_program()],
                           capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, r.stderr[-2000:]
        cls.out = json.loads(r.stdout)

    def test_the_screen_offers_a_place_to_write_the_note(self):
        # without a field the approver can never write the note the check asks for before the press
        self.assertIn('id="cntZeroNote"', JS)
        self.assertLess(JS.index('id="cntZeroNote"'), JS.index("const refreshPrecheck"))

    def test_the_check_sends_the_note_when_the_approver_wrote_one(self):
        path, body = self.out["zero_with_note"]
        self.assertTrue(path.endswith("/precheck"), path)
        self.assertEqual(body["reason"], "مش على الرف خالص")      # the note, trimmed, not the raw field
        self.assertIs(body["zero_uncounted"], True)
        self.assertEqual(body["zero_reason"], "expired")
        self.assertEqual(body["uncounted_item_ids"], ["i1:rev1", "i2"])

    def test_a_missing_note_is_still_a_blocking_line(self):
        # the check must keep refusing without a note: the fix sends the note, it never invents one
        _, body = self.out["zero_no_note"]
        self.assertIsNone(body["reason"])

    def test_no_zeroing_sends_no_note(self):
        _, body = self.out["no_zero"]
        self.assertIs(body["zero_uncounted"], False)
        self.assertIsNone(body["reason"])

    def test_the_approval_sends_the_same_note_and_does_not_ask_twice(self):
        path, body = self.out["press_with_note"]
        self.assertTrue(path.endswith("/approve"), path)
        self.assertEqual(body["reason"], "مش على الرف خالص")
        self.assertEqual(self.out["prompts_with_note"], 0)

    def test_the_approval_still_asks_when_no_note_is_written(self):
        _, body = self.out["press_prompted"]
        self.assertEqual((body["reason"] or "").strip(), "من البرومبت")
        self.assertEqual(len(self.out["prompts_all"]), 1)
        self.assertIn("اكتب ملاحظة", self.out["prompts_all"][0])     # the same question, unchanged


class SurplusLotCase(DBTestCase):
    """An item with an expired lot and a fresh one, counted at item level so an increase has a lot to book."""

    def setUp(self):
        super().setUp()
        self.cnt = Counting(self.db)
        self.item = cat.create_item(self.db, self.ctx, {"name_en": "Invented item 500mg", "location": "A1"})
        with self.db.transaction():
            self.old_lot = inv.get_or_create_batch(self.db, self.ctx, self.item, "OLD1", "2026-11-01")
            self.new_lot = inv.get_or_create_batch(self.db, self.ctx, self.item, "NEW1", "2028-05-01")
            for lot in (self.old_lot, self.new_lot):
                inv.post_movement(self.db, self.ctx, item_id=self.item, qty_delta=10, batch_id=lot,
                                  movement_type="opening", unit_cost=Decimal("2"))
        self.sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.ctx, self.sid, item_id=self.item, qty=24)      # 20 on the shelf, 4 found


class TestTheLotChoiceIsThePharmacysOwn(SurplusLotCase):
    def test_the_choice_is_read_and_written_with_the_pharmacy_filter(self):
        seen = []
        real_one, real_exec = self.db.one, self.db.execute

        def one(sql, *a, **k):
            if "count_line_batches" in sql:
                seen.append(("read", sql, a[0] if a else ()))
            return real_one(sql, *a, **k)

        def execute(sql, *a, **k):
            if "count_line_batches" in sql:
                seen.append(("write", sql, a[0] if a else ()))
            return real_exec(sql, *a, **k)

        self.db.one, self.db.execute = one, execute
        try:
            self.cnt.assign_surplus_batch(self.ctx, self.sid, item_id=self.item, batch_id=self.new_lot)
        finally:
            self.db.one, self.db.execute = real_one, real_exec
        kinds = {kind for kind, _, _ in seen}
        self.assertEqual(kinds, {"read", "write"}, seen)          # the read of the choice and its update
        for kind, sql, params in seen:
            if not sql.lstrip().startswith("INSERT"):          # an insert carries org_id as a column
                self.assertIn("org_id=?", sql, f"{kind}: {sql}")
            self.assertIn(self.ctx.org_id, params, f"{kind}: {params}")

    def test_another_pharmacys_row_with_the_same_ids_is_not_rewritten(self):
        """A row of another pharmacy carrying this session's and this item's ids cannot be made through the
        program (a session belongs to one pharmacy), and the table's own unique index on (session, item) refuses
        a second row for the same pair, so the fixed call never touches that row: it writes its own row or the
        index refuses it. What this pins is the one thing that matters — the other pharmacy's choice stays as
        it was, instead of being overwritten with this pharmacy's lot."""
        other_org, other_ctx = self.second_tenant()
        other_item = cat.create_item(self.db, other_ctx, {"name_en": "Invented item 500mg", "location": "A1"})
        with self.db.transaction():
            other_lot = inv.get_or_create_batch(self.db, other_ctx, other_item, "OTH1", "2031-01-01")
            inv.post_movement(self.db, other_ctx, item_id=other_item, qty_delta=10, batch_id=other_lot,
                              movement_type="opening")
            self.db.execute("INSERT INTO count_line_batches (id, org_id, session_id, item_id, batch_key,"
                            " chosen_by, chosen_at) VALUES (?,?,?,?,?,?,?)",
                            (new_id(), other_org["org_id"], self.sid, self.item, other_lot, "someone",
                             "2026-12-08T10:00:00"))
        try:
            self.cnt.assign_surplus_batch(self.ctx, self.sid, item_id=self.item, batch_id=self.new_lot)
        except sqlite3.IntegrityError:      # the unique (session, item) index refuses the duplicate: never a write
            pass
        theirs = self.db.one("SELECT batch_key FROM count_line_batches WHERE org_id=? AND session_id=?",
                             (other_org["org_id"], self.sid))
        self.assertEqual(theirs["batch_key"], other_lot)


if __name__ == "__main__":
    unittest.main()
