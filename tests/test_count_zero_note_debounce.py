"""The count screen's pre-approval check: the zeroing note is checked once per pause, and only the newest answer counts.

Two things were wrong on the screen and both are pinned here:

1. The note field sent the check on every letter. An approver writing «مش على الرف خالص» sent fifteen checks, each one
   racing the others to paint the same box.
2. Nothing said which answer was the newest. The check that answered last won, so a slow answer to an older note could
   land after a newer one and put the button back on a stale result.

The fix keeps one number per check and drops any answer that is not the answer to the newest check, and it sends the
note's check 300 ms after the typing pauses. Every other trigger (the reason selects) still checks at once.

Synthetic data only; no pharmacy's own names, amounts or quantities.
"""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "app" / "web" / "app.js").read_text(encoding="utf-8")


def cut(start, end):
    a = JS.index(start)
    return JS[a:JS.index(end, a) + len(end)]


def listener(text, needle):
    """The whole `addEventListener(...)` call holding `needle`, from the start of its line to its semicolon."""
    at = text.index(needle)
    start = text.rindex("\n", 0, at) + 1
    depth = 0
    for i in range(text.index("(", text.index("addEventListener", at)), len(text)):
        if text[i] == "(":
            depth += 1
        elif text[i] == ")":
            depth -= 1
            if depth == 0:
                return start, text.index(";", i) + 1
    raise ValueError("unbalanced listener at %d" % at)


# the check itself, and the three listeners that ask it (all inside the count screen's own closure)
CHECK = cut("const refreshPrecheck = async () => {", "never locks the button\n      };")
LISTEN = JS[listener(JS, '$("#cntWhy")?.addEventListener("change"')[0]:
             listener(JS, '$("#cntZeroNote")?.addEventListener("input"')[1]]

HARNESS = r"""
const out = {calls: [], delays: [], painted: []};
let fields = {};
const handlers = {};
const els = {};
function elem(sel) {
  if (els[sel]) return els[sel];
  return (els[sel] = {
    _html: "", disabled: false,
    get value() { return fields[sel] === undefined ? "" : fields[sel]; },
    set value(v) { fields[sel] = v; },
    get innerHTML() { return this._html; },
    set innerHTML(v) { this._html = v; out.painted.push(v); },
    addEventListener(name, fn) { handlers[sel + "|" + name] = fn; },
    focus() {},
  });
}
const $ = (sel) => (sel && sel[0] === "#" ? elem(sel) : null);
const box = {querySelectorAll: () => [], querySelector: () => null};
// the note's timer is declared in the count screen's scope, one level above this slice of the draw
let zeroNoteTimer = null;
const id = "S1";
const v = {lines: [], summary: {uncounted_items: 2, shortage_units: 0, excess_units: 0},
           uncounted_with_stock: [{item_id: "i1:rev1"}, {item_id: "i2"}]};
function toast() {}
function countPrecheckHtml(PRE) { return "PRE:" + (PRE ? PRE.tag : "none"); }
function countNeedsReason() { return []; }
function countLargeAdjustment() { return {large: false, lines: []}; }
function countLargeMessage() { return ""; }
function prompt() { return null; }
function confirm() { return true; }

// fake timers: nothing runs until the test says the pause is over
let timers = [], tick = 0;
globalThis.setTimeout = (fn, ms) => { const t = {id: ++tick, fn: fn, ms: ms, done: false}; timers.push(t); out.delays.push(ms); return t.id; };
globalThis.clearTimeout = (tid) => { const t = timers.find((x) => x.id === tid); if (t) t.done = true; };
function runTimers() { timers.forEach((t) => { if (!t.done) { t.done = true; t.fn(); } }); }

// the answers: immediate while AUTO, handed back by the test otherwise
let AUTO = true, pending = [];
function api(path, opts = {}) {
  out.calls.push([path, opts.body]);
  if (AUTO) return Promise.resolve({blocking: [], tag: "auto"});
  return new Promise((resolve) => pending.push(resolve));
}
async function settle() { for (let i = 0; i < 50; i++) await Promise.resolve(); }

function screen() {
  let PRE = null;
  /*CHECK*/
  /*LISTEN*/
  return {refreshPrecheck: refreshPrecheck};
}

(async () => {
  const s = screen();
  fields["#cntZero"] = "zero:expired";
  fields["#cntWhy"] = "";
  // 1. the approver writes the note letter by letter: nothing is sent while the typing goes on
  for (const t of ["م", "مش", "مش ع", "مش على", "مش على الرف"]) {
    fields["#cntZeroNote"] = t;
    handlers["#cntZeroNote|input"]();
  }
  out.calls_while_typing = out.calls.length;
  out.delay = out.delays.length ? out.delays[out.delays.length - 1] : null;
  // 2. the typing pauses: one check, carrying the note as it stands now
  runTimers();
  await settle();
  out.calls_after_pause = out.calls.length;
  out.note_sent = out.calls.length ? out.calls[out.calls.length - 1][1].reason : null;

  // 3. the reason select is not a typing field: it still checks at once
  fields["#cntZero"] = "";
  fields["#cntZeroNote"] = "";
  const before = out.calls.length;
  handlers["#cntZero|change"]();
  out.select_change_calls = out.calls.length - before;

  // 4. two checks in flight, the older answer landing last: the newest answer keeps the button
  AUTO = false;
  pending = [];
  const older = s.refreshPrecheck();
  const newer = s.refreshPrecheck();
  pending[1]({blocking: [{line: "newest"}], tag: "new"});
  await settle();
  out.after_newest = {html: els["#cntPre"].innerHTML, disabled: els["#cntApprove"].disabled};
  pending[0]({blocking: [], tag: "old"});
  await Promise.all([older, newer]);
  await settle();
  out.after_older = {html: els["#cntPre"].innerHTML, disabled: els["#cntApprove"].disabled};
  out.painted_all = out.painted;
  console.log(JSON.stringify(out));
})().catch((e) => { console.error(e); process.exit(1); });
"""


def js_program():
    return HARNESS.replace("/*CHECK*/", CHECK).replace("/*LISTEN*/", LISTEN)


@unittest.skipUnless(shutil.which("node"), "Node not available")
class TestTheZeroingNoteIsCheckedOncePerPause(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        r = subprocess.run([shutil.which("node"), "-e", js_program()],
                           capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, r.stderr[-2000:]
        cls.out = json.loads(r.stdout)

    def test_the_note_does_not_check_on_every_letter(self):
        self.assertEqual(self.out["calls_while_typing"], 0,
                         "five letters sent %d checks" % self.out["calls_while_typing"])

    def test_the_check_waits_about_300_ms(self):
        self.assertIsNotNone(self.out["delay"])
        self.assertGreaterEqual(self.out["delay"], 200)
        self.assertLessEqual(self.out["delay"], 500)

    def test_one_check_after_the_pause_carries_the_note(self):
        self.assertEqual(self.out["calls_after_pause"], 1)
        self.assertEqual(self.out["note_sent"], "مش على الرف")

    def test_the_reason_select_still_checks_at_once(self):
        self.assertEqual(self.out["select_change_calls"], 1)

    def test_the_newest_answer_paints_the_screen(self):
        self.assertEqual(self.out["after_newest"]["html"], "PRE:new")
        self.assertIs(self.out["after_newest"]["disabled"], True)

    def test_an_older_answer_that_lands_last_is_dropped(self):
        self.assertEqual(self.out["after_older"]["html"], "PRE:new")
        self.assertIs(self.out["after_older"]["disabled"], True)
        self.assertNotIn("PRE:old", self.out["painted_all"])


if __name__ == "__main__":
    unittest.main()
