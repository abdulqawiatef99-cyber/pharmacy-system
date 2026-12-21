"""Owner 21/12/2026: one key, one text.

A message key written twice in app/core/messages.py is not something Python can complain about — the dictionary keeps
the last one — so the first definition reads like the one in charge while the second is what the pharmacist actually
sees. Two keys were in that state (print.label_dpi_invalid, print.label_gap_invalid). This reads the module's own
source and refuses a key defined twice anywhere in its tables."""
import ast
import unittest
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / "app" / "core" / "messages.py"


def _tables(tree):
    """Every dict literal that becomes part of MESSAGES: the annotated assignment at the top, and each
    MESSAGES.update({...}) below it."""
    for node in ast.walk(tree):
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id == "MESSAGES":
            if isinstance(node.value, ast.Dict):
                yield node.value
        elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Dict) and any(
                isinstance(t, ast.Name) and t.id == "MESSAGES" for t in node.targets):
            yield node.value
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "update"
              and isinstance(node.func.value, ast.Name) and node.func.value.id == "MESSAGES"
              and node.args and isinstance(node.args[0], ast.Dict)):
            yield node.args[0]


class TestOneKeyOneText(unittest.TestCase):
    def test_no_message_key_is_defined_twice(self):
        tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
        seen: dict[str, int] = {}
        twice = set()
        for table in _tables(tree):
            for key in table.keys:
                if not (isinstance(key, ast.Constant) and isinstance(key.value, str)):
                    continue
                if key.value in seen:
                    twice.add(f"{key.value} (lines {seen[key.value]} and {key.lineno})")
                else:
                    seen[key.value] = key.lineno
        self.assertGreater(len(seen), 400, "the reader found almost no keys: it is not reading the real tables")
        self.assertEqual(sorted(twice), [], "a message key defined twice, and the last one silently wins")
