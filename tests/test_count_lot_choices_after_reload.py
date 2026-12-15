"""The lot list stays on the surplus line, with the chosen lot marked, after the choice and after a reload
(owner 09/12/2026, batch 3, item 1).

The defect this comes from: the server sent a line's `batch_choices` only while no lot was chosen yet, so once the
counter picked a lot the list left the payload for good. The count screen draws the list only when the line carries
it, so after the report read itself again — or after F5, or coming back to the count screen — the line came back
with the badge alone and the lot could be neither read nor changed.

The line now carries its list every time it carries an increase, with the chosen lot marked inside it.

Fails on develop e2b40613. Every name, quantity and lot number here is invented; no pharmacy's own data.
"""
import json
import re
import shutil
import subprocess
import unittest
import uuid
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from app.catalog import service as cat
from app.inventory import service as inv
from app.inventory.counting import Counting
from tests.helpers import DBTestCase
from tests.test_api import APICase, H

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "app" / "web" / "app.js").read_text(encoding="utf-8")


def _js_function(name: str) -> str:
    m = re.search(r"function " + name + r"\(.*?\n\}", JS, re.S)
    assert m, f"{name} is not in app.js"
    return m.group(0)


class LotCase(DBTestCase):
    def setUp(self):
        super().setUp()
        self.cnt = Counting(self.db)
        self.item = cat.create_item(self.db, self.ctx, {"name_en": "Augmentin 1g 14 tab", "location": "A1"})
        expired = (date.today() - timedelta(days=40)).isoformat()
        later = (date.today() + timedelta(days=400)).isoformat()
        with self.db.transaction():
            self.old_lot = inv.get_or_create_batch(self.db, self.ctx, self.item, "OLD1", expired)
            self.new_lot = inv.get_or_create_batch(self.db, self.ctx, self.item, "NEW1", later)
            for lot in (self.old_lot, self.new_lot):
                inv.post_movement(self.db, self.ctx, item_id=self.item, qty_delta=10, batch_id=lot,
                                  movement_type="opening", unit_cost=Decimal("2"))

    def line(self, sid, counter=None):
        report = (counter or self.cnt).variances(self.ctx, sid)
        return [r for r in report["lines"] if r["item_id"] == self.item][0]

    def counted(self):
        """A count of 24 on a shelf of 20: a surplus of 4 on an item that has an expired lot."""
        sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.ctx, sid, item_id=self.item, qty=24)
        return sid

    def marked(self, line):
        return [b["batch_no"] for b in line["batch_choices"] if b.get("chosen")]


