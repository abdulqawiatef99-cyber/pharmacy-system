"""The lot picked for an increase stays changeable on the count screen until the approval (owner 09/12/2026).

The defect this comes from: the counter picked a lot for an item-level increase, the line replaced its list with
the badge «الزيادة على التشغيلة المختارة», and the lot could not be changed any more before «اعتماد التسويات» —
the report re-reads itself after every choice and the server sends the item's lots only while no lot is chosen
yet, so the list was gone for good. The line now keeps the list on it with the chosen lot selected, and the
screen keeps the list it was offered across its own re-render.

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


def _js_const(name):
    m = re.search(r"const " + name + r" = [^\n]*;", JS)
    assert m, f"{name} is not in app.js"
    return m.group(0) + "\n"


def _run(script):
    r = subprocess.run([shutil.which("node"), "-e", script], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr[-2000:]
    return json.loads(r.stdout)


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
        """After a full page reload the screen has no list for the line; it must not draw an empty one."""
        html = self.status("const line = {item_id: 'i1', difference: 4, pack_size: 1,"
                           " surplus_batch: {id: 'b2', batch_no: 'NEW1', expiry_date: '2028-01-01'}};")
        self.assertIn("الزيادة على التشغيلة المختارة", html)
        self.assertNotIn("data-lot=", html)
        self.assertNotIn("<option", html)


@unittest.skipUnless(shutil.which("node"), "Node not available")
class TestTheScreenKeepsTheListItWasOffered(unittest.TestCase):
    def keep(self, script):
        return _run(_js_const("COUNT_LOT_CHOICES") + _js_function("countKeepLotChoices") + "\n" + script)

    def test_the_list_survives_the_report_reading_itself_again(self):
        got = self.keep("const lines = [{item_id: 'i1', batch_choices: [{id: 'b1'}, {id: 'b2'}]}];\n"
                        "countKeepLotChoices(lines, 's1');\n"
                        "const after = [{item_id: 'i1', surplus_batch: {id: 'b2'}}];\n"
                        "countKeepLotChoices(after, 's1');\n"
                        "console.log(JSON.stringify(after[0].batch_choices || null));")
        self.assertEqual([b["id"] for b in got], ["b1", "b2"])

    def test_a_fresh_list_from_the_server_is_the_one_kept(self):
        got = self.keep("countKeepLotChoices([{item_id: 'i1', batch_choices: [{id: 'b1'}]}], 's1');\n"
                        "const after = [{item_id: 'i1', batch_choices: [{id: 'b9'}]}];\n"
                        "countKeepLotChoices(after, 's1');\n"
                        "console.log(JSON.stringify(after[0].batch_choices));")
        self.assertEqual([b["id"] for b in got], ["b9"])

    def test_another_count_does_not_borrow_this_ones_list(self):
        got = self.keep("countKeepLotChoices([{item_id: 'i1', batch_choices: [{id: 'b1'}]}], 's1');\n"
                        "const after = [{item_id: 'i1', surplus_batch: {id: 'b2'}}];\n"
                        "countKeepLotChoices(after, 's2');\n"
                        "console.log(JSON.stringify(after[0].batch_choices || null));")
        self.assertIsNone(got)


class TestTheReportUsesTheKeptList(unittest.TestCase):
    def test_the_report_keeps_the_list_before_it_draws_the_lines(self):
        self.assertIn("countKeepLotChoices(v.lines, id);", JS)
