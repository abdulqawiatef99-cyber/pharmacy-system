"""Review f-estock 6: «كمّل ← نقل البيانات» at the end of setup led to the general file import, not the E-Stock
move a pharmacy coming from E-Stock needs. Source-level check of the two buttons' targets."""
import re
import unittest
from pathlib import Path

JS = (Path(__file__).resolve().parents[1] / "app" / "web" / "app.js").read_text(encoding="utf-8")


class TestSetupNextStep(unittest.TestCase):
    def target(self, button):
        m = re.search(r'\$\("#' + button + r'"\)\.addEventListener\("click", \(\) => \{ location\.hash = "([^"]+)"', JS)
        return m and m.group(1)

    def test_move_goes_to_the_estock_move_and_files_to_the_import(self):
        self.assertEqual(self.target("spNext"), "#/estock-move")
        self.assertEqual(self.target("spImport"), "#/import")
        self.assertIn('id="spImport"', JS)


if __name__ == "__main__":
    unittest.main()
