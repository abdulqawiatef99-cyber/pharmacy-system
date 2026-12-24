"""What he typed names an item, or only resembles it (24/12/2026).

Enter at the sale puts an item on the bill with no other question, so by itself it takes only an item he named: each word he typed
begins a word of its name, in any order and in either language, and a number he typed is that whole number («1» is not 120, and «5» is
not 2.5). A search answers with more than that, and has to: a near spelling, a resemblance, letters from the middle of a word, the keys
of the other keyboard where they are no name. Those are guesses: they are shown, and he takes one with the arrow or the mouse.
"""
from __future__ import annotations

import re
from decimal import Decimal

from ..catalog.normalize import normalize_text
from ..core.numbers import normalize_digits

_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_POINT = re.compile(r"(?<![\d.])\.(?=\d)")                 # «.5» is 0.5
_SIGN = re.compile(r"[^\w\s.%+/-]")                        # «i]n»: a key that is a sign on the other keyboard, so what he typed is no name there


def _words(text: str) -> list[str]:
    return [w for w in re.split(r"[\s/]+", text) if w.strip("%")]


def _begins(typed: str, word: str) -> bool:
    bare = typed.strip("%")
    if _NUMBER.fullmatch(bare):
        number = _NUMBER.match(word)
        return bool(number) and Decimal(number[0]) == Decimal(bare)
    got = re.match(".*?".join(map(re.escape, typed.split("%"))), word)
    return bool(got) and not (typed[-1].isdigit() and word[got.end():got.end() + 1].isdigit())      # b1 is not b12


class Typed:
    """The words he typed, as a search read them: `query`, and the hint that came with its answers."""

    def __init__(self, query: str, hint: dict | None = None):
        hint = hint or {}
        layout = hint.get("kind") == "layout"
        self.code = normalize_digits(query).strip().lower()
        said = hint["query"] if layout else self.code
        if said.startswith("#"):                           # «#section name»: the section names no item, what follows it does
            said = said[1:].strip().partition(" ")[2]
        self.guess = hint.get("kind") in ("spelling", "fuzzy") or bool(hint.get("guess")) or (layout and bool(_SIGN.search(said)))
        self.pieces = [p for p in re.split(r"[\s%]+", normalize_text(said)) if p]
        self.words = _words(normalize_text(_POINT.sub("0.", said)))

    def rank(self, item: dict) -> int:
        """2: its name begins with what he typed («valsan»: VALSAN before CO-VALSAN). 1: its name holds it, or it came by its code, its
        barcode or its label. 0: a guess."""
        if self.guess or item.get("match") == "spelling":
            return 0
        names = [n for n in (item.get("name_norm") or normalize_text(item.get("name_en")),
                             item.get("name_ar_norm") or normalize_text(item.get("name_ar"))) if n]
        have = _words(" ".join(names))
        if self.words and all(any(_begins(w, h) for h in have) for w in self.words):
            return 2 if any(_begins(self.words[0], n.split()[0]) for n in names) else 1
        code = (item.get("code") or "").lower()
        if self.code in (code, code.removeprefix("e"), str(item.get("id"))[-12:]):
            return 1
        return 0 if all(any(p in n for n in names) for p in self.pieces) else 1      # not one of its words: no name brought it
