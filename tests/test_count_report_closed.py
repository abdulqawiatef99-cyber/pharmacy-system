"""The lot list, «اعتماد التسويات» and the lot instruction belong to an open count (owner 09/12/2026).

The defect this comes from: the report is read on a count that is no longer open (an approved one, or one
cancelled from the list of counts), and the lot list of a line and the approval press were still drawn and
still live — every press came back «الجرد مغلق» from the server. P2-1 (owner 09/12/2026): a line whose increase
has no lot still carried the instruction «اختر التشغيلة … واعتمد الجرد» on a closed count, sending the person
to a list that is not there and to a press that is gone. The report now reads the count's own state out of the
session the variances answer already carries (v.session.status), draws neither the lot list nor the press on a
closed count, and that line keeps a neutral badge with no instruction on it. The report, its figures and its
reasons stay as they were.

Fails on develop 3a8395f. Every name, quantity and lot number here is invented; no pharmacy's own data.
"""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "app" / "web" / "app.js").read_text(encoding="utf-8")
COUNTING = (ROOT / "app" / "inventory" / "counting.py").read_text(encoding="utf-8")

STUBS = ("const esc = (s) => String(s ?? \"\").replace(/&/g, \"&amp;\").replace(/</g, \"&lt;\");\n"
         "const money = (p) => (p == null ? \"\" : (p / 100).toFixed(2));\n"
         "const reasonOpts = () => `<option value=\"r1\">سبب</option>`;\n")

# the instruction the server sends with the line, word for word as counting.py writes it: the list is on the
# line, and the approval comes after it — true of an open count only
SERVER_SAYS = ("«Panadol»: فيه تشغيلة منتهية أو مسحوبة، والزيادة لازم تتسجل على تشغيلة."
               " في سطر الصنف تحت «الزيادة على تشغيلة» اختر التشغيلة التي الزيادة عليها،"
               " وبعدها اعتمد الجرد")

# a line whose increase needs a lot (an expired lot of the item is on the shelf): the server sends the list
LINE_NEEDS_LOT = ("const line = {item_id: 'i1', difference: 4, pack_size: 1, problem: 'surplus_requires_batch',"
                  "  label: 'Panadol', problem_message: " + json.dumps(SERVER_SAYS, ensure_ascii=False) + ",\n"
                  "  batch_choices: [\n"
                  "    {id: 'b1', batch_no: 'OLD1', expiry_date: '2026-11-01', expiry_precision: 'day', qty: 10,"
                  " expired: true, recalled: false},\n"
                  "    {id: 'b2', batch_no: 'NEW1', expiry_date: '2028-01-01', expiry_precision: 'day', qty: 10,"
                  " expired: false, recalled: false}]};\n")

# a line the counter already picked a lot for: the badge, and the same list to change the choice
LINE_CHOSEN_LOT = ("const line = {item_id: 'i2', difference: 3, pack_size: 1, label: 'Panadol',\n"
                   "  surplus_batch: {id: 'b2', batch_no: 'NEW1', expiry_date: '2028-01-01', expiry_precision: 'day'},\n"
                   "  batch_choices: [\n"
                   "    {id: 'b1', batch_no: 'OLD1', expiry_date: '2026-11-01', expiry_precision: 'day', qty: 10,"
                   " expired: true, recalled: false},\n"
                   "    {id: 'b2', batch_no: 'NEW1', expiry_date: '2028-01-01', expiry_precision: 'day', qty: 10,"
                   " expired: false, recalled: false}]};\n")

# a shortage line: it keeps its own reason list, open or closed — nothing of this patch touches it
LINE_SHORTAGE = "const line = {item_id: 'i3', difference: -2, pack_size: 1, label: 'Panadol'};\n"

# the neutral badge the closed line carries instead of the instruction (the same words as app.js)
NEUTRAL_BADGE = "زيادة من غير تشغيلة"

# the press, as the report draws it on an open count and as it leaves it out on a closed one
PRESS = '${isOpen ? `<button class="btn" id="cntApprove" disabled>اعتماد التسويات</button>` : ""}'


def _js_function(name):
    m = re.search(r"function " + name + r"\(.*?\n\}", JS, re.S)
    return m.group(0) if m else None