class TestTheChosenLotStaysOnTheLine(LotCase):
    def test_the_list_stays_and_the_chosen_lot_is_marked(self):
        sid = self.counted()
        self.cnt.assign_surplus_batch(self.ctx, sid, item_id=self.item, batch_id=self.new_lot)
        line = self.line(sid)
        self.assertNotIn("problem", line)                                   # the line is settled, as it was
        self.assertEqual(line["surplus_batch"]["id"], self.new_lot)
        self.assertEqual(sorted(b["batch_no"] for b in line["batch_choices"]), ["NEW1", "OLD1"])
        self.assertEqual(self.marked(line), ["NEW1"])                       # the chosen lot, and only it

    def test_the_list_and_the_mark_are_still_there_after_the_count_is_saved(self):
        sid = self.counted()
        self.cnt.assign_surplus_batch(self.ctx, sid, item_id=self.item, batch_id=self.new_lot)
        self.cnt.approve(self.ctx, sid)                                     # the count is saved and the stock posted
        line = self.line(sid)
        self.assertEqual(sorted(b["batch_no"] for b in line["batch_choices"]), ["NEW1", "OLD1"])
        self.assertEqual(self.marked(line), ["NEW1"])

    def test_a_second_choice_moves_the_mark_and_keeps_one_list(self):
        sid = self.counted()
        self.cnt.assign_surplus_batch(self.ctx, sid, item_id=self.item, batch_id=self.new_lot)
        self.cnt.assign_surplus_batch(self.ctx, sid, item_id=self.item, batch_id=self.old_lot, reason="العلب المنتهية اتعدت على الرف")
        line = self.line(sid)
        self.assertEqual(len(line["batch_choices"]), 2)                     # no list per choice, one list
        self.assertEqual(self.marked(line), ["OLD1"])

    def test_a_reloaded_screen_reads_the_same_list_and_the_same_mark(self):
        """The screen keeps nothing of its own across a reload: a new read of the count is all it has after F5."""
        sid = self.counted()
        self.cnt.assign_surplus_batch(self.ctx, sid, item_id=self.item, batch_id=self.new_lot)
        first = self.line(sid)
        again = self.line(sid, counter=Counting(self.db))
        self.assertEqual([b["id"] for b in again["batch_choices"]], [b["id"] for b in first["batch_choices"]])
        self.assertEqual(self.marked(again), ["NEW1"])

    @unittest.skipUnless(shutil.which("node"), "Node not available")
    def test_the_reloaded_screen_draws_the_list_with_the_chosen_lot_selected(self):
        """After a reload the screen holds nothing of its own: it draws the line the server sent, so the chosen lot
        has to come out selected in the list the line carries."""
        sid = self.counted()
        self.cnt.assign_surplus_batch(self.ctx, sid, item_id=self.item, batch_id=self.new_lot)
        line = self.line(sid, counter=Counting(self.db))                    # a fresh read, as a reloaded screen makes
        drawn = {"item_id": line["item_id"], "difference": line["difference"],
                 "surplus_batch": line["surplus_batch"], "batch_choices": line["batch_choices"]}
        script = ("const esc = (s) => String(s ?? \"\").replace(/&/g, \"&amp;\").replace(/</g, \"&lt;\");\n"
                  "const money = (p) => (p == null ? \"\" : (p / 100).toFixed(2));\n"
                  + _js_function("countLotText") + "\n" + _js_function("countLotPicker") + "\n"
                  + "const line = " + json.dumps(drawn, ensure_ascii=False) + ";\n"
                  + "console.log(JSON.stringify(countLotPicker(line)));")
        r = subprocess.run([shutil.which("node"), "-e", script], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr[-1000:])
        html = json.loads(r.stdout)
        self.assertIn(f'value="{self.new_lot}" selected', html)             # the lot the counter picked
        self.assertIn("NEW1", html)
        self.assertIn("OLD1", html)                                        # and the other lot is still offered
        self.assertEqual(html.count("<option"), 3)                         # the empty choice and the item's two lots

    def test_a_line_with_no_choice_yet_carries_its_list_and_no_mark(self):
        sid = self.counted()
        line = self.line(sid)
        self.assertEqual(line["problem"], "surplus_requires_batch")
        self.assertEqual(len(line["batch_choices"]), 2)
        self.assertEqual(self.marked(line), [])                             # nothing is marked before a choice


class TestTheScreenCallReadsTheSameList(APICase):
    """The screen's own call, through the program's API, as the browser makes it — twice, the second time as after
    a reload: the list comes back with the chosen lot marked both times."""

    def setUp(self):
        super().setUp()
        self.http_login()
        expired = (date.today() - timedelta(days=40)).isoformat()
        with self.db.transaction():
            self.old_lot = inv.get_or_create_batch(self.db, self.ctx, self.pan, "OLD1", expired)
            self.new_lot = inv.get_or_create_batch(self.db, self.ctx, self.pan, "NEW1", "2029-01-01")
            for lot in (self.old_lot, self.new_lot):
                inv.post_movement(self.db, self.ctx, item_id=self.pan, qty_delta=10, batch_id=lot,
                                  movement_type="opening", unit_cost=Decimal("2"))

    def post(self, path, body=None):
        return self.c.post(path, json=body or {}, headers={**H, "Idempotency-Key": uuid.uuid4().hex})

    def read(self, sid):
        v = self.c.get(f"/api/counts/{sid}/variances", headers=H)
        self.assertEqual(v.status_code, 200, v.text)
        return [x for x in v.json()["lines"] if x["item_id"] == self.pan][0]

    def marked(self, line):
        return [b["batch_no"] for b in line["batch_choices"] if b.get("chosen")]

    def test_the_list_and_the_mark_survive_the_screen_reading_the_count_again(self):
        sid = self.post("/api/counts", {"title": "جرد", "scope": "full"}).json()["id"]
        self.assertEqual(self.post(f"/api/counts/{sid}/entries", {"item_id": self.pan, "qty": 24}).status_code, 200)
        self.assertEqual(self.marked(self.read(sid)), [])                   # offered, nothing marked yet
        r = self.post(f"/api/counts/{sid}/lines/batch", {"item_id": self.pan, "batch_id": self.new_lot})
        self.assertEqual(r.status_code, 200, r.text)
        for _ in range(2):                                                  # the report, then the reloaded screen
            line = self.read(sid)
            self.assertEqual(len(line["batch_choices"]), 2)
            self.assertEqual(self.marked(line), ["NEW1"])
            self.assertEqual(line["surplus_batch"]["batch_no"], "NEW1")


if __name__ == "__main__":
    unittest.main()
