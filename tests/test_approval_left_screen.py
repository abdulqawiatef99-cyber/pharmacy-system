"""A write that asks for approval after the person left its screen.

`api()` dropped a late GET answer when the screen had moved on (`onThisScreen()`) and let every write through, so a
403 `approval_required` that arrived after the cashier had moved opened the owner's PIN box on whatever screen was in
front of him, and approving it sent that write again from there. A write now remembers the screen it left from: no
box on another screen, no second send, and one yellow note with the owner's own sentence. On the screen the person
stayed on, the box, the approval and the retry with the same Idempotency-Key are unchanged.

That screen is the hash plus a count of the real changes of the hash (`routeRan()`), not the router's own counter:
`gsGo` runs `route()` again on the hash it is already on, which is the same screen, and a person who leaves and comes
back to the same hash is not, because the screen he comes back to was drawn from scratch.
"""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
JS = (ROOT / "app" / "web" / "app.js").read_text(encoding="utf-8")
NOTE = "العملية محتاجة موافقة وانت سبت شاشتها، افتحها تاني"      # the owner's sentence, written out here on purpose

HARNESS = """
let APPROVAL = null, ME = {}; const location = { hash: "#/pos" };
const asked = [], notes = [], keys = [];
const MODE = "%s";
const APPROVAL_LEFT_SCREEN = "%s";        // defined above toast() in app.js, so before the part cut out below
function newKey() { return "k"; }
function approvalHeaders() { return {}; }
function toast(msg, isError) { notes.push({ msg, isError: isError === undefined ? false : isError }); }
async function askApproval(details) { asked.push(details.permission); return true; }
function goTo(hash) {                     // a real change of the hash: the browser fires hashchange, route() runs
  location.hash = hash;
  navigation++;
  routeRan();
}
async function fetch(path, opts) {
  keys.push(opts.headers["Idempotency-Key"] || null);
  if (MODE === "reroute") { navigation++; routeRan(); }                        // gsGo: route() on the same hash
  if (MODE === "moved") goTo("#/customers");                                   // the person moved to another screen
  if (MODE === "returned") { goTo("#/customers"); goTo("#/pos"); }              // left, and came back to the same one
  if (keys.length === 1) return { ok: false, status: 403, json: async () => ({ error: { code: "approval_required",
      message: "الإلغاء محتاج موافقة", details: { permission: "sales.void", label: "إلغاء", challenge: "c1" } } }) };
  return { ok: true, status: 200, json: async () => ({ ok: true }) };
}
"""

RUN = """
const out = { outcome: "pending" };
api("/api/sales/s1/void", { method: "POST", body: { reason: "غلط في الصنف" } })
  .then(() => { out.outcome = "resolved"; },
        (e) => { out.outcome = "threw"; out.code = e.code || null; out.message = e.message; });
setTimeout(() => { out.asked = asked; out.notes = notes; out.sends = keys.length; out.keys = keys;
  console.log(JSON.stringify(out)); }, 250);
"""


def node_or_skip(case):
    if not shutil.which("node"):
        case.skipTest("node is not installed")


class TestWriteLeftItsScreen(unittest.TestCase):
    def run_api(self, mode):
        node_or_skip(self)
        start = JS.index("const API = { busy: 0, last: 0 };")
        end = JS.index("\n}\n", JS.index("async function api(")) + 3
        code = HARNESS % (mode, NOTE) + JS[start:end] + RUN
        out = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr[-2000:])
        return json.loads(out.stdout)

    def test_a_write_whose_approval_lands_after_the_move_opens_no_box_and_is_not_sent_again(self):
        out = self.run_api("moved")
        self.assertEqual(out["asked"], [], "the approval box opened on the screen the person moved to")
        self.assertEqual(out["sends"], 1, "the write was sent again from the other screen")
        self.assertEqual(out["notes"], [{"msg": NOTE, "isError": "warn"}], "the person got a note, and only one")

    def test_the_person_is_told_in_a_sentence_a_screen_can_tell_from_a_refusal(self):
        out = self.run_api("moved")
        self.assertEqual(out["outcome"], "threw")                       # the caller is not left waiting forever
        self.assertEqual(out["code"], "approval_left_screen")
        self.assertEqual(out["message"], NOTE)

    def test_on_the_screen_it_was_sent_from_the_box_opens_and_the_retry_keeps_its_key(self):
        out = self.run_api("same")
        self.assertEqual(out["asked"], ["sales.void"])
        self.assertEqual(out["outcome"], "resolved")
        self.assertEqual(out["sends"], 2, "the approved write was not sent again")
        self.assertEqual(out["keys"][0], out["keys"][1])                # the same write: the server replays it
        self.assertIsNotNone(out["keys"][0])
        self.assertEqual(out["notes"], [])

    def test_a_route_again_to_the_same_screen_is_still_that_screen(self):
        # gsGo calls route() on the hash it is already on: the router ran again, the person did not leave
        out = self.run_api("reroute")
        self.assertEqual(out["asked"], ["sales.void"], "the box was dropped for a redraw of the same screen")
        self.assertEqual(out["outcome"], "resolved")
        self.assertEqual(out["sends"], 2)
        self.assertEqual(out["keys"][0], out["keys"][1])
        self.assertEqual(out["notes"], [])

    def test_leaving_and_coming_back_to_the_same_hash_is_not_the_same_screen(self):
        # the box belongs to the form that asked; the screen he came back to was drawn from scratch
        out = self.run_api("returned")
        self.assertEqual(out["asked"], [], "the box opened on a screen drawn after the person came back")
        self.assertEqual(out["sends"], 1, "the write was sent again from the screen he came back to")
        self.assertEqual(out["notes"], [{"msg": NOTE, "isError": "warn"}])


class TestTheNoteIsOneYellowLine(unittest.TestCase):
    def test_the_note_is_the_owners_own_sentence(self):
        self.assertIn(f'const APPROVAL_LEFT_SCREEN = "{NOTE}";', JS)

    def test_the_note_is_defined_before_the_toast_that_uses_it(self):
        self.assertLess(JS.index(f'const APPROVAL_LEFT_SCREEN = "{NOTE}";'), JS.index("function toast(msg, isError"))

    def test_a_screen_asking_for_a_red_toast_still_shows_the_note_yellow(self):
        # the screen whose box was left behind throws this sentence, and its catch asks for a red failure:
        # toast(e.message, true). Nothing failed there, so the line stays yellow.
        node_or_skip(self)
        start = JS.index("function toast(msg, isError = false, ms = 0)")
        end = JS.index("\n}\n", start) + 3
        code = ("const el = { textContent: \"\", className: \"\", hidden: true };\n"
                "function $(sel) { return el; }\n"
                f'const APPROVAL_LEFT_SCREEN = "{NOTE}";\n'
                + JS[start:end] +
                "\ntoast(APPROVAL_LEFT_SCREEN, true);\n"
                "console.log(JSON.stringify({ cls: el.className, text: el.textContent }));\nprocess.exit(0);\n")
        out = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr[-2000:])
        got = json.loads(out.stdout)
        self.assertEqual(got, {"cls": "warn", "text": NOTE})


if __name__ == "__main__":
    unittest.main()
