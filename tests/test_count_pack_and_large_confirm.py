"""ADR-021: the counted quantity is typed in boxes and units, the difference reads in boxes and units, and a large
adjustment shows its money and asks once before approval posts it.

The defect this comes from: the count screen took the counted quantity in base units only, so a shelf counted in
boxes was read as that many base units, and one press on «اعتماد التسويات» wrote off a large shortage on stock that
had not shrunk at all. Every figure in this file is an invented example (a box of 20, a shelf of 600 base units, a
cost of 0.25 a unit); no pharmacy's own quantities, amounts or item names are here.

Nothing here changes what the stocktake stores (base units), the stock arithmetic, a permission or the approval
path: the tests pin the two things the screen now needs from the server (the item's pack on each line, and the
whole adjustment's money in piasters) and the screen's own reading of "large".
"""
import json
import re
import shutil
import subprocess
import unittest
from decimal import Decimal
from pathlib import Path

from app.catalog import service as cat
from app.core import accounts
from app.inventory import service as inv
from app.inventory.counting import Counting
from tests.helpers import DBTestCase
from tests.test_api import APICase, H

JS = (Path(__file__).resolve().parent.parent / "app" / "web" / "app.js").read_text(encoding="utf-8")


class CountPackCase(DBTestCase):
    """An item sold by the strip, 20 strips to the box, 600 strips on the shelf: an invented example."""

    def setUp(self):
        super().setUp()
        self.cnt = Counting(self.db)
        self.boxed = cat.create_item(self.db, self.ctx, {"name_en": "Invented item 500mg", "pack_size": 20,
                                                         "base_unit_name": "شريط", "pack_unit_name": "علبة"})
        self.loose = cat.create_item(self.db, self.ctx, {"name_en": "Invented roll", "pack_size": 1,
                                                         "base_unit_name": "وحدة"})
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=self.boxed, qty_delta=604, batch_id=None,
                              movement_type="opening", unit_cost=Decimal("0.25"))
            inv.post_movement(self.db, self.ctx, item_id=self.loose, qty_delta=5, batch_id=None,
                              movement_type="opening")          # no cost recorded for this one


