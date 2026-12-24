"""Review h5 (owner decision): «الخزينة» is the cashier drawer and «الخزينة الرئيسية» is the big safe.

The screens and messages used «الدرج» for the drawer and «الخزنة» for the safe, and the menu showed
«الشيفت والخزينة» next to «الخزنة والحسابات». This test reads every user-visible text in app/ (Python string
literals, app.js and index.html without comments) and refuses «خزنة» in any form and «درج» as a word.

Allowed on purpose:
- The physical drawer that the receipt printer kicks open keeps «الدرج» (#286): the phrases in HARDWARE.
- E-Stock's own wording: «درج الكاشير» / «درج كاشير», and the import diagnostics in EXCLUDED files.
- app/web/i18n-en.js keeps the old Arabic keys next to the new ones, for notifications already saved.
- SCREEN_OLD in app.js: the old names typed into the bar's search lead to «الشيفت والخزينة»; they are not shown.
"""
import io
import re
import tokenize
import unittest
from pathlib import Path

from app.finance import money

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "app"

HARDWARE = (
    "طابعة الإيصال والدرج", "الإيصال والدرج", "الإيصال والملصقات والدرج",
    "فتح الدرج", "افتح الدرج", "يُفتح الدرج", "الدرج يُفتح", "تفتح الدرج",
    "والدرج اتفتح", "الدرج اتفتح", "توقيت الدرج", "تجربة الدرج",
    "درج الكاشير", "درج كاشير",
)
EXCLUDED = {
    "app/dataimport/estock_db.py",          # import diagnostics in E-Stock's own terms (its depots)
    "app/dataimport/estock_synthetic.py",   # fake E-Stock depot names for tests
    "app/web/i18n-en.js",                   # old keys kept for saved notifications
}
MATCHERS = {'r"درج الشيفت"'}                 # estock_owner_report: a pattern that finds estock_db's own line
AR = "؀-ۿ"
SAFE_OLD = re.compile("خزن[ةه]")
DRAWER_OLD = re.compile(f"(?<![{AR}])(?:[وفبل]?ال|لل|[وفبل])?درج(?:ه|ها)?(?![{AR}])")


def _python_texts(path: Path):
    src = path.read_text(encoding="utf-8")
    for tok in tokenize.generate_tokens(io.StringIO(src).readline):
        if tok.type in (tokenize.STRING, getattr(tokenize, "FSTRING_MIDDLE", -1)):
            yield tok.start[0], tok.string


def _web_texts(path: Path):
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if line.lstrip().startswith("//") or line.startswith("const SCREEN_OLD = "):      # what a person may still type to find the screen: never shown
            continue
        yield n, re.sub(r"\s//\s.*$", "", line)


def offenders():
    found = []
    files = [p for p in APP.rglob("*.py")] + [APP / "web" / "app.js", APP / "web" / "index.html"]
    for path in files:
        rel = path.relative_to(ROOT).as_posix()
        if rel in EXCLUDED or "/migrations/" in rel:
            continue
        texts = _python_texts(path) if path.suffix == ".py" else _web_texts(path)
        for line, text in texts:
            if text in MATCHERS:
                continue
            for phrase in HARDWARE:
                text = text.replace(phrase, "")
            for m in list(SAFE_OLD.finditer(text)) + list(DRAWER_OLD.finditer(text)):
                found.append(f"{rel}:{line}: {m.group(0)}")
    return sorted(set(found))


class KhazinaWords(unittest.TestCase):
    def test_no_old_words_for_drawer_or_safe(self):
        self.assertEqual(offenders(), [])

    def test_menu_names_are_distinct(self):
        js = (APP / "web" / "app.js").read_text(encoding="utf-8")
        html = (APP / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn('money: ["الخزينة الرئيسية والحسابات", "cash.see_expected"]', js)
        self.assertIn('shift: ["الشيفت والخزينة", "sales.create"]', js)
        self.assertIn("الشيفت والخزينة", html)

    def test_account_names(self):
        self.assertEqual(money.TREASURY_NAME, "الخزينة الرئيسية")
        self.assertEqual(money.ACCOUNT_KINDS["treasury"], "الخزينة الرئيسية")
        self.assertEqual(money.DRAWER_NAME, "خزينة الشيفت")

    def test_english_keys_follow(self):
        js = (APP / "web" / "i18n-en.js").read_text(encoding="utf-8")
        for key in ("الخزينة الرئيسية والحسابات", "خزينة الشيفت", "سيب في الخزينة:", "حوّل للخزينة الرئيسية:",
                    "أضف خزينة جديدة", "الخزينة غير موجودة"):
            self.assertIn(f'"{key}": ', js, key)
        self.assertIn('"الخزينة": "Drawer",', js)

    def test_glossary_has_the_pair(self):
        g = (ROOT / "docs" / "GLOSSARY.md").read_text(encoding="utf-8")
        self.assertIn("| الدرج | الخزينة |", g)
        self.assertIn("| الخزنة / الخزنة الرئيسية | الخزينة الرئيسية |", g)


if __name__ == "__main__":
    unittest.main()
