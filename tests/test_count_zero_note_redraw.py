"""The count report's redraw drops the zeroing note's pending check.

The note field checks the count once the typing pauses (300 ms). The report box is drawn again on the same screen
(the lot button under a line, and «تقرير الجرد» itself), and the box is emptied and filled again each time: the note
field that started the pause is gone with it. The timer it left behind still fired, from the closure of the old box,
and sent one more check nobody asked for, then painted its answer over the new box.

The fix clears the pending timer as the report is drawn. The timer lives in the count screen's own closure, not in
the draw, so the next draw can reach the one the previous draw started.

Synthetic data only; no pharmacy's own names, amounts or quantities.
"""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "app" / "web" / "app.js").read_text(encoding="utf-8")


def report_source():
    """The note's timer and the report draw, as one piece of source with its own scope around them.

    The piece starts at whichever comes first, the timer's declaration or the draw, so the timer is inside the draw
    when it is declared there and beside it when it is declared in the screen's scope, exactly as in the file.
    """
    draw = JS.index("const showVariances = async () => {")
    timer = JS.find("let zeroNoteTimer = null;")
    start = draw if timer < 0 else min(draw, timer)
    after = JS.index('$("#cntVar")?.addEventListener("click", showVariances);')
    end = JS.rindex("};", 0, after) + 2
    return JS[start:end]


HARNESS = r"""
const out = {calls: [], painted: []};
let fields = {}, handlers = {}, els = {}, timers = [], tick = 0, nth = 0;

function elem(sel) {
  if (els[sel]) return els[sel];
  return (els[sel] = {
    _html: "", className: "", disabled: false,
    get value() { return fields[sel] === undefined ? "" : fields[sel]; },
    set value(v) { fields[sel] = v; },
    get innerHTML() { return this._html; },
    set innerHTML(v) { this._html = v; out.painted.push(v); },
    addEventListener(name, fn) { handlers[sel + "|" + name] = fn; },
    querySelectorAll() { return []; },
    querySelector() { return null; },
    focus() {},
  });
}
const $ = (sel) => (sel && sel[0] === "#" ? elem(sel) : null);
const id = "S1";
const location = {hash: ""};

const VARY = {lines: [], summary: {counted_lines: 0, shortage_units: 0, excess_units: 0, uncounted_items: 0},
              uncounted_with_stock: []};
function api(path, opts = {}) {
  out.calls.push([path, opts.body || {}]);
  if (/\/variances$/.test(path)) return Promise.resolve(VARY);
  return Promise.resolve({blocking: [], tag: "c" + (++nth)});
}
function stockReasons() { return Promise.resolve({adjust: {}}); }
function countKeepLotChoices() {}
function reportTools() { return ""; }
function wireTools() {}
function esc(s) { return String(s == null ? "" : s); }
function countLotNote() { return ""; }
function countLotText() { return ""; }
function countQtyCell(x) { return String(x); }
function countDiffCell() { return ""; }
function countLineStatus() { return ""; }
function countSkipped() { return false; }
function reasonOpts() { return ""; }
function countPrecheckHtml(P) { return "PRE:" + (P ? P.tag : "none"); }
function countNeedsReason() { return []; }
function countLargeAdjustment() { return {large: false, lines: []}; }
function countLargeMessage() { return ""; }
function toast() {}
function confirm() { return true; }
function prompt() { return null; }
function Tx() { return ""; }
function N() { return ""; }

// fake timers: a scheduled check runs only when the test says the pause is over
globalThis.setTimeout = (fn, ms) => { const t = {id: ++tick, fn: fn, ms: ms, done: false}; timers.push(t); return t.id; };
globalThis.clearTimeout = (tid) => { const t = timers.find((x) => x.id === tid); if (t) t.done = true; };
function live() { return timers.filter((t) => !t.done); }
function pause() { live().forEach((t) => { t.done = true; t.fn(); }); }
async function settle() { for (let i = 0; i < 50; i++) await Promise.resolve(); }
function prechecks() { return out.calls.filter((c) => /\/precheck$/.test(c[0])); }

function screen() {
  /*SLICE*/
  return showVariances;
}

function reset() {
  fields = {}; handlers = {}; els = {}; timers = []; tick = 0; nth = 0;
  out.calls = []; out.painted = [];
}

// 1. the approver types the note, then the report is drawn again before the pause is over
async function redrawn() {
  const show = screen();
  await show();
  await settle();
  out.calls_after_first_draw = out.calls.length;
  fields["#cntZero"] = "zero:expired";
  fields["#cntZeroNote"] = "مش على الرف";
  handlers["#cntZeroNote|input"]();
  out.live_after_typing = live().length;
  out.calls_after_typing = out.calls.length;
  await show();
  await settle();
  out.calls_after_redraw = out.calls.length;
  out.live_after_redraw = live().length;
  out.html_after_redraw = els["#cntPre"].innerHTML;
  pause();
  await settle();
  out.calls_after_pause = out.calls.length;
  out.precheck_calls = prechecks().length;
  out.html_after_pause = els["#cntPre"].innerHTML;
  out.painted_after_pause = out.painted.slice();
}

// 2. the same typing with no redraw: the pause still sends its one check, carrying the note
async function typed() {
  const show = screen();
  await show();
  await settle();
  fields["#cntZero"] = "zero:expired";
  fields["#cntZeroNote"] = "مش على الرف";
  handlers["#cntZeroNote|input"]();
  pause();
  await settle();
  const pre = prechecks();
  out.typed_precheck_calls = pre.length;
  out.typed_note = pre.length ? pre[pre.length - 1][1].reason : null;
}

(async () => {
  await redrawn();
  reset();
  await typed();
  console.log(JSON.stringify(out));
})().catch((e) => { console.error(e && e.stack ? e.stack : e); process.exit(1); });
"""


def js_program():
    return HARNESS.replace("/*SLICE*/", report_source())


@unittest.skipUnless(shutil.which("node"), "Node not available")
class TestTheRedrawDropsTheNotesPendingCheck(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        r = subprocess.run([shutil.which("node"), "-e", js_program()],
                           capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, r.stderr[-2000:]
        cls.out = json.loads(r.stdout)

    def test_the_typing_leaves_one_check_waiting_and_sends_none(self):
        self.assertEqual(self.out["live_after_typing"], 1)
        self.assertEqual(self.out["calls_after_typing"], self.out["calls_after_first_draw"])

    def test_the_redraw_clears_the_check_the_old_box_left(self):
        self.assertEqual(self.out["live_after_redraw"], 0,
                         "the redraw left %d check(s) of the old box waiting" % self.out["live_after_redraw"])

    def test_the_pause_after_a_redraw_sends_nothing_extra(self):
        self.assertEqual(self.out["precheck_calls"], 2,
                         "two draws and a stale check: %d checks went out" % self.out["precheck_calls"])
        self.assertEqual(self.out["calls_after_pause"], self.out["calls_after_redraw"],
                         "the old box's timer sent a check after the redraw")

    def test_the_redraw_s_own_answer_stays_on_the_screen(self):
        self.assertEqual(self.out["html_after_redraw"], "PRE:c2")
        self.assertEqual(self.out["html_after_pause"], "PRE:c2")
        self.assertNotIn("PRE:c3", self.out["painted_after_pause"])

    def test_a_note_with_no_redraw_still_checks_once(self):
        self.assertEqual(self.out["typed_precheck_calls"], 2)
        self.assertEqual(self.out["typed_note"], "مش على الرف")


if __name__ == "__main__":
    unittest.main()
