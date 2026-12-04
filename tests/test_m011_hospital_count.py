"""M-011: approving a count never touches a hospital-owned lot and never blocks on it. Synthetic data only.

v3 adds the two Codex P2 points on PR 609: the count screen asks no shortage reason for the skipped hospital
line (no dropdown, no «اختر سبب العجز» block), and the approval summary leaves the skipped line's difference
out of the shortage and excess units. Each new test failed on v2 and passes on v3."""
import json
import shutil
import subprocess
import unittest
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from app.catalog import service as cat
from app.core.errors import Conflict, ValidationFailed
from app.inventory import service as inv
from app.inventory.counting import Counting
from app.sales.service import local_today
from tests.helpers import DBTestCase


class TestM011(DBTestCase):
    def setUp(self):
        super().setUp()
        self.cnt = Counting(self.db)
        self.i = cat.create_item(self.db, self.ctx, {"name_en": "Zetafen 100mg 20 tab", "pack_size": 1, "public_price": 1000})

    def lot(self, no, qty, owner=None):
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, self.i, no, (local_today() + timedelta(days=300)).isoformat())
            if owner:
                self.db.execute("UPDATE batches SET owner=? WHERE id=?", (owner, b))
            inv.post_movement(self.db, self.ctx, item_id=self.i, qty_delta=qty, batch_id=b,
                              movement_type="opening", unit_cost=Decimal("2"))
        return b

    def qty(self, b):
        return inv.batch_qty(self.db, self.ctx.org_id, self.ctx.branch_id, self.i, b)

    def one(self, qty_h=0, extra=None):
        h = self.lot("H1", 10, owner="hospital")
        sid = self.cnt.create(self.ctx, title="جرد", scope="items", item_ids=[self.i])
        self.cnt.record(self.ctx, sid, item_id=self.i, qty=qty_h, batch_id=h)   # recording stays allowed (rv_b7 pins it)
        return h, sid

    def test_count_by_batch_never_writes_off_hospital_lot(self):
        h, sid = self.one(0)
        self.cnt.approve(self.ctx, sid, shortage_reason="lost")
        self.assertEqual(self.qty(h), 10, "hospital lot written off as lost by a batch count")

    def test_hospital_line_skipped_not_blocking_and_reported(self):
        h, sid = self.one(0)
        p = self.lot("P1", 10)
        self.cnt.record(self.ctx, sid, item_id=self.i, qty=7, batch_id=p)
        rep = self.cnt.approve(self.ctx, sid, shortage_reason="lost")
        self.assertEqual(self.qty(h), 10)
        self.assertEqual(self.qty(p), 7)
        self.assertEqual(rep["adjustment_lines"], 1)
        self.assertEqual(len(rep["skipped_hospital_lines"]), 1)
        self.assertEqual(rep["skipped_hospital_lines"][0]["item_id"], self.i)
        self.assertEqual(rep["skipped_hospital_lines"][0]["batch_key"], h)
        self.assertIn("المستشفى", rep["skipped_hospital_message"])

    def test_hospital_surplus_not_posted(self):
        h, sid = self.one(15)
        rep = self.cnt.approve(self.ctx, sid, shortage_reason="lost")
        self.assertEqual(self.qty(h), 10)
        self.assertEqual(rep["adjustment_lines"], 0)

    def test_exact_count_of_hospital_lot_fine(self):
        h, sid = self.one(10)
        p = self.lot("P1", 10)
        self.cnt.record(self.ctx, sid, item_id=self.i, qty=10, batch_id=p)
        rep = self.cnt.approve(self.ctx, sid, shortage_reason="lost")
        self.assertEqual(self.qty(h), 10)
        self.assertEqual(self.qty(p), 10)
        self.assertEqual(len(rep["skipped_hospital_lines"]), 1)

    def test_recount_of_hospital_lot_fine(self):
        h, sid = self.one(0)
        self.cnt.record(self.ctx, sid, item_id=self.i, qty=10, batch_id=h, recount=True)
        self.cnt.approve(self.ctx, sid, shortage_reason="lost")
        self.assertEqual(self.qty(h), 10)

    def test_pharmacy_lot_count_still_works(self):
        p = self.lot("P1", 10)
        sid = self.cnt.create(self.ctx, title="جرد", scope="items", item_ids=[self.i])
        self.cnt.record(self.ctx, sid, item_id=self.i, qty=7, batch_id=p)
        rep = self.cnt.approve(self.ctx, sid, shortage_reason="lost")
        self.assertEqual(self.qty(p), 7)
        self.assertEqual(rep["skipped_hospital_lines"], [])

    # v3, point 2: the approval summary counts only the lines approval will actually post
    def test_summary_leaves_skipped_shortage_out_of_the_totals(self):
        h, sid = self.one(0)                       # hospital lot: 10 short, but never posted
        p = self.lot("P1", 10)
        self.cnt.record(self.ctx, sid, item_id=self.i, qty=7, batch_id=p)   # pharmacy lot: 3 short, posted
        v = self.cnt.variances(self.ctx, sid)
        self.assertEqual(v["summary"]["shortage_units"], 3,
                         "the summary counts the skipped hospital line's 10 units as a shortage")
        self.assertEqual(v["summary"]["excess_units"], 0)
        rep = self.cnt.approve(self.ctx, sid, shortage_reason="lost")
        self.assertEqual(rep["summary"]["shortage_units"], 3)
        self.assertEqual(rep["summary"]["excess_units"], 0)

    def test_summary_leaves_skipped_surplus_out_of_the_totals(self):
        h, sid = self.one(15)                      # hospital lot: 5 extra, but never posted
        p = self.lot("P1", 10)
        self.cnt.record(self.ctx, sid, item_id=self.i, qty=12, batch_id=p)  # pharmacy lot: 2 extra, posted
        v = self.cnt.variances(self.ctx, sid)
        self.assertEqual(v["summary"]["excess_units"], 2,
                         "the summary counts the skipped hospital line's 5 units as a surplus")
        self.assertEqual(v["summary"]["shortage_units"], 0)
        rep = self.cnt.approve(self.ctx, sid, shortage_reason="lost")
        self.assertEqual(rep["summary"]["excess_units"], 2)
        self.assertEqual(rep["summary"]["shortage_units"], 0)