class TestCountLinePackAndMoney(CountPackCase):
    def test_a_counted_line_carries_the_items_own_pack(self):
        sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.ctx, sid, item_id=self.boxed, qty=598)
        line = next(l for l in self.cnt.variances(self.ctx, sid)["lines"] if l["item_id"] == self.boxed)
        self.assertEqual((line["pack_size"], line["base_unit_name"], line["pack_unit_name"]), (20, "شريط", "علبة"))
        self.assertFalse(line["is_service"])

    def test_the_whole_adjustment_is_valued_in_piasters(self):
        sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.ctx, sid, item_id=self.boxed, qty=40)      # 40 strips counted where boxes were meant
        self.cnt.record(self.ctx, sid, item_id=self.loose, qty=0)       # no cost recorded on this item
        v = self.cnt.variances(self.ctx, sid)
        line = next(l for l in v["lines"] if l["item_id"] == self.boxed)
        self.assertEqual(line["difference"], -564)
        self.assertEqual(line["value"], "-141.00")                     # the money the old screen never showed
        self.assertEqual(line["value_piasters"], -14100)               # integer piasters, never a float (ADR-003)
        self.assertTrue(line["cost_known"])
        self.assertEqual(v["summary"]["shortage_value_piasters"], 14100)
        self.assertEqual(v["summary"]["excess_value_piasters"], 0)
        self.assertEqual(v["summary"]["adjustment_value_piasters"], -14100)
        self.assertTrue(v["summary"]["values_visible"])

    def test_the_money_is_read_through_the_sale_cost_rule_not_a_local_rounding(self):
        """Codex P1: this patch added its own `_piasters` helper, a second money rounding beside the approved one.
        The figure is now `cost_piasters` of the line's own cost (half up, the sale's rule), and no rounding of money
        lives in the counting module at all."""
        from app.sales.service import cost_piasters
        source = (Path(__file__).resolve().parent.parent / "app" / "inventory" / "counting.py").read_text(encoding="utf-8")
        self.assertNotIn("def _piasters", source)      # no rounding helper of its own
        self.assertIn("cost_piasters", source)
        # the only half-up rounding left in the module is the one that was already on the base commit: the import on
        # line 22 and the `value` display string at line 436, untouched by this patch. Nothing rounds money here.
        self.assertEqual(source.count("ROUND_HALF_UP"), 2)
        display = next(l for l in source.splitlines() if 'r["value"]' in l)
        self.assertIn("ROUND_HALF_UP", display)                    # ...and it is that display line, not the new figure
        value_line = next(l for l in source.splitlines() if 'r["value_piasters"]' in l)
        self.assertNotIn("ROUND_HALF_UP", value_line)
        sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.ctx, sid, item_id=self.boxed, qty=40)
        line = next(l for l in self.cnt.variances(self.ctx, sid)["lines"] if l["item_id"] == self.boxed)
        cost = Decimal(self.db.one("SELECT avg_cost FROM item_costs WHERE org_id=? AND item_id=?",
                                   (self.ctx.org_id, self.boxed))["avg_cost"])
        self.assertEqual(line["value_piasters"], cost_piasters(cost * line["difference"] * 100))

    def test_half_a_piaster_of_cost_rounds_up_and_not_down(self):
        """The rule above pins which helper the figure goes through; this one pins what the helper does with a
        fraction of a piaster. A unit cost of 0.005 with an odd difference lands exactly on half a piaster, where a
        truncation and the sale's half-up rule disagree: 3 × 0.005 = 0.015 EGP = 1.5 piasters, and half up is 2.
        Invented figures, like the rest of this file."""
        tiny = cat.create_item(self.db, self.ctx, {"name_en": "Invented ampoule", "pack_size": 1,
                                                   "base_unit_name": "أمبول"})
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=tiny, qty_delta=5, batch_id=None,
                              movement_type="opening", unit_cost=Decimal("0.005"))
        sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.ctx, sid, item_id=tiny, qty=2)          # 3 short, and the third piaster is a half
        line = next(l for l in self.cnt.variances(self.ctx, sid)["lines"] if l["item_id"] == tiny)
        cost = Decimal(self.db.one("SELECT avg_cost FROM item_costs WHERE org_id=? AND item_id=?",
                                   (self.ctx.org_id, tiny))["avg_cost"])
        self.assertEqual((line["difference"], cost), (-3, Decimal("0.005000")))
        self.assertEqual(cost * line["difference"] * 100, Decimal("-1.500000"))   # exactly half a piaster
        self.assertEqual(line["value_piasters"], -2)                # half up, the sale's rule: not int()'s -1

    def test_a_line_without_a_recorded_cost_is_named_and_left_out_of_the_money(self):
        sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.ctx, sid, item_id=self.boxed, qty=604)
        self.cnt.record(self.ctx, sid, item_id=self.loose, qty=0)
        v = self.cnt.variances(self.ctx, sid)
        line = next(l for l in v["lines"] if l["item_id"] == self.loose)
        self.assertIsNone(line["value_piasters"])
        self.assertFalse(line["cost_known"])
        self.assertEqual(v["summary"]["uncosted_lines"], 1)              # so the screen says the figure leaves it out
        self.assertEqual(v["summary"]["shortage_value_piasters"], 0)    # a count with no shortage of its own

    def test_the_money_stays_hidden_from_a_reader_without_costs_read(self):
        # a manager may approve a count (inventory.adjust) and may not see cost (costs.read): the screen says so
        # instead of printing the money, and the pack rule is what the question is built on
        accounts.add_user(self.db, self.ctx, username="mgr", full_name="m", password="Manager-Pass-2026",
                          role_code="manager")
        mctx = self.login("mgr", "Manager-Pass-2026")
        self.assertTrue(mctx.can("inventory.adjust"))
        self.assertFalse(mctx.can("costs.read"))
        sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.ctx, sid, item_id=self.boxed, qty=40)
        v = self.cnt.variances(mctx, sid)
        line = next(l for l in v["lines"] if l["item_id"] == self.boxed)
        self.assertIsNone(line["value"])
        self.assertIsNone(line["value_piasters"])
        self.assertTrue(line["cost_known"])                              # a cost exists; this reader may not see it
        self.assertFalse(v["summary"]["values_visible"])
        self.assertIsNone(v["summary"]["shortage_value_piasters"])
        self.assertIsNone(v["summary"]["adjustment_value_piasters"])

    def test_the_approval_still_posts_exactly_the_difference(self):
        # the stored model and the stock arithmetic are untouched: approval posts the base-unit difference it
        # always posted, whatever the screen asks for while counting
        sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.ctx, sid, item_id=self.boxed, qty=598)
        self.cnt.approve(self.ctx, sid, shortage_reason="lost")
        self.assertEqual(inv.stock_for_item(self.db, self.ctx, self.boxed)["total_qty"], 598)


