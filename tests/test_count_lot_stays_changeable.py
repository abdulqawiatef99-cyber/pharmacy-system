"""The lot picked for an increase stays changeable on the count screen until the approval (owner 09/12/2026).

The defect this comes from: the counter picked a lot for an item-level increase, the line replaced its list with
the badge «الزيادة على التشغيلة المختارة», and the lot could not be changed any more before «اعتماد التسويات» —
the report re-reads itself after every choice and the server sends the item's lots only while no lot is chosen
yet, so the list was gone for good. The line now keeps the list on it with the chosen lot selected.

The screen used to hold a copy of the list per count and item (`COUNT_LOT_CHOICES`) and put it back on a line
that came back without one. The server now sends `batch_choices` with every line that carries an increase, the
chosen lot marked inside it, so that copy is gone: the list a line carries from the server is the only list the
screen draws. The four cases below are the same four cases, read from that source instead of from the copy; they
fail on 3833ad4e (the server patch alone, with the screen's own copy still in place) and pass once it is gone.

Fails on develop 26833cf. Every name, quantity and lot number here is invented; no pharmacy's own data.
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
         "const money = (p) => (p == null ? \"\" : (p / 100).toFixed(2));\n")

LINE = ("const line = {item_id: 'i1', difference: 4, pack_size: 1,\n"
        "  surplus_batch: {id: 'b2', batch_no: 'NEW1', expiry_date: '2028-01-01', expiry_precision: 'day'},\n"
        "  batch_choices: [\n"
        "    {id: 'b1', batch_no: 'OLD1', expiry_date: '2026-11-01', expiry_precision: 'day', qty: 10,"
        " expired: true, recalled: false},\n"
        "    {id: 'b2', batch_no: 'NEW1', expiry_date: '2028-01-01', expiry_precision: 'day', qty: 10,"
        " expired: false, recalled: false}]};\n")


def _js_function(name):
    m = re.search(r"function " + name + r"\(.*?\n\}", JS, re.S)
    assert m, f"{name} is not in app.js"
    return m.group(0)


def _run(script):
    r = subprocess.run([shutil.which("node"), "-e", script], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr[-2000:]
    return json.loads(r.stdout)


def _line(choices, chosen=None):
    """One line as the server sends it: its `batch_choices`, and the lot already chosen, marked inside the list."""
    lots = [{"id": bid, "batch_no": no, "expiry_date": "2028-01-01", "expiry_precision": "day", "qty": 10}
            for bid, no in choices]
    line = {"item_id": "i1", "difference": 4, "pack_size": 1, "batch_choices": lots}
    if chosen:
        for b in lots:
            b["chosen"] = b["id"] == chosen
        line["surplus_batch"] = {"id": chosen, "batch_no": dict(choices)[chosen],
                                 "expiry_date": "2028-01-01", "expiry_precision": "day"}
    return line


def _kept_copy_in_screen():
    """How many times the screen still holds a copy of a line's list: the store, and the pass that put it back."""
    return JS.count("COUNT_LOT_CHOICES"), JS.count("countKeepLotChoices")


def _drawn(*lines):
    """The report's own per-line drawing (`countLineStatus`), run over the lines in the order the report draws them."""
    script = (STUBS + _js_function("countSkipped") + "\n" + _js_function("countLotText") + "\n"
              + _js_function("countLotPicker") + "\n" + _js_function("countLineStatus") + "\n"
              + "const lines = " + json.dumps(list(lines), ensure_ascii=False) + ";\n"
              + "console.log(JSON.stringify(lines.map((l) => countLineStatus(l, {adjust: {}}))));")
    return _run(script)


