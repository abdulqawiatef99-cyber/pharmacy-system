"""Codex P2 on #675: srCap() stored the cap answer on the line without binding it to the supplier (or the batch) it
was asked about, and without the request guard srPropose() already had. Switching supplier or batch while a cap
request was out let the older answer land last: supplier B selected, showing A's box price and A's limit, and the
save handler could refuse a valid B return against A's smaller left_units. This runs the program's own srCap()
from app.js in node, with a fake screen, a fake api and controlled timing, so the rule is checked as code.
Synthetic data only."""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app" / "web" / "app.js"


def _fn() -> str:
    src = APP.read_text(encoding="utf-8")
    m = re.search(r"^async function srCap\(.*?^\}", src, re.S | re.M)
    if not m:
        raise AssertionError("srCap is not in app.js")
    return m.group(0)


HARNESS = """
const ME = { permissions: ["purchases.return_by_box"] };
const SR = { gen: 0, busy: false };
const els = { "#srSup": { value: "" } };
const $ = (s) => els[s];
let pending = [];
function api(url) { return new Promise((resolve, reject) => pending.push({ url, resolve, reject })); }
const line = () => ({ item: { id: "I1" }, batch_id: "B1", cap: null });
const capOf = (l) => (l.cap ? l.cap.left_units : null);
"""

CASES = """
(async () => {
  const out = {};
  pending = [];
  // 1. the supplier changes while A's answer is still out; B answers first and A lands last
  let l = line(); els["#srSup"].value = "A"; SR.gen = 1;
  const a = srCap(l);
  els["#srSup"].value = "B"; SR.gen = 2;
  const b = srCap(l);
  pending[1].resolve({ left_units: 200, box_value: 3200 }); await b;
  out.afterB = capOf(l);
  pending[0].resolve({ left_units: 20, box_value: 400 }); await a;
  out.afterLateA = capOf(l);
  out.supOfCap = l.capSup === undefined ? null : l.capSup;
  out.urlA = pending[0].url;

  pending = [];
  // 2. a late failure for the old supplier must not clear the new supplier's cap
  l = line(); els["#srSup"].value = "A"; SR.gen = 3;
  const c = srCap(l);
  els["#srSup"].value = "B"; SR.gen = 4;
  const d = srCap(l);
  pending[1].resolve({ left_units: 150 }); await d;
  pending[0].reject(new Error("old supplier failed")); await c;
  out.afterLateFailure = capOf(l);

  pending = [];
  // 3. the batch changes, the supplier does not
  l = line(); els["#srSup"].value = "A"; SR.gen = 5;
  const e = srCap(l);
  l.batch_id = "B2";
  const f = srCap(l);
  pending[1].resolve({ left_units: 80 }); await f;
  pending[0].resolve({ left_units: 10 }); await e;
  out.afterBatch = capOf(l);

  pending = [];
  // 4. two asks on the same supplier and batch: the later one owns the line
  l = line(); els["#srSup"].value = "A"; SR.gen = 6;
  const g = srCap(l), h = srCap(l);
  pending[1].resolve({ left_units: 5 }); await h;
  pending[0].resolve({ left_units: 9 }); await g;
  out.latestWins = capOf(l);

  pending = [];
  // 5. the supplier changes and nothing is asked again: the old answer is still not read for the new supplier
  l = line(); els["#srSup"].value = "A"; SR.gen = 7;
  const i = srCap(l);
  els["#srSup"].value = "B";
  pending[0].resolve({ left_units: 33 }); await i;
  out.noAskAfterChange = capOf(l);

  console.log(JSON.stringify(out));
})();
"""


@unittest.skipIf(shutil.which("node") is None, "Node not available")
class TestCapRace(unittest.TestCase):
    def results(self):
        script = _fn() + "\n" + HARNESS + CASES
        out = subprocess.run([shutil.which("node"), "-e", script], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def test_only_the_latest_answer_for_the_current_supplier_and_batch_reaches_the_line(self):
        r = self.results()
        self.assertEqual(r["afterB"], 200)
        self.assertEqual(r["afterLateA"], 200)         # A's late answer never overwrites B's
        self.assertEqual(r["supOfCap"], "B")           # the cap on the line says which supplier it belongs to
        self.assertEqual(r["afterLateFailure"], 150)   # an old failure does not clear the new supplier's cap
        self.assertEqual(r["afterBatch"], 80)          # the old batch's answer is dropped too
        self.assertEqual(r["latestWins"], 5)           # two asks, same key: the later one wins
        self.assertIsNone(r["noAskAfterChange"])       # a changed supplier is never answered with the old cap

    def test_the_cap_request_carries_the_supplier_and_the_batch_it_is_for(self):
        r = self.results()
        self.assertIn("supplier=A", r["urlA"])
        self.assertIn("batch=B1", r["urlA"])
