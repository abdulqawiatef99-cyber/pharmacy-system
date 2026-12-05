"""Night 05/12 P1 (Codex P2 on PR 625): the two-device draft list in app/web/app.js.

A list cleared on one PC came back from the other PC's browser copy: the screen pushed its stale localStorage copy
up whenever the server answered with no lines, and a cleared list is exactly that.

The screen has no browser test harness here, so the module-level draft helpers and the load() merge block are cut
out of app.js by their markers and run under node with a stub api and stub localStorage - the same way
TestTheListCompare in test_night_p1_purchase_draft.py already runs prCanon. Synthetic data only.
"""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

APP_JS = Path(__file__).resolve().parents[1] / "app" / "web" / "app.js"

HARNESS = r"""
const fs = require("fs");
const js = fs.readFileSync(process.argv[2] || process.argv[1], "utf8");
function cut(a, b) {
  const i = js.indexOf(a);
  if (i < 0) throw new Error("marker not found: " + a);
  const j = js.indexOf(b, i);
  if (j < 0) throw new Error("end marker not found: " + b);
  return js.slice(i, j);
}
const canonSrc = cut("const prCanon = ", "\n");
const coreSrc = cut("let prPush = null", "\nasync function viewProcurement()");
const blockSrc = cut('const draft = await api("/api/procurement/draft")', "st.all = out.all_suppliers;");
const prCanon = new Function(canonSrc + "\nreturn prCanon;")();
const makeOrder = new Function("PR_RAW", "api", "prCanon", "toast", coreSrc + "\nreturn PR_ORDER;");
const runBlock = new Function("api", "PR_RAW", "prCanon", "toast", "st",
  "return (async () => {" + blockSrc + "})();");

function env(localLines) {
  const calls = [];
  const store = { v: JSON.parse(JSON.stringify(localLines)) };
  const toasts = [];
  const api = (p, opts) => {
    calls.push({ path: p, method: (opts && opts.method) || "GET", body: opts && opts.body });
    return Promise.resolve({ lines: {}, approved: null });
  };
  const PR_RAW = { get: () => JSON.parse(JSON.stringify(store.v)),
                   set: (v) => { store.v = JSON.parse(JSON.stringify(v)); } };
  const toast = (m, err) => toasts.push({ m: m, err: !!err });
  return { calls, store, toasts, api, PR_RAW, toast,
           order: makeOrder(PR_RAW, api, prCanon, toast) };
}

async function draftScenario(localLines, draft) {
  const e = env(localLines);
  const answer = (p) => {
    if (p === "/api/procurement/draft") return Promise.resolve(draft);
    return e.api(p);
  };
  const st = {};
  // the block calls api() itself; answer the draft read with the server copy under test
  const api = (p, opts) => (opts && opts.method ? e.api(p, opts) : answer(p));
  await runBlock(api, e.PR_RAW, prCanon, e.toast, st);
  return { puts: e.calls.filter((c) => c.method === "PUT").length,
           calls: e.calls.map((c) => c.method + " " + c.path),
           localAfter: e.store.v, stOrder: st.order === undefined ? null : st.order,
           toasts: e.toasts.length };
}

(async () => {
  const out = {};
  out.cleared = await draftScenario(
    { item1: { packs: 3, supplier_id: "sup" } },
    { lines: {}, updated_at: "2026-12-05T03:59:00", approved: null });
  out.never_saved = await draftScenario(
    { item1: { packs: 3, supplier_id: "sup" } },
    { lines: {}, updated_at: null, approved: null });
  out.server_has_list = await draftScenario(
    { item2: { packs: 1, supplier_id: "sup" } },
    { lines: { item1: { packs: 2, supplier_id: "sup", label: "x" } }, updated_at: "2026-12-05T03:00:00", approved: null });

  process.stdout.write(JSON.stringify(out));
})().catch((err) => { process.stderr.write(String(err && err.stack || err)); process.exit(1); });
"""


class TheDraftAcrossTwoPcs(unittest.TestCase):
    def setUp(self):
        if not shutil.which("node"):
            self.skipTest("node is not installed")
        self.js = APP_JS.read_text(encoding="utf-8")

    def run_harness(self):
        out = subprocess.run(["node", "-e", HARNESS, str(APP_JS)], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def test_a_list_cleared_on_one_pc_is_not_restored_from_the_other_pcs_copy(self):
        got = self.run_harness()["cleared"]
        self.assertEqual(got["puts"], 0, "the other PC's browser copy was pushed back up after the list was cleared: "
                         + json.dumps(got["calls"], ensure_ascii=False))
        self.assertEqual(got["localAfter"], {}, "the stale browser copy was kept instead of the server's cleared list")
        self.assertEqual(got["stOrder"], {}, "the screen kept the cleared lines in its own state")

    def test_a_list_that_never_reached_the_server_is_still_pushed_up_once(self):
        got = self.run_harness()["never_saved"]
        self.assertEqual(got["puts"], 1, "a browser-only list on a branch the server never saved was dropped")
        self.assertEqual(got["calls"], ["PUT /api/procurement/draft"])

    def test_the_server_list_still_wins_over_a_stale_browser_copy(self):
        got = self.run_harness()["server_has_list"]
        self.assertEqual(got["puts"], 0, "a stale browser copy overwrote the list saved on the server")
        self.assertEqual(got["localAfter"]["item1"]["packs"], 2)
        self.assertEqual(got["toasts"], 1, "the two copies differ and the owner was not told")


if __name__ == "__main__":
    unittest.main()
