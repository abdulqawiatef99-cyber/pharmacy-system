"""v5-A (Codex P2 on #625, app/web/app.js:5938): load() awaited PR_ORDER.flush() and threw its answer away, so when
the save failed and the read that followed succeeded, the server's older list replaced the browser copy that still
held the unsaved edits. The answer is now kept: a save that did not reach the server leaves the screen's own list
alone and says so, instead of replacing it.

The screen has no browser test harness here, so load()'s merge block is cut out of app.js by its markers and run
under node with a stub api and stub localStorage - the same way test_night_p1_purchase_draft_ui.py runs it.
Synthetic data only.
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
const runBlock = new Function("api", "PR_RAW", "prCanon", "toast", "st", "saved",
  "return (async () => {" + blockSrc + "})();");
const names = (calls) => calls.map((c) => c.method + " " + c.path);
const EDITS = { item1: { packs: 3, supplier_id: "sup", label: "x" } };
const SERVER = { lines: { item9: { packs: 5, supplier_id: "sup", label: "y" } }, updated_at: "2026-12-05T03:00:00", approved: null };
const CLEARED = { lines: {}, updated_at: "2026-12-05T03:59:00", approved: null };

function env(localLines, putFails, draft) {
  const calls = [];
  const store = { v: JSON.parse(JSON.stringify(localLines)) };
  const toasts = [];
  let failing = putFails;
  const api = (p, opts) => {
    calls.push({ path: p, method: (opts && opts.method) || "GET", body: opts && opts.body });
    if (opts && opts.method === "PUT") return failing ? Promise.reject(new Error("offline")) : Promise.resolve({ lines: {}, approved: null });
    return Promise.resolve(p === "/api/procurement/draft" ? draft : null);
  };
  const PR_RAW = { get: () => JSON.parse(JSON.stringify(store.v)),
                   set: (v) => { store.v = JSON.parse(JSON.stringify(v)); } };
  const toast = (m, err) => toasts.push({ m: m, err: !!err });
  return { calls, store, toasts, api, PR_RAW, toast, fail: (f) => { failing = f; },
           order: makeOrder(PR_RAW, api, prCanon, toast) };
}

// one load(): the owner's edit is waiting to be saved, load() finishes that save, then reads the server's list
async function load(localLines, putFails, draft) {
  const e = env(localLines, putFails, draft);
  const st = {};
  e.order.set(e.order.get());                          // the edit that starts the deferred save
  const saved = await e.order.flush();                 // what load() awaits at its first line
  const before = e.calls.length;
  await runBlock(e.api, e.PR_RAW, prCanon, e.toast, st, saved);
  return { saved, block: names(e.calls.slice(before)),
           localAfter: e.store.v, stOrder: st.order === undefined ? null : st.order,
           toasts: e.toasts.map((t) => ({ err: t.err })), e };
}

(async () => {
  const pick = (x) => ({ saved: x.saved, block: x.block, localAfter: x.localAfter, stOrder: x.stOrder,
                         toasts: x.toasts });
  const out = {};
  out.save_failed_server_has_a_list = pick(await load(EDITS, true, SERVER));
  out.save_failed_server_cleared_its_list = pick(await load(EDITS, true, CLEARED));
  out.save_ok = pick(await load(EDITS, false, SERVER));

  const late = await load(EDITS, true, SERVER);
  late.e.fail(false);                                  // the server answers again on the next save
  out.kept_for_the_next_save = { flushed: await late.e.order.flush(),
                                 body: (late.e.calls.filter((c) => c.method === "PUT").pop() || {}).body,
                                 localAfter: late.e.store.v };
  process.stdout.write(JSON.stringify(out));
})().catch((err) => { process.stderr.write(String(err && err.stack || err)); process.exit(1); });
"""


def run_harness():
    out = subprocess.run(["node", "-e", HARNESS, str(APP_JS)], capture_output=True, text=True, timeout=60)
    if out.returncode != 0:
        raise AssertionError(out.stderr)
    return json.loads(out.stdout)


class TheScreenKeepsItsOwnListWhenTheSaveFails(unittest.TestCase):
    def setUp(self):
        if not shutil.which("node"):
            self.skipTest("node is not installed")

    def test_a_failed_save_is_not_overwritten_by_the_servers_older_list(self):
        got = run_harness()["save_failed_server_has_a_list"]
        self.assertIs(got["saved"], False, "the save did not fail, so the test proves nothing")
        self.assertEqual((got["localAfter"].get("item1") or {}).get("packs"), 3,
                         "the edits the server never received were replaced by the server's older list: "
                         + json.dumps(got["localAfter"], ensure_ascii=False))
        self.assertEqual((got["stOrder"] or {}).get("item1", {}).get("packs"), 3,
                         "the screen showed the server's list although its own edits were never saved")
        self.assertEqual(got["block"], ["GET /api/procurement/draft"],
                         "a list that was never saved was replaced or pushed again instead of being kept")
        self.assertTrue(any(t["err"] for t in got["toasts"]), "the owner was not told that saving failed")

    def test_a_failed_save_is_not_overwritten_by_a_list_cleared_on_another_pc(self):
        got = run_harness()["save_failed_server_cleared_its_list"]
        self.assertIs(got["saved"], False, "the save did not fail, so the test proves nothing")
        self.assertEqual((got["localAfter"].get("item1") or {}).get("packs"), 3,
                         "the unsaved edits were dropped because another PC cleared its list: "
                         + json.dumps(got["localAfter"], ensure_ascii=False))
        self.assertEqual((got["stOrder"] or {}).get("item1", {}).get("packs"), 3,
                         "the screen showed the empty server list although its own edits were never saved")
        self.assertTrue(any(t["err"] for t in got["toasts"]), "the owner was not told that saving failed")

    def test_a_save_that_reached_the_server_still_lets_the_server_list_win(self):
        got = run_harness()["save_ok"]
        self.assertIs(got["saved"], True, "the save did not go through, so the test proves nothing")
        self.assertEqual(got["localAfter"], {"item9": {"packs": 5, "supplier_id": "sup", "label": "y"}},
                         "the server's list no longer wins over a copy that was already saved")
        self.assertEqual(got["block"], ["GET /api/procurement/draft"])
        self.assertEqual(len(got["toasts"]), 1, "the two copies differ and the owner was not told")

    def test_the_unsaved_edits_are_still_the_ones_the_next_save_sends(self):
        got = run_harness()["kept_for_the_next_save"]
        self.assertIs(got["flushed"], True, "the save that follows never went through, so the test proves nothing")
        self.assertEqual(got["body"], {"lines": {"item1": {"packs": 3, "supplier_id": "sup", "label": "x"}}},
                         "the next save sent the server's list back instead of the owner's unsaved edits")


if __name__ == "__main__":
    unittest.main()
