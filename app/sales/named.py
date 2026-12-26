"""What he typed names an item, or only resembles it (24/12/2026).

Enter at the sale puts an item on the bill with no other question, so by itself it takes only an item he named: each word he typed
begins a word of its name, in any order and in either language; a number he typed is that whole number («1» is not 120, «5» is not 2.5),
and the first of them is its strength («20» is not «50 mg 20 cap»). A search answers with more than that, and has to: a near spelling, a
resemblance, letters from the middle of a word, the keys of the other keyboard where they are no name. Those are guesses: they are shown,
and he takes one with the arrow or the mouse.
"""
from __future__ import annotations

import re
from decimal import Decimal

from ..catalog.normalize import letter_apart, normalize_text, parse_name
from ..core.numbers import normalize_digits

_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_STRENGTH = re.compile(r"(?<![\w.])\d+(?:\.\d+)?(?:\s*/\s*\d+(?:\.\d+)?)*")      # the first number of a name, «80/12.5» together
_SEPARATORS = str.maketrans({"٫": ".", "٬": ",", "،": ",", "½": " 1/2", "¼": " 1/4", "¾": " 3/4"})
_POINT = re.compile(r"^(\D*)\.(?=\d)|(?<![\w.])\.(?=\d)")                         # «.5» is 0.5; past its first number the point of «tab.20» ends a word
_THOUSANDS = re.compile(r"(?<![\d.,])[1-9]\d{0,2}(?:,\d{3})+(?![\d,])")             # «1,000» is a thousand; «2,5» is 2.5 and «0,125» 0.125
_FRACTION = re.compile(r"(?<![\w.,/])(?:(\d+) +)?(1/2|1/4|3/4)(?![.,/]?\d)")      # «1/2» is a half, «2 1/2» two and a half; «1/250» is two strengths
_PARTS = {"1/2": ".5", "1/4": ".25", "3/4": ".75"}
_ODD = re.compile(r"(?:^|\D)[.٫]\d|\d[,٬،]\d{3}|\d/\d|[½¼¾]")                     # a name to be read again: any that may hold one of these
_SIGN = re.compile(r"[^\w\s.%+/-]")                        # «i]n»: a key that is a sign on the other keyboard, so what he typed is no name there
WHOLE_WORD = 5                                             # from so many letters on, a word he typed may be a whole name


def as_written(text: str) -> str:
    """`normalize_text` with each number as a person reads it. By itself it drops a point with no digit before it and makes a point of every
    comma: «Alzolin .5 mg» was 5 and went on the bill for «alzolin 5» (24/12/2026)."""
    text = _POINT.sub(lambda m: (m[1] or "") + "0.", normalize_digits(text).translate(_SEPARATORS))
    text = _THOUSANDS.sub(lambda m: m[0].replace(",", ""), text)
    return normalize_text(_FRACTION.sub(lambda m: (m[1] or "0") + _PARTS[m[2]], text))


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
        self.pieces = [p.removeprefix("0.") for p in re.split(r"[\s%]+", normalize_text(said)) if p]      # «.5» and «0.5» by their figures: a card of 5 is near, never another road to it
        text = as_written(said)
        self.words = _words(text)
        self.name = parse_name(said).core_tokens if len(text) > 2 else []      # without its strength and its shape: «حقن» and «حقنه» are one. A letter or two alone: still typing
        self.letters = {w: re.compile(letter_apart(w)) for w in self.name if len(w) == 1 and "a" <= w <= "z"}
        self.numbers = [Decimal(n) for n in (w.strip("%") for w in self.words) if _NUMBER.fullmatch(n)]
        self.phrase = re.compile(r"(?:^|[\s/])" + re.escape(text) + (r"(?!\.?\d)" if text[-1:].isdigit() else ""))

    def rank(self, item: dict) -> int:
        """0: a guess. More: he named it, and the more the better: his words as he typed them (4) before the same words apart (2), at the
        beginning of the name (6: «valsan» is VALSAN before CO-VALSAN), and a long word that is a whole word there (+1: CORBAC before
        CORBACMOL). What came by its code, its barcode or its label is named (2). Of two that are named alike, the one in which more of the
        words of his name stand whole, however short: ZOKA before ZOKAHEL, CREAM ZOKA before CREAM ZOKAHEL, ZOKA K before ZOKA KIDS. Of two
        that are alike in that too, the one that writes his letter by itself before a number: ZOKA K 10 after ZOKA K and before ZOKA KIDS."""
        if self.guess or item.get("match") == "spelling":
            return 0
        one = len(self.name) + 1                           # a word that is whole there: more than all his letters before their numbers
        step = one * one                                   # and all his words whole are less than any other step
        found = [(name, norm or normalize_text(name)) for name, norm in ((item.get("name_en") or item.get("name_ar"), item.get("name_norm")),
                                                                         (item.get("name_ar"), item.get("name_ar_norm")))]      # as the search reads them
        names = [as_written(name) if name and _ODD.search(name) else norm for name, norm in found if norm]
        have = _words(" ".join(names))
        if self.words and all(any(_begins(w, h) for h in have) for w in self.words):
            strength = {Decimal(n) for name in names for s in _STRENGTH.findall(name)[:1] for n in _NUMBER.findall(s)}
            if self.numbers and self.numbers[0] not in strength:
                return 0
            at = [m.start() for m in map(self.phrase.search, names) if m]
            better = (2 if not at else 6 if 0 in at else 4) + all(w in have for w in self.name if len(w) >= WHOLE_WORD)
            apart = {w for w, by_itself in self.letters.items() if any(name and by_itself.search(name.lower()) for name, _ in found)}
            return better * step + sum(one if w in have else w in apart for w in self.name)
        code = (item.get("code") or "").lower()
        if self.code in (code, code.removeprefix("e"), str(item.get("id"))[-12:]):
            return 2 * step
        return 0 if all(any(p in norm for _, norm in found) for p in self.pieces) else 2 * step      # not one of its words: no name brought it
