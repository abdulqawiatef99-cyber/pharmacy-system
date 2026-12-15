"""Request (أ) from the owner (08/12/2026): an increase counted on an item that has an expired or withdrawn lot is
fixed inside the count session — the counter picks one of the item's own lots on the count screen, the line carries
it, the approval goes through, and the adjustment is posted on that lot.

Before this patch the line refused with «ألغِ الجرد ده وأعد العدّ بالتشغيلة الفعلية» and the count screen sent no
batch at all (app.js sent only item_id and qty), so an increase on such an item blocked the whole count with no way
out. Every test here fails on develop 6ef9fa0. Synthetic data only.
"""
import json
import re
import shutil
import subprocess
import tempfile
import unittest
import uuid
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from starlette.testclient import TestClient

from app.catalog import service as cat
from app.core import accounts
from app.core.errors import Conflict, NotFound, ValidationFailed
from app.db import new_id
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


class SurplusLotCase(DBTestCase):
    def setUp(self):
        super().setUp()
        self.cnt = Counting(self.db)
        self.item = cat.create_item(self.db, self.ctx, {"name_en": "Augmentin 1g 14 tab", "location": "A1"})
        self.withdrawn = cat.create_item(self.db, self.ctx, {"name_en": "Zinnat 500mg 10 tab", "location": "A2"})
        self.other = cat.create_item(self.db, self.ctx, {"name_en": "Cataflam 50mg 20 tab", "location": "B2"})
        expired = (date.today() - timedelta(days=40)).isoformat()
        later = (date.today() + timedelta(days=400)).isoformat()
        with self.db.transaction():
            self.old_lot = inv.get_or_create_batch(self.db, self.ctx, self.item, "OLD1", expired)
            self.new_lot = inv.get_or_create_batch(self.db, self.ctx, self.item, "NEW1", later)
            self.hospital_lot = inv.get_or_create_batch(self.db, self.ctx, self.item, "HOSP", later)
            self.recalled_lot = inv.get_or_create_batch(self.db, self.ctx, self.withdrawn, "REC1", later)
            self.fresh_lot = inv.get_or_create_batch(self.db, self.ctx, self.withdrawn, "NEW2", later)
            self.other_lot = inv.get_or_create_batch(self.db, self.ctx, self.other, "OTHER", later)
            for item, lot in ((self.item, self.old_lot), (self.item, self.new_lot),
                              (self.item, self.hospital_lot), (self.withdrawn, self.recalled_lot),
                              (self.withdrawn, self.fresh_lot), (self.other, self.other_lot)):
                inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=10, batch_id=lot,
                                  movement_type="opening", unit_cost=Decimal("2"))
            self.db.execute("UPDATE batches SET owner='hospital' WHERE id=?", (self.hospital_lot,))
        # a withdrawn (recalled) lot that is still in date: the second half of the owner's request
        self.db.conn.execute("PRAGMA foreign_keys=OFF")
        with self.db.transaction():
            self.db.execute("INSERT INTO recall_matches (id, org_id, notice_item_id, item_id, batch_id, match_basis,"
                            " qty_in_stock, status) VALUES (?,?,?,?,?,?,?,?)",
                            (new_id(), self.ctx.org_id, "notice-x", self.withdrawn, self.recalled_lot,
                             "batch_only", 10, "confirmed"))
        self.db.conn.execute("PRAGMA foreign_keys=ON")
        accounts.add_user(self.db, self.ctx, username="asst", full_name="a",
                          password="Assist-Pass-2026", role_code="assistant")
        self.actx = self.login("asst", "Assist-Pass-2026")

    def line(self, sid, item):
        return [r for r in self.cnt.variances(self.ctx, sid)["lines"] if r["item_id"] == item][0]

    def qty(self, item, lot):
        return inv.batch_qty(self.db, self.ctx.org_id, self.ctx.branch_id, item, lot)

    def shelf(self, item):
        return inv._item_qty(self.db, self.ctx.org_id, self.ctx.branch_id, item)


