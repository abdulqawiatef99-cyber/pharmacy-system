"""Night 05/12 P1 (Codex P2 on PR 625): the two-device draft list in app/web/app.js.

1. A list cleared on one PC came back from the other PC's browser copy: the screen pushed its stale localStorage
   copy up whenever the server answered with no lines, and a cleared list is exactly that.
2. The decision (approve) was sent before the 500 ms deferred save of the list, so it froze the server's older
   copy instead of what was on the screen.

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
const makeOrder = new Function("PR_RAW", "api", "prCanon", "toast", coreSrc + "\nPR_ORDER.put = prPut; return PR_ORDER;");
const runBlock = new Function("api", "PR_RAW", "prCanon", "toast", "st", "saved", "prPut",
  "return (async () => {" + blockSrc + "})();");
const names = (calls) => calls.map((c) => c.method + " " + c.path);

function env(localLines, putFails) {
  const calls = [];
  const store = { v: JSON.parse(JSON.stringify(localLines)) };
  const toasts = [];
  const api = (p, opts) => {
    calls.push({ path: p, method: (opts && opts.method) || "GET", body: opts && opts.body });
    if (putFails && opts && opts.method === "PUT") return Promise.reject(new Error("offline"));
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
  const api = (p, opts) => (opts && opts.method ? e.api(p, opts)
                                               : Promise.resolve(p === "/api/procurement/draft" ? draft : null));
  const st = {};
  await runBlock(api, e.PR_RAW, prCanon, e.toast, st, true, e.order.put);   // what load() passes in: the save went through
  return { puts: e.calls.filter((c) => c.method === "PUT").length,
           calls: names(e.calls),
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

  const e = env({});
  e.order.set({ item1: { packs: 2, supplier_id: "sup" } });
  const beforeFlush = names(e.calls);
  const hasFlush = typeof e.order.flush === "function";
  const flushed = hasFlush ? await e.order.flush() : null;
  const afterFlush = names(e.calls);
  await e.api("/api/procurement/draft/approve", { method: "POST" });
  const sequence = names(e.calls);
  if (hasFlush) await e.order.flush();                  // nothing is waiting any more: it must stay quiet
  out.flush = { hasFlush, beforeFlush, afterFlush, flushed, sequence,
                afterSecondFlush: names(e.calls) };

  const f = env({}, true);
  f.order.set({ item1: { packs: 2, supplier_id: "sup" } });
  await new Promise((res) => setTimeout(res, 620));     // the 500 ms save fires on its own and fails
  const afterTimer = names(f.calls);
  const failedFlush = typeof f.order.flush === "function" ? await f.order.flush() : null;
  out.flush_failed = { hasFlush: typeof f.order.flush === "function", afterTimer, flushed: failedFlush,
                       sequence: names(f.calls) };
  process.stdout.write(JSON.stringify(out));
})().catch((err) => { process.stderr.write(String(err && err.stack || err)); process.exit(1); });
"""


def run_harness():
    out = subprocess.run(["node", "-e", HARNESS, str(APP_JS)], capture_output=True, text=True, timeout=60)
    if out.returncode != 0:
        raise AssertionError(out.stderr)
    return json.loads(out.stdout)


class TheDraftAcrossTwoPcs(unittest.TestCase):
    def setUp(self):
        if not shutil.which("node"):
            self.skipTest("node is not installed")

    def test_a_list_cleared_on_one_pc_is_not_restored_from_the_other_pcs_copy(self):
        got = run_harness()["cleared"]
        self.assertEqual(got["puts"], 0, "the other PC's browser copy was pushed back up after the list was cleared: "
                         + json.dumps(got["calls"], ensure_ascii=False))
        self.assertEqual(got["localAfter"], {}, "the stale browser copy was kept instead of the server's cleared list")
        self.assertEqual(got["stOrder"], {}, "the screen kept the cleared lines in its own state")

    def test_a_list_that_never_reached_the_server_is_still_pushed_up_once(self):
        got = run_harness()["never_saved"]
        self.assertEqual(got["puts"], 1, "a browser-only list on a branch the server never saved was dropped")
        self.assertEqual(got["calls"], ["PUT /api/procurement/draft"])

    def test_the_server_list_still_wins_over_a_stale_browser_copy(self):
        got = run_harness()["server_has_list"]
        self.assertEqual(got["puts"], 0, "a stale browser copy overwrote the list saved on the server")
        self.assertEqual(got["localAfter"]["item1"]["packs"], 2)
        self.assertEqual(got["toasts"], 1, "the two copies differ and the owner was not told")


class TheDecisionWaitsForTheSave(unittest.TestCase):
    def setUp(self):
        if not shutil.which("node"):
            self.skipTest("node is not installed")

    def test_the_decision_is_sent_after_the_deferred_save(self):
        got = run_harness()["flush"]
        self.assertTrue(got["hasFlush"], "there is no way to finish the deferred save, so approve can run first")
        self.assertEqual(got["beforeFlush"], [], "the save was no longer deferred; the test proves nothing")
        self.assertEqual(got["afterFlush"], ["PUT /api/procurement/draft"],
                         "the pending list was not saved when the decision asked for it")
        self.assertEqual(got["sequence"], ["PUT /api/procurement/draft", "POST /api/procurement/draft/approve"],
                         "the decision went before the save of the list it decides on")
        self.assertEqual(got["afterSecondFlush"], got["sequence"],
                         "a second decision saved the list again although nothing had changed")

    def test_a_save_that_failed_blocks_the_decision_instead_of_approving_the_servers_older_copy(self):
        got = run_harness()["flush_failed"]
        self.assertTrue(got["hasFlush"], "there is no way to finish the deferred save, so approve can run first")
        self.assertEqual(got["afterTimer"], ["PUT /api/procurement/draft"],
                         "the deferred save did not run on its own; the test proves nothing")
        self.assertIs(got["flushed"], False,
                      "the list never reached the server and the screen still let the decision through")
        self.assertNotIn("POST /api/procurement/draft/approve", got["sequence"],
                         "the decision was sent on top of a list the server never received")


if __name__ == "__main__":
    unittest.main()