@unittest.skipUnless(shutil.which("node"), "Node not available")
class TestTheLineKeepsItsList(unittest.TestCase):
    def status(self, line_js):
        script = (STUBS + _js_function("countSkipped") + "\n" + _js_function("countLotText") + "\n"
                  + _js_function("countLotPicker") + "\n" + _js_function("countLineStatus") + "\n"
                  + line_js + "\nconsole.log(JSON.stringify(countLineStatus(line, {adjust: {}})));")
        return _run(script)

    def test_the_chosen_lot_leaves_the_list_on_the_line_with_that_lot_selected(self):
        html = self.status(LINE)
        self.assertIn('data-lot="i1"', html)                 # the list is still on this line
        self.assertIn('data-lotgo="i1"', html)               # and the button that sends a new choice
        self.assertIn('value="b2" selected', html)           # it opens on the lot the counter chose
        self.assertEqual(html.count("<option"), 3)           # the empty choice and the item's two lots
        self.assertIn("OLD1", html)                          # every lot is still offered
        self.assertIn("NEW1", html)
        self.assertIn("الزيادة على التشغيلة المختارة", html)   # the line still says where the increase goes

    def test_a_line_the_screen_holds_no_list_for_keeps_the_badge_and_no_empty_list(self):
        """A line that arrives without a list must not draw an empty one."""
        html = self.status("const line = {item_id: 'i1', difference: 4, pack_size: 1,"
                           " surplus_batch: {id: 'b2', batch_no: 'NEW1', expiry_date: '2028-01-01'}};")
        self.assertIn("الزيادة على التشغيلة المختارة", html)
        self.assertNotIn("data-lot=", html)
        self.assertNotIn("<option", html)


@unittest.skipUnless(shutil.which("node"), "Node not available")
class TestTheScreenKeepsTheListItWasOffered(unittest.TestCase):
    """The screen keeps no list of its own any more: every line arrives with its `batch_choices`, and the report
    draws the list the line carries. These are the same three cases the screen's own copy used to answer."""

    def test_the_list_survives_the_report_reading_itself_again(self):
        """The report reads itself again after every choice, and nothing on the screen holds the list across that
        read: the server has to put it on the line every time, with the chosen lot marked inside it."""
        start = COUNTING.index("chosen = assigned.get(item_id)")
        block = COUNTING[start:COUNTING.index("if expected_now < 0", start)]
        self.assertLess(block.index('r["batch_choices"] = self._lot_choices('),
                        block.index("if chosen:"))                    # the list goes on the line either way
        self.assertIn('c["chosen"] = c["id"] == chosen["id"]', block)  # with the chosen lot marked inside it
        self.assertEqual(_kept_copy_in_screen(), (0, 0))              # and the screen keeps no copy of its own
        html, = _drawn(_line([("b1", "OLD1"), ("b2", "NEW1")], chosen="b2"))
        self.assertIn('value="b2" selected', html)                    # the line that came back still lists it
        self.assertIn("OLD1", html)                                   # and still offers the other lot
        self.assertEqual(html.count("<option"), 3)

    def test_a_fresh_list_from_the_server_is_the_one_kept(self):
        """The list is drawn as the server sent it: the next read's list is the one on the screen, and no copy of
        an older one is left behind to be put back."""
        self.assertEqual(_kept_copy_in_screen(), (0, 0))              # the screen holds no list of its own
        first, second = _drawn(_line([("b1", "OLD1")], chosen="b1"), _line([("b9", "L9")], chosen="b9"))
        self.assertIn('value="b1" selected', first)
        self.assertIn('value="b9" selected', second)                  # the fresh list, drawn as it came
        self.assertNotIn("OLD1", second)                              # nothing of the earlier list comes back

    def test_another_count_does_not_borrow_this_ones_list(self):
        """No list is held per count any more, so one count's list can never land on another count's line: a line
        that arrives without one draws the badge alone."""
        self.assertEqual(_kept_copy_in_screen(), (0, 0))
        html, = _drawn({"item_id": "i1", "difference": 4, "pack_size": 1,
                        "surplus_batch": {"id": "b2", "batch_no": "NEW1", "expiry_date": "2028-01-01",
                                          "expiry_precision": "day"}})
        self.assertIn("الزيادة على التشغيلة المختارة", html)
        self.assertNotIn("data-lot=", html)
        self.assertNotIn("<option", html)


class TestTheReportUsesTheKeptList(unittest.TestCase):
    def test_the_report_keeps_the_list_before_it_draws_the_lines(self):
        """The report puts no kept list back on a line before drawing it: every line it draws is the line the
        server sent, so the list on the screen is the server's own and an older copy cannot override it."""
        self.assertEqual(_kept_copy_in_screen(), (0, 0))                     # no pass over v.lines
        self.assertEqual(JS.count("<td>${countLineStatus(l, R, isOpen)}</td>"), 1)  # each line drawn from itself