class TestAnExpiredLot(SurplusLotCase):
    def test_the_message_names_the_step_and_the_place_not_cancelling_the_count(self):
        sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.actx, sid, item_id=self.item, qty=24)          # 20 on the shelf, 4 found
        line = self.line(sid, self.item)
        self.assertEqual(line["problem"], "surplus_requires_batch")
        msg = line["problem_message"]
        for old in ("ألغِ الجرد", "أعد العدّ بالتشغيلة"):
            self.assertNotIn(old, msg)                    # the path that was named did not exist
        self.assertIn("الزيادة على تشغيلة", msg)           # the button on this very line
        self.assertIn("اعتمد", msg)                        # and what happens after it
        with self.assertRaises(Conflict) as refused:        # the approval still waits for the lot
            self.cnt.approve(self.ctx, sid)
        self.assertEqual(refused.exception.code, "count_problems")
        self.assertIn("الزيادة على تشغيلة", refused.exception.message)
        self.assertIsNone(self.db.one("SELECT 1 FROM stock_movements WHERE ref_id=?", (sid,)))

    def test_the_screen_is_offered_the_items_own_lots_with_the_expired_one_marked(self):
        sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.actx, sid, item_id=self.item, qty=24)
        choices = {b["batch_no"]: b for b in self.line(sid, self.item)["batch_choices"]}
        self.assertEqual(sorted(choices), ["NEW1", "OLD1"])                 # never the hospital's own lot
        self.assertTrue(choices["OLD1"]["expired"])
        self.assertFalse(choices["NEW1"]["expired"])
        self.assertEqual(choices["NEW1"]["qty"], 10)

    def test_the_chosen_lot_lets_the_count_through_and_takes_the_increase(self):
        sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.actx, sid, item_id=self.item, qty=24)
        got = self.cnt.assign_surplus_batch(self.ctx, sid, item_id=self.item, batch_id=self.new_lot)
        self.assertEqual(got["batch_no"], "NEW1")
        line = self.line(sid, self.item)
        self.assertNotIn("problem", line)
        self.assertEqual(line["surplus_batch"]["id"], self.new_lot)
        self.assertEqual(line["batch_no"], "NEW1")                          # printed beside the line
        report = self.cnt.approve(self.ctx, sid)
        self.assertEqual(report["adjustment_lines"], 1)
        self.assertEqual(report["surplus_lots"][0]["batch_no"], "NEW1")
        self.assertEqual(self.qty(self.item, self.new_lot), 14)             # the increase is on the chosen lot
        self.assertEqual(self.qty(self.item, self.old_lot), 10)             # the expired lot is untouched
        self.assertEqual(self.shelf(self.item), 24)                         # and the shelf matches the count
        mv = self.db.one("SELECT batch_id, qty_delta, movement_type FROM stock_movements WHERE ref_id=?", (sid,))
        self.assertEqual((mv["batch_id"], mv["qty_delta"], mv["movement_type"]),
                         (self.new_lot, 4, "adjustment"))

    def test_a_lot_that_stopped_being_the_pharmacys_asks_for_a_lot_again(self):
        sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.actx, sid, item_id=self.item, qty=24)
        self.cnt.assign_surplus_batch(self.ctx, sid, item_id=self.item, batch_id=self.new_lot)
        self.assertNotIn("problem", self.line(sid, self.item))
        with self.db.transaction():                 # the lot became the hospital's after the counter chose it
            self.db.execute("UPDATE batches SET owner='hospital' WHERE id=?", (self.new_lot,))
        line = self.line(sid, self.item)
        self.assertEqual(line["problem"], "surplus_requires_batch")
        self.assertNotIn("surplus_batch", line)
        with self.assertRaises(Conflict) as refused:        # never approved on a lot that is not ours
            self.cnt.approve(self.ctx, sid)
        self.assertEqual(refused.exception.code, "count_problems")
        self.assertIsNone(self.db.one("SELECT 1 FROM stock_movements WHERE ref_id=?", (sid,)))

    def test_a_second_choice_replaces_the_first(self):
        sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.actx, sid, item_id=self.item, qty=24)
        self.cnt.assign_surplus_batch(self.ctx, sid, item_id=self.item, batch_id=self.new_lot)
        self.cnt.assign_surplus_batch(self.ctx, sid, item_id=self.item, batch_id=self.old_lot, reason="العلب المنتهية اتعدت على الرف")
        self.cnt.approve(self.ctx, sid)
        self.assertEqual((self.qty(self.item, self.old_lot), self.qty(self.item, self.new_lot)), (14, 10))