JS = (Path(__file__).resolve().parents[1] / "app" / "web" / "app.js").read_text(encoding="utf-8")


def cut(start, end_after="\n}\n"):
    a = JS.index(start)
    return JS[a:JS.index(end_after, a) + len(end_after)]


class TestM011Screen(unittest.TestCase):
    """v3, point 1: the count screen asks no shortage reason for the line the server skipped. The browser code
    is cut out of app.js and run in node, as tests/test_review_324_screens_money.py does."""

    def node(self, code):
        if not shutil.which("node"):
            self.skipTest("node is not installed")
        out = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def screen(self):
        return ("const esc = (s) => String(s);\n"
                "const R = { adjust: { lost: \"تالف\", expired: \"منتهي\", other: \"أخرى\" } };\n"
                + cut("function reasonOpts(") + cut("function countSkipped(")
                + cut("function countLineStatus(") + cut("function countNeedsReason("))

    def test_skipped_hospital_line_asks_for_no_shortage_reason(self):
        out = self.node(self.screen() + """
const skipped = { item_id: "i1", batch_key: "b1", label: "Zetafen", system_qty: 10, counted: 0,
                  moves_after_count: 0, difference: -10, skipped: "hospital_batch",
                  skipped_message: "«Zetafen»: تشغيلة ملك المستشفى؛ اتسابت كما هي ولم تدخل في الاعتماد" };
const real = { item_id: "i2", batch_key: "b2", label: "Zetafen", system_qty: 10, counted: 7,
               moves_after_count: 0, difference: -3 };
console.log(JSON.stringify({
  cell: countLineStatus(skipped, R), realCell: countLineStatus(real, R),
  shortSkippedOnly: countNeedsReason([skipped], {}).length,
  shortBoth: countNeedsReason([skipped, real], {}).map((l) => l.item_id),
  shortRealWithReason: countNeedsReason([real], { "i2|b2": "lost" }).length }));
""")
        self.assertNotIn("<select", out["cell"])          # no reason dropdown on the skipped line
        self.assertIn("المستشفى", out["cell"])            # the screen says why the line is left alone
        self.assertIn("<select", out["realCell"])         # a real pharmacy shortage still asks for a reason
        self.assertEqual(out["shortSkippedOnly"], 0)      # nothing to ask -> approval is not blocked
        self.assertEqual(out["shortBoth"], ["i2"])        # only the pharmacy line needs a reason
        self.assertEqual(out["shortRealWithReason"], 0)