class TestVariancesAPI(APICase):
    def test_the_screen_gets_the_pack_and_the_money_over_http(self):
        cnt = Counting(self.db)
        sid = cnt.create(self.ctx, title="جرد")
        cnt.record(self.ctx, sid, item_id=self.pan, qty=0)               # pan has pack_size 2 and no cost
        self.http_login()
        r = self.c.get(f"/api/counts/{sid}/variances")
        self.assertEqual(r.status_code, 200, r.text)
        v = r.json()
        line = next(l for l in v["lines"] if l["item_id"] == self.pan)
        self.assertEqual(line["pack_size"], 2)
        self.assertIn("value_piasters", line)
        self.assertIn("cost_known", line)
        for key in ("shortage_value_piasters", "excess_value_piasters", "adjustment_value_piasters",
                    "uncosted_lines", "values_visible"):
            self.assertIn(key, v["summary"])
        json.dumps(v)                                                    # what the screen reads is plain JSON


def js_program() -> str:
    """app.js's own reading code, cut out and run in Node: the pair, the signed reading, and the "large" rule."""
    def cut(a, b):
        return JS[JS.index(a):JS.index(b)]
    head = cut("const esc = ", "const toPiasters")
    count = cut("// ADR-021: a counted quantity and the difference", "function countLineStatus")
    skipped = cut("function countSkipped(l)", "// The problem label of one counted line")
    return head + skipped + count + r"""
const box = { pack_size: 20, base_unit_name: 'شريط', pack_unit_name: 'علبة' };
const out = {};
// the box + unit pair -> base units, and 0 is a real count
out.pair = countedQty(30, 4, 20);
out.empty = countedQty('', '', 20);          // an untouched form is not a count of zero
out.empty_spaces = countedQty('  ', undefined, 20);
out.typed_zero = countedQty('0', '', 20);    // a «0» typed by hand is a real count
out.typed_zero_unit = countedQty('', '0', 20);
out.typed_zero_arabic = countedQty('٠', '', 20);
out.zero_pair = countedQty(0, 0, 20);
out.arabic = countedQty('٣٠', '٤', 20);
out.bad = countedQty('x', '4', 20);
out.one_field = countedQty(undefined, '7', 1);
// the difference reads in the item's own boxes and units
out.signed_short = fmtStockSigned(-564, box);
out.signed_short_units = fmtStockSigned(-2, box);
out.signed_long = fmtStockSigned(564, box);
out.cells = countDiffCell({ difference: -564, pack_size: 20, base_unit_name: 'شريط' });
out.cells_one = countDiffCell({ difference: -2, pack_size: 1, base_unit_name: 'وحدة' });
out.qty_cell = countQtyCell(604, box);
// what counts as large
const line = (o) => Object.assign({ difference: 0, pack_size: 20, base_unit_name: 'شريط',
  pack_unit_name: 'علبة', value_piasters: null, cost_known: true }, o);
out.incident = countLargeLines({ lines: [line({ difference: -564, value_piasters: -14100 })] }).length;
out.small_money = countLargeLines({ lines: [line({ difference: -2, value_piasters: -60 })] }).length;
out.hundred = countLargeLines({ lines: [line({ difference: -2, value_piasters: -10000 })] }).length;
out.ninety_nine = countLargeLines({ lines: [line({ difference: -2, value_piasters: -9999 })] }).length;
out.pack_off = countLargeLines({ lines: [line({ difference: -20, cost_known: false })] }).length;
out.pack_off_less = countLargeLines({ lines: [line({ difference: -19, cost_known: false })] }).length;
// a cheap fast mover: one whole box off is 5.00 EGP, so money alone would never ask; the shelf rule must
out.cheap_box = countLargeLines({ lines: [line({ difference: -20, value_piasters: -500 })] }).length;
out.cheap_box_less = countLargeLines({ lines: [line({ difference: -19, value_piasters: -475 })] }).length;
out.small_extra = countLargeLines({ lines: [line({ difference: 2, value_piasters: 120 })] }).length;
out.small_extra_box = countLargeLines({ lines: [line({ difference: 20, value_piasters: 1200 })] }).length;
out.no_pack = countLargeLines({ lines: [line({ difference: -20, pack_size: 1, cost_known: false })] }).length;
out.no_pack_less = countLargeLines({ lines: [line({ difference: -19, pack_size: 1, cost_known: false })] }).length;
out.skipped = countLargeLines({ lines: [line({ difference: -564, value_piasters: -14100, skipped: 'hospital_batch' })] }).length;
out.nothing = countLargeAdjustment({ lines: [line({ difference: -2, value_piasters: -60 })],
  summary: { shortage_value_piasters: 60, excess_value_piasters: 0, adjustment_value_piasters: -60, uncosted_lines: 0 } }).large;
out.whole = countLargeAdjustment({ lines: [line({ difference: -2, value_piasters: -60 })],
  summary: { shortage_value_piasters: 60000, excess_value_piasters: 40000, adjustment_value_piasters: -20000,
             uncosted_lines: 0 } }).large;
// the question itself
const big = countLargeAdjustment({ lines: [line({ difference: -564, value_piasters: -14100, label: 'صنف تجريبي' })],
  summary: { shortage_value_piasters: 14100, excess_value_piasters: 0, adjustment_value_piasters: -14100, uncosted_lines: 2 } });
out.question = countLargeMessage(big, { shortage_value_piasters: 14100, excess_value_piasters: 0,
  adjustment_value_piasters: -14100, uncosted_lines: 2 });
out.zero_money = countLargeMessage({ lines: [] },
  { shortage_value_piasters: 0, excess_value_piasters: 0, adjustment_value_piasters: 0, uncosted_lines: 1 });
out.hidden = countLargeMessage({ lines: [] },
  { shortage_value_piasters: null, excess_value_piasters: null, adjustment_value_piasters: null, uncosted_lines: 0 });
console.log(JSON.stringify(out));
"""