class TestAWithdrawnLot(SurplusLotCase):
    def test_a_withdrawn_lot_in_date_needs_the_lot_too_and_the_increase_lands_on_it(self):
        sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.actx, sid, item_id=self.withdrawn, qty=23)     # 20 on the shelf, 3 found
        line = self.line(sid, self.withdrawn)
        self.assertEqual(line["problem"], "surplus_requires_batch")
        choices = {b["batch_no"]: b for b in line["batch_choices"]}
        self.assertTrue(choices["REC1"]["recalled"])
        self.assertFalse(choices["NEW2"]["recalled"])
        with self.assertRaises(Conflict):
            self.cnt.approve(self.ctx, sid)
        self.cnt.assign_surplus_batch(self.ctx, sid, item_id=self.withdrawn, batch_id=self.fresh_lot)
        self.assertNotIn("problem", self.line(sid, self.withdrawn))
        self.cnt.approve(self.ctx, sid)
        self.assertEqual(self.qty(self.withdrawn, self.fresh_lot), 13)
        self.assertEqual(self.qty(self.withdrawn, self.recalled_lot), 10)
        self.assertEqual(self.shelf(self.withdrawn), 23)


class TestTheLotMustFitTheLine(SurplusLotCase):
    def test_no_lot_is_refused(self):
        sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.actx, sid, item_id=self.item, qty=24)
        with self.assertRaises(ValidationFailed) as refused:
            self.cnt.assign_surplus_batch(self.ctx, sid, item_id=self.item, batch_id="")
        self.assertEqual(refused.exception.code, "batch_required")

    def test_the_lot_of_another_item_is_refused(self):
        sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.actx, sid, item_id=self.item, qty=24)
        with self.assertRaises(NotFound):
            self.cnt.assign_surplus_batch(self.ctx, sid, item_id=self.item, batch_id=self.other_lot)

    def test_the_hospitals_own_lot_is_refused(self):
        sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.actx, sid, item_id=self.item, qty=24)
        with self.assertRaises(Conflict) as refused:
            self.cnt.assign_surplus_batch(self.ctx, sid, item_id=self.item, batch_id=self.hospital_lot)
        self.assertEqual(refused.exception.code, "hospital_batch")

    def test_an_item_counted_by_its_lots_has_no_line_to_book(self):
        sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.actx, sid, item_id=self.item, qty=12, batch_id=self.new_lot)
        with self.assertRaises(ValidationFailed) as refused:
            self.cnt.assign_surplus_batch(self.ctx, sid, item_id=self.item, batch_id=self.old_lot)
        self.assertEqual(refused.exception.code, "no_item_level_line")

    def test_a_closed_count_takes_no_lot(self):
        sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.actx, sid, item_id=self.item, qty=24)
        self.cnt.cancel(self.ctx, sid)
        with self.assertRaises(Conflict) as refused:
            self.cnt.assign_surplus_batch(self.ctx, sid, item_id=self.item, batch_id=self.new_lot)
        self.assertEqual(refused.exception.code, "session_closed")


