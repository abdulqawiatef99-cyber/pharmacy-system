"""Review h-ux 4 (owner): «يوديك», «حاجة», «زرار/الزرار», «بالظبط» and «دوس» never reach a screen or a message.
Approved: «ينقلك», «شيء», «زر», «بالضبط», «اضغط». Comments and code names are not user text; i18n-en.js keys are
lookup keys only (old ones stay for old notifications), so the Arabic the program shows is app/web and app/**/*.py."""
import io
import re
import tokenize
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AR = "ء-ي"
REJECTED = re.compile(
    rf"يوديك|حاج[ةه](?![{AR}])|حاجات|(?<!أ)زرار|زراير|بالظبط|(?<![{AR}])(?:و|ف|بت|ت|ي|هت)?دوس(?![{AR}])")
# stored data, not a message: e-Stock import rows already carry this exact reason, and returns match on it
STORED = {"نسخة مكررة بالظبط من سطر تاني بنفس الرقم"}


def _py_strings(path):
    src = path.read_text(encoding="utf-8")
    for tok in tokenize.generate_tokens(io.StringIO(src).readline):
        if tok.type == tokenize.STRING or tok.type == getattr(tokenize, "FSTRING_MIDDLE", -1):
            yield tok.start[0], tok.string


def _js_lines(path):
    in_block = False
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        s = line.strip()
        if in_block:
            in_block = "*/" not in s
            continue
        if s.startswith("/*"):
            in_block = "*/" not in s
            continue
        if s.startswith("//"):
            continue
        yield n, re.sub(r"\s//\s.*$", "", line)


def found():
    hits = []
    web = [p for p in (ROOT / "app" / "web").iterdir() if p.suffix in (".js", ".html") and p.name != "i18n-en.js"]
    for f in web:
        hits += [f"{f.relative_to(ROOT)}:{n}: {m.group()}" for n, t in _js_lines(f) for m in REJECTED.finditer(t)]
    for f in (ROOT / "app").rglob("*.py"):
        for n, s in _py_strings(f):
            if any(k in s for k in STORED):
                continue
            hits += [f"{f.relative_to(ROOT)}:{n}: {m.group()}" for m in REJECTED.finditer(s)]
    return sorted(hits)


class TestRejectedWords(unittest.TestCase):
    def test_no_screen_or_message_uses_a_rejected_word(self):
        self.assertEqual(found(), [])

    def test_the_guard_catches_each_word_and_spares_the_approved_ones(self):
        for bad in ("Enter يوديك للدفع", "مفيش حاجة اتغيرت", "متاخد لحاجة تانية", "الزرار ده", "وزرار طباعة",
                    "زراير شاشة البيع", "المبلغ بالظبط", "دوس هنا", "ودوس Allow", "وانت اللي بتدوس إرسال"):
            self.assertTrue(REJECTED.search(bad), bad)
        for ok in ("Enter ينقلك للدفع", "مفيش شيء اتغير", "الزر ده", "أزرار الصفحة الرئيسية", "الأزرار",
                   "المبلغ بالضبط", "اضغط هنا", "محتاجه", "احتياجه", "الفردوس"):
            self.assertFalse(REJECTED.search(ok), ok)

    def test_the_glossary_lists_each_rejected_word(self):
        rows = [l for l in (ROOT / "docs" / "GLOSSARY.md").read_text(encoding="utf-8").splitlines()
                if l.startswith("|")]
        for old, new in (("يوديك", "ينقلك"), ("حاجة", "شيء"), ("زرار", "زر"), ("بالظبط", "بالضبط"), ("دوس", "اضغط")):
            self.assertTrue(any(re.match(rf"\|[^|]*{old}[^|]*\|[^|]*{new}", r) for r in rows), old)


if __name__ == "__main__":
    unittest.main()