@unittest.skipUnless(shutil.which("node"), "Node not available")
class TestCountScreenReads(unittest.TestCase):
    def setUp(self):
        r = subprocess.run([shutil.which("node"), "-e", js_program()],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        self.out = json.loads(r.stdout)

    def test_the_pair_is_base_units_and_zero_is_a_count(self):
        self.assertEqual(self.out["pair"], 604)           # 30 boxes + 4 strips (invented example)
        # an empty form is refused, never read as a counted zero: one stray Enter used to write the shelf off
        self.assertIsNone(self.out["empty"])
        self.assertIsNone(self.out["empty_spaces"])
        self.assertEqual(self.out["typed_zero"], 0)       # «مفيش على الرف» typed as 0 is a real count
        self.assertEqual(self.out["typed_zero_unit"], 0)
        self.assertEqual(self.out["typed_zero_arabic"], 0)
        self.assertEqual(self.out["zero_pair"], 0)
        self.assertEqual(self.out["arabic"], 604)         # Arabic-Indic digits are digits
        self.assertIsNone(self.out["bad"])                # a part that is not a whole number
        self.assertEqual(self.out["one_field"], 7)        # an item with no pack keeps its single field

    def test_a_shortage_reads_in_boxes_and_units(self):
        self.assertEqual(self.out["signed_short"], "−28 علبة + 4 شريط")
        self.assertEqual(self.out["signed_short_units"], "−2 شريط")
        self.assertEqual(self.out["signed_long"], "28 علبة + 4 شريط")
        self.assertIn("−28 علبة + 4 شريط", self.out["cells"])
        self.assertIn("−564 وحدة", self.out["cells"])      # the units stay under it, not instead of it
        self.assertEqual(self.out["cells_one"], "<bdi>−2 وحدة</bdi>")
        self.assertIn("30 علبة + 4 شريط", self.out["qty_cell"])

    def test_a_large_line_and_a_large_whole(self):
        self.assertEqual(self.out["incident"], 1)          # 141.00 EGP: the shape of the defect, with an invented figure
        self.assertEqual(self.out["small_money"], 0)       # 0.60 EGP
        self.assertEqual(self.out["hundred"], 1)           # exactly 100.00 EGP counts
        self.assertEqual(self.out["ninety_nine"], 0)
        self.assertEqual(self.out["pack_off"], 1)          # a whole box off, with no money to weigh it
        self.assertEqual(self.out["pack_off_less"], 0)
        # the shelf rule is independent of the money: a cheap item's whole box still opens the question
        self.assertEqual(self.out["cheap_box"], 1)         # 20 strips at 0.25 a strip = 5.00 EGP
        self.assertEqual(self.out["cheap_box_less"], 0)    # 19 strips: not a box, and far under 100 EGP
        self.assertEqual(self.out["small_extra"], 0)       # 2 extra strips, 1.20 EGP: an ordinary miscount
        self.assertEqual(self.out["small_extra_box"], 1)   # 20 extra strips is a box, even at 12.00 EGP
        self.assertEqual(self.out["no_pack"], 1)           # 20 units for an item with no pack
        self.assertEqual(self.out["no_pack_less"], 0)
        self.assertEqual(self.out["skipped"], 0)           # a hospital lot approval leaves alone
        self.assertFalse(self.out["nothing"])
        self.assertTrue(self.out["whole"])                 # 1,000 EGP over the whole adjustment

    def test_the_question_carries_the_money_of_the_whole_adjustment(self):
        q = self.out["question"]
        self.assertIn("صنف تجريبي: −28 علبة + 4 شريط (−564 وحدة)", q)
        self.assertIn("قيمة العجز: 141.00 ج", q)
        self.assertIn("وفي سطور بدون تكلفة مسجلة مش داخلة في القيمة", q)
        self.assertTrue(q.endswith("متأكد؟"))
        self.assertIn("قيمة التسوية مش ظاهرة", self.out["hidden"])   # no costs.read: said, never guessed
        self.assertIn("قيمة التسوية كلها: 0.00 ج", self.out["zero_money"])   # nothing costed: a figure, not silence


class TestApprovalGateWiring(unittest.TestCase):
    def test_the_gate_runs_before_the_approval_request(self):
        gate = JS.index("countLargeAdjustment(v)")
        post = JS.index("/api/counts/${id}/approve")
        self.assertLess(gate, post, "the large-adjustment question must come before the approval is posted")

    def test_the_approval_request_is_unchanged(self):
        # instruction 4: the approval path itself is untouched, so its body still carries only the reasons
        body = re.search(r"/api/counts/\$\{id\}/approve`, \{ method: \"POST\", body: \{([^}]*)\}", JS).group(1)
        for field in ("zero_uncounted", "reason", "reasons", "shortage_reason", "zero_reason", "uncounted_item_ids"):
            self.assertIn(field, body)
        for field in ("value_piasters", "confirm_large", "large:", "count_large"):
            self.assertNotIn(field, body)


if __name__ == "__main__":
    unittest.main()