class TestTheCountScreenCarriesTheLot(unittest.TestCase):
    """The screen half of the request: the line offers the item's lots and sends the chosen one to the count."""

    def test_the_line_offers_the_lots_and_the_chosen_one_is_sent(self):
        self.assertIn("/api/counts/${id}/lines/batch", JS)
        self.assertIn("data-lotgo", JS)

    @unittest.skipUnless(shutil.which("node"), "Node not available")
    def test_the_english_screen_reads_the_real_lot_number_and_not_a_zero(self):
        """The lot number is a name, not a figure, so the sentence is a pattern and not a key written with 0: it has
        to translate the text the screen really shows («NEW1»), and the separator keeps one space."""
        start, end = JS.index("const I18N = {"), JS.index("const SKIP =")
        i18n = (ROOT / "app" / "web" / "i18n-en.js").read_text(encoding="utf-8")
        script = "\n".join([
            "const app = " + json.dumps(JS[start:end]) + ";",
            "const i18n = " + json.dumps(i18n) + ";",
            "const f = new Function('window', app + '\\n' + i18n + '\\n"
            "I18N.map = new Map(Object.entries(window.I18N_EN)); I18N.on = true; return trString;');",
            "const tr = f({});",
            "console.log(JSON.stringify(['NEW1 · رصيد 10', "
            "'تم: الزيادة تتسجل على تشغيلة NEW1 عند اعتماد الجرد', ' · مسحوبة'].map((s) => tr(s))));",
        ])
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "i18n_check.js"
            path.write_text(script, encoding="utf-8")
            r = subprocess.run([shutil.which("node"), str(path)], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr[-1000:])
        self.assertEqual(json.loads(r.stdout), ["NEW1 · stock 10",
                                                "Done: the increase is booked on batch NEW1 when the count is approved",
                                                " · withdrawn"])

    @unittest.skipUnless(shutil.which("node"), "Node not available")
    def test_the_line_renders_a_lot_picker_instead_of_a_dead_end(self):
        script = ("const esc = (s) => String(s ?? \"\").replace(/&/g, \"&amp;\").replace(/</g, \"&lt;\");\n"
                  + _js_function("countLotText") + "\n" + _js_function("countLotPicker") + "\n"
                  + "const line = {item_id: 'i1', problem: 'surplus_requires_batch', batch_choices: [\n"
                  + "  {id: 'b1', batch_no: 'OLD1', expiry_date: '2026-11-01', expiry_precision: 'day', qty: 10, expired: true, recalled: false},\n"
                  + "  {id: 'b2', batch_no: 'NEW1', expiry_date: '2028-01-01', expiry_precision: 'day', qty: 10, expired: false, recalled: true}]};\n"
                  + "console.log(JSON.stringify(countLotPicker(line)));")
        r = subprocess.run([shutil.which("node"), "-e", script], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr[-1000:])
        html = json.loads(r.stdout)
        self.assertIn('data-lot="i1"', html)                 # a picker on this line
        self.assertIn('data-lotgo="i1"', html)               # and the button that sends it
        self.assertIn("OLD1", html)
        self.assertIn("NEW1", html)
        self.assertIn("منتهية", html)
        self.assertIn("مسحوبة", html)
        self.assertNotIn("ألغِ الجرد", html)


