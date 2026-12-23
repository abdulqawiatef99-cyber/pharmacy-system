"""An item's name, tidied: what a hand slipped on, never what it meant. Pure text, no database.

`tidy` gives the name as it should stand and says whether the change is `harmless`: only spaces, stars, invisible marks and the
spelling of a unit after its number («30قرص», «10 مج», «5ملل»), and the program reads from it the strength and the form it read
before: all of them can be put right together. A letter pressed four times or a word written twice is a guess, however good, and a
person accepts it. A microgram is written in full: «مكجم» beside «مجم» is one letter from a thousand times the dose."""
from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from typing import NamedTuple

from .normalize import parse_name


class Tidy(NamedTuple):
    text: str
    harmless: bool


_INVISIBLE = re.compile("[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff\u00ad\u0640]")     # marks nobody sees, and the stretched «ـ»
_STARS = re.compile(r"\*{2,}|(?<!\S)\*+|\*+(?!\S)")            # «***30***», but «14*2» and «4 مل*32» are sizes
_THREE = re.compile(r"([^\W\d_])\1{2,}")                      # one letter three times or more; I, X and W are numerals and sizes
_TWICE = re.compile(r"(?<![^\W\d_])([^\W\d_]{3,})(\s+\1)+(?![^\W\d_])")
_GLUED_AFTER = re.compile(r"(\d)(?=[\u0621-\u064a])")          # «30قرص»
_GLUED_BEFORE = re.compile(r"(?<=[\u0621-\u064a]{3})(?=\d)")    # «ادويفلام50»; «د3» and «ب12» are names
_UNITS = [(re.compile(rf"(?<=\d)(\s*)(?:{words})(?![\u0621-\u064a])"), unit) for words, unit in (
    (r"ملجرام|مللجم|ملليجرام|ملجم|مج", "مجم"), (r"ميكروجم|ميكرو جرام|مكجم|مكج", "ميكروجرام"), (r"ملليلتر|مللتر|مللى|مللي|ملى|ملي|ملل", "مل"))]
_NEEDLE = re.compile(r"(?<![\u0621-\u064a])سن(?![\u0621-\u064a])")        # «سن قلم 4 ملل» is four millimetres


def _reads_the_same(was: str, now: str) -> bool:
    a, b = parse_name(was), parse_name(now)
    return a.form == b.form and a.strength in (None, b.strength)


@lru_cache(maxsize=1 << 16)
def tidy(name: str | None) -> Tidy | None:
    """The tidied name, or None when there is nothing to tidy."""
    if not name:
        return None
    text = _INVISIBLE.sub("", unicodedata.normalize("NFC", name)).replace("\u00a0", " ")
    text = spaced = _GLUED_BEFORE.sub(" ", _GLUED_AFTER.sub(r"\1 ", _STARS.sub(" ", text)))
    for rx, unit in _UNITS if not _NEEDLE.search(text) else ():
        text = rx.sub(rf"\g<1>{unit}", text)
    same = text == spaced or _reads_the_same(spaced, text)
    plain = " ".join(text.split())
    text = _THREE.sub(lambda m: m.group(0) if m.group(1) in "IXWixw" else m.group(1), plain)
    text = " ".join(_TWICE.sub(r"\1", text).split())
    return Tidy(text, same and text == plain) if text and text != name else None