def _run(script):
    r = subprocess.run([shutil.which("node"), "-e", script], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr[-2000:]
    return r.stdout


@unittest.skipUnless(shutil.which("node"), "Node not available")
class CountReportCase(unittest.TestCase):
    def pieces(self, *names):
        out = STUBS
        for n in names:
            js = _js_function(n)
            self.assertIsNotNone(js, f"{n} is not in app.js")
            out += js + "\n"
        return out

    def line_status(self, line_js, open_=True):
        """The report's own per-line drawing, with the count's state it is given."""
        flag = "true" if open_ else "false"
        script = (self.pieces("countSkipped", "countProblemLabel", "countLotText", "countLotPicker",
                              "countLineStatus") + line_js
                  + f"\nconsole.log(countLineStatus(line, {{adjust: {{}}}}, {flag}));")
        return _run(script)


class TestTheReportKnowsTheCountsOwnState(CountReportCase):
    def test_the_report_reads_the_state_out_of_the_session(self):
        self.assertIn('const isOpen = (v.session || {}).status === "open";', JS)

    def test_a_report_with_no_session_is_not_open(self):
        """The state is read with a fallback: a report that arrives without its session offers nothing to press."""
        expr = '(v.session || {}).status === "open"'
        self.assertIn(expr, JS)
        got = json.loads(_run(f"const v = {{}}; console.log(JSON.stringify([{expr}, "
                              f"(({{status: 'open'}}).status === 'open'), "
                              f"(({{status: 'approved'}}).status === 'open')]));"))
        self.assertEqual(got, [False, True, False])

    def test_the_server_sends_that_state_with_the_report(self):
        """The screen reads v.session: the report's own answer has to carry the session, status and all."""
        self.assertIn('"session": s, "lines": out', COUNTING)


class TestAnOpenCountDrawsThem(CountReportCase):
    def test_the_approval_press_is_drawn(self):
        self.assertIn(PRESS, JS)
        self.assertEqual(JS.count('id="cntApprove"'), 1)     # one press, and only inside that condition

    def test_the_lot_list_is_drawn_on_a_line_that_needs_one(self):
        html = self.line_status(LINE_NEEDS_LOT, True)
        self.assertIn('data-lot="i1"', html)
        self.assertIn('data-lotgo="i1"', html)
        self.assertIn("اختر التشغيلة التي عليها الزيادة", html)
        self.assertIn("OLD1", html)
        self.assertIn("NEW1", html)

    def test_the_lot_list_is_drawn_on_a_line_that_already_has_a_lot(self):
        html = self.line_status(LINE_CHOSEN_LOT, True)
        self.assertIn("الزيادة على التشغيلة المختارة", html)
        self.assertIn("الزيادة تتسجل على التشغيلة عند اعتماد الجرد", html)   # the promise of the approval
        self.assertIn('data-lot="i2"', html)
        self.assertIn('data-lotgo="i2"', html)

    def test_a_line_drawn_without_the_state_is_drawn_as_an_open_one(self):
        """The state is a third argument with a default: an older caller draws what it drew before."""
        html = _run(self.pieces("countSkipped", "countProblemLabel", "countLotText", "countLotPicker",
                                "countLineStatus") + LINE_NEEDS_LOT
                    + "\nconsole.log(countLineStatus(line, {adjust: {}}));")
        self.assertIn('data-lot="i1"', html)


class TestAClosedCountDrawsNeither(CountReportCase):
    def test_the_lot_list_is_not_drawn_on_a_line_that_needs_one(self):
        html = self.line_status(LINE_NEEDS_LOT, False)
        self.assertNotIn("data-lot=", html)
        self.assertNotIn("data-lotgo=", html)
        self.assertNotIn("<select", html)
        self.assertNotIn("<option", html)

    def test_the_instruction_is_not_drawn_on_a_closed_count(self):
        """P2-1: no «اختر التشغيلة … واعتماد» on a closed count — neither the list's own words nor the server's."""
        html = self.line_status(LINE_NEEDS_LOT, False)
        self.assertNotIn("اختر التشغيلة", html)
        self.assertNotIn("اعتمد", html)
        self.assertNotIn("اعتماد الجرد", html)
        self.assertNotIn("الزيادة على تشغيلة", html)      # where the server's message sends him

    def test_the_line_keeps_a_neutral_badge_with_no_instruction(self):
        html = self.line_status(LINE_NEEDS_LOT, False)
        self.assertIn(f'<span class="badge">{NEUTRAL_BADGE}</span>', html)
        self.assertNotIn("badge b-err", html)             # not the red «مشكلة في السطر» badge
        self.assertNotIn("title=", html)                  # and no tooltip carrying the server's message
        self.assertNotIn("مشكلة في السطر", html)

    def test_the_lot_list_is_not_drawn_on_a_line_that_already_has_a_lot(self):
        html = self.line_status(LINE_CHOSEN_LOT, False)
        self.assertNotIn("data-lot=", html)
        self.assertNotIn("data-lotgo=", html)
        self.assertIn("الزيادة على التشغيلة المختارة", html)   # where the increase went is still on the line
        self.assertNotIn("عند اعتماد الجرد", html)              # a closed count has no approval left to wait for

    def test_a_shortage_line_keeps_its_own_reason_list(self):
        """Only the lot list and the press go: the reason a shortage was written off with is the report's."""
        html = self.line_status(LINE_SHORTAGE, False)
        self.assertIn('data-why="i3|"', html)
        self.assertNotIn("data-lot", html)


class TestTheReportUsesThatState(CountReportCase):
    def test_the_lines_are_drawn_with_it(self):
        self.assertIn("countLineStatus(l, R, isOpen)", JS)

    def test_the_press_that_was_not_drawn_has_no_listener(self):
        """Without the guard a closed count's report throws on a button that is not there."""
        self.assertIn('if ($("#cntApprove")) $("#cntApprove").addEventListener("click"', JS)


if __name__ == "__main__":
    unittest.main()