class TestTheEndpoint(APICase):
    """The screen's one call, through the program's own API, as the browser makes it."""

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

    def test_the_chosen_lot_clears_the_line_and_the_approval_posts_it(self):
        sid = self.post("/api/counts", {"title": "جرد", "scope": "full"}).json()["id"]
        r = self.post(f"/api/counts/{sid}/entries", {"item_id": self.pan, "qty": 24})
        self.assertEqual(r.status_code, 200, r.text)
        v = self.c.get(f"/api/counts/{sid}/variances", headers=H).json()
        line = [x for x in v["lines"] if x["item_id"] == self.pan][0]
        self.assertEqual(line["problem"], "surplus_requires_batch")
        self.assertEqual(len(line["batch_choices"]), 2)
        r = self.post(f"/api/counts/{sid}/lines/batch", {"item_id": self.pan, "batch_id": self.new_lot})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["batch_no"], "NEW1")
        v = self.c.get(f"/api/counts/{sid}/variances", headers=H).json()
        line = [x for x in v["lines"] if x["item_id"] == self.pan][0]
        self.assertNotIn("problem", line)
        self.assertEqual(line["surplus_batch"]["batch_no"], "NEW1")
        r = self.post(f"/api/counts/{sid}/approve", {"lines_confirmation": v["lines_confirmation"]})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(inv.batch_qty(self.db, self.ctx.org_id, self.ctx.branch_id, self.pan, self.new_lot), 14)
        self.assertEqual(inv.batch_qty(self.db, self.ctx.org_id, self.ctx.branch_id, self.pan, self.old_lot), 10)

    def test_a_user_without_the_adjust_permission_is_refused(self):
        accounts.add_user(self.db, self.ctx, username="asst", full_name="a", password="Assist-Pass-2026",
                          role_code="assistant")
        sid = self.post("/api/counts", {"title": "جرد", "scope": "full"}).json()["id"]
        r = self.post(f"/api/counts/{sid}/entries", {"item_id": self.pan, "qty": 24})
        self.assertEqual(r.status_code, 200, r.text)
        a = TestClient(self.app)
        self.http_login("asst", "Assist-Pass-2026", client=a)
        r = a.post(f"/api/counts/{sid}/lines/batch", json={"item_id": self.pan, "batch_id": self.new_lot},
                   headers={**H, "Idempotency-Key": uuid.uuid4().hex})
        self.assertEqual(r.status_code, 403)                 # inventory.count alone does not book a lot
        self.assertIsNone(self.db.one("SELECT 1 FROM count_line_batches WHERE session_id=?", (sid,)))

    def test_the_hospitals_lot_is_a_conflict_the_screen_can_show(self):
        with self.db.transaction():
            self.db.execute("UPDATE batches SET owner='hospital' WHERE id=?", (self.new_lot,))
        sid = self.post("/api/counts", {"title": "جرد", "scope": "full"}).json()["id"]
        self.post(f"/api/counts/{sid}/entries", {"item_id": self.pan, "qty": 24})
        r = self.post(f"/api/counts/{sid}/lines/batch", {"item_id": self.pan, "batch_id": self.new_lot})
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (409, "hospital_batch"))


class TestTheChoiceIsThisPharmacys(SurplusLotCase):
    """Review of 715 (P1): the read of the line's lot choice and the change of it carried no org_id, so a row of
    another pharmacy that shares the session and the item would be read as this pharmacy's choice and changed in its
    place (AGENTS.md: every query touching pharmacy data filters by org_id). Both statements carry it now."""

    def capture(self, call):
        seen, real_one, real_execute = [], self.db.one, self.db.execute

        def one(sql, *a, **k):
            seen.append(("read", sql, a[0] if a else ()))
            return real_one(sql, *a, **k)

        def execute(sql, *a, **k):
            seen.append(("write", sql, a[0] if a else ()))
            return real_execute(sql, *a, **k)

        self.db.one, self.db.execute = one, execute
        try:
            call()
        finally:
            self.db.one, self.db.execute = real_one, real_execute
        return [s for s in seen if "count_line_batches" in s[1]]

    def test_the_read_of_the_choice_carries_the_org(self):
        sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.actx, sid, item_id=self.item, qty=24)
        touched = self.capture(lambda: self.cnt.assign_surplus_batch(self.ctx, sid, item_id=self.item,
                                                                    batch_id=self.new_lot))
        read = [t for t in touched if t[0] == "read"]
        self.assertEqual(len(read), 1, [t[1] for t in touched])
        self.assertIn("org_id=?", read[0][1])
        self.assertIn(self.ctx.org_id, read[0][2])

    def test_the_change_of_an_existing_choice_carries_the_org(self):
        sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.actx, sid, item_id=self.item, qty=24)
        self.cnt.assign_surplus_batch(self.ctx, sid, item_id=self.item, batch_id=self.new_lot)
        touched = self.capture(lambda: self.cnt.assign_surplus_batch(self.ctx, sid, item_id=self.item,
                                                                    batch_id=self.old_lot,
                                                                    reason="العلب المنتهية اتعدت على الرف"))
        write = [t for t in touched if t[0] == "write"]
        self.assertEqual(len(write), 1, [t[1] for t in touched])
        self.assertIn("org_id=?", write[0][1])              # the change names the pharmacy as well as the row
        self.assertIn(self.ctx.org_id, write[0][2])


