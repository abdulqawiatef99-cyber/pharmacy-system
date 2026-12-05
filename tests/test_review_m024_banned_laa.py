"""Review full-2026-12-04, M-024 (P2): the customer page's «أدوية العميل» table answered the «متوفر؟»
column with «لأ», which the owner's wording rules ban («لا» is the approved word). Source-level check, the
same way the review found it: no screen or message may hold a standalone «لأ». Fails on develop 3670561."""
import io
import re
import tokenize
from pathlib import Path

import unittest

ROOT = Path(__file__).resolve().parents[1]
AR = "ء-ي"
# standalone only: «لأن», «لأي», «لأكثر» are ordinary words and keep their letters
BANNED = re.compile(rf"(?<![{AR}])لأ(?![{AR}])")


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
        hits += [f"{f.relative_to(ROOT)}:{n}: {m.group()}" for n, t in _js_lines(f) for m in BANNED.finditer(t)]
    for f in (ROOT / "app").rglob("*.py"):
        if f.name == "search.py" and f.parent.name == "catalog":
            continue      # the Arabic keyboard layout: a typed character, not a word on a screen
        src = f.read_text(encoding="utf-8")
        for tok in tokenize.generate_tokens(io.StringIO(src).readline):
            if tok.type == tokenize.STRING or tok.type == getattr(tokenize, "FSTRING_MIDDLE", -1):
                hits += [f"{f.relative_to(ROOT)}:{tok.start[0]}: {m.group()}" for m in BANNED.finditer(tok.string)]
    return sorted(hits)


class TestBannedLaa(unittest.TestCase):
    def test_no_screen_or_message_uses_laa(self):
        self.assertEqual(found(), [])

    def test_the_guard_spares_the_ordinary_words(self):
        for ok in ("لأن الفاتورة آجل", "لأي سبب", "لأكثر من شهر", "لا يوجد"):
            self.assertFalse(BANNED.search(ok), ok)
        self.assertTrue(BANNED.search('badge b-err">لأ<'))