class TestTwoLotsOfOneBatchNumber(SurplusLotCase):
    """Review of 715 (P2): one batch number and one expiry can be two lots at two public prices (0045's price
    variant), and the list showed two choices that read the same. Each choice carries its public price and a flag
    saying another choice reads like it, and the screen prints the price beside those two."""

    def setUp(self):
        super().setUp()
        later = (date.today() + timedelta(days=400)).isoformat()
        with self.db.transaction():
            self.cheap = inv.get_or_create_batch(self.db, self.ctx, self.item, "DUP1", later, public_price=1200)
            self.dear = inv.get_or_create_batch(self.db, self.ctx, self.item, "DUP1", later, public_price=1500)

    def test_the_two_lots_are_told_apart_by_their_public_price(self):
        sid = self.cnt.create(self.ctx, title="جرد")
        self.cnt.record(self.actx, sid, item_id=self.item, qty=24)
        choices = self.line(sid, self.item)["batch_choices"]
        dup = [c for c in choices if c["batch_no"] == "DUP1"]
        self.assertEqual(len(dup), 2)                              # both lots of that number are offered
        self.assertEqual(sorted(c["public_price"] for c in dup), [1200, 1500])
        self.assertTrue(all(c["same_lot"] for c in dup))            # and both are marked as reading alike
        single = [c for c in choices if c["batch_no"] == "NEW1"][0]
        self.assertFalse(single["same_lot"])                        # a lot on its own reads as it did


class TestTheScreenPrintsTheTwoPrices(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node not available")
    def test_two_lots_of_one_batch_number_are_printed_at_their_prices(self):
        script = ("const esc = (s) => String(s ?? \"\").replace(/&/g, \"&amp;\").replace(/</g, \"&lt;\");\n"
                  "const money = (p) => (p == null ? \"\" : (p / 100).toFixed(2));\n"
                  + _js_function("countLotText") + "\n" + _js_function("countLotPicker") + "\n"
                  + "const line = {item_id: 'i1', problem: 'surplus_requires_batch', batch_choices: [\n"
                  + "  {id: 'b1', batch_no: 'DUP1', expiry_date: '2028-01-01', expiry_precision: 'day', qty: 10,"
                  + " expired: false, recalled: false, public_price: 1200, same_lot: true},\n"
                  + "  {id: 'b2', batch_no: 'DUP1', expiry_date: '2028-01-01', expiry_precision: 'day', qty: 10,"
                  + " expired: false, recalled: false, public_price: 1500, same_lot: true},\n"
                  + "  {id: 'b3', batch_no: 'NEW1', expiry_date: '2028-01-01', expiry_precision: 'day', qty: 10,"
                  + " expired: false, recalled: false, public_price: 1500, same_lot: false}]};\n"
                  + "console.log(JSON.stringify(countLotPicker(line)));")
        r = subprocess.run([shutil.which("node"), "-e", script], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr[-1000:])
        html = json.loads(r.stdout)
        self.assertIn("سعر الجمهور 12.00 ج", html)                  # the cheap lot says its own price
        self.assertIn("سعر الجمهور 15.00 ج", html)                  # and the dear one says the other
        self.assertEqual(html.count("سعر الجمهور"), 2)              # only the two that read alike are marked
        single = html[html.index("b3") - 40:]
        self.assertNotIn("سعر الجمهور", single)                     # a lot on its own prints as it did
        self.assertEqual(html.count("<option"), 4)                 # the empty choice and the three lots
