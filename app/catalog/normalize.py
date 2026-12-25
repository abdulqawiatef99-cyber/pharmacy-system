"""Text normalization for Egyptian pharmacy item names (Arabic + English).

Supplier invoices write the same item many ways:
  'AUGMENTIN 1GM 14 F.C.TAB', 'Augmentin 1 g tab 14', 'اوجمنتين ١ جم ١٤ قرص'
This module turns a raw name into comparable parts:
  core name tokens, normalized strength, dosage form, pack count, and a
  script-independent consonant skeleton used to compare Arabic with English.
Everything here is deterministic; no AI involved.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from decimal import Decimal
from functools import lru_cache

from ..core.numbers import DIGIT_TABLE as _AR_DIGITS          # the same table as the parse point
_AR_NORMAL = str.maketrans({
    "أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ى": "ي", "ة": "ه", "ؤ": "و", "ئ": "ي",
    "ـ": "", "،": ",", "٫": ".", "٬": ",",
})
_TASHKEEL = re.compile(r"[ؐ-ًؚ-ٰٟۖ-ۭ]")

# dosage forms -> canonical code. Order matters (longer phrases first).
_FORMS: list[tuple[str, str]] = [
    (r"f\.?\s?c\.?\s?tabs?|film\s?coated\s?tabs?", "tab"),
    (r"eff(?:ervescent)?\.?\s?tabs?|فوار", "eff"),
    (r"chewable\s?tabs?|مضغ", "chew"),
    (r"tablets?|tabs?|tab\b|قرص|اقراص|اقرص|قراص|قراس|(?<=\d) ق", "tab"),          # «30 ق», as some suppliers write it, and «30قراص»
    (r"capsules?|caps?|cap\b|كبسوله|كبسول|كبسولات", "cap"),
    (r"syrup|syr|شراب", "syrup"),
    (r"suspension|susp|معلق", "susp"),
    (r"drops?|نقط|نقاط", "drops"),
    (r"ampoules?|amps?|امبول|امبوله|امبولات|حقن|حقنه", "amp"),
    (r"vials?|فيال", "vial"),
    (r"injection|inj", "amp"),
    (r"cream|crm|كريم", "cream"),
    (r"ointment|oint|مرهم", "oint"),
    (r"gel|جل|جيل", "gel"),
    (r"suppositor(?:y|ies)|supp|لبوس|اقماع", "supp"),
    (r"sachets?|sach|اكياس|كيس|ظرف", "sachet"),
    (r"spray|بخاخ|سبراي", "spray"),
    (r"inhaler|معلق استنشاق", "inhaler"),
    (r"lotion|لوشن", "lotion"),
    (r"shampoo|شامبو", "shampoo"),
    (r"solution|sol|محلول", "solution"),
    (r"powder|بودره", "powder"),
    (r"lozenges?|استحلاب", "lozenge"),
    (r"eye\s?drops?|قطره عين", "eyedrops"),
]
_FORM_RES = [(re.compile(rf"(?<![a-z؀-ۿ])(?:{p})(?![a-z؀-ۿ])"), c)
             for p, c in _FORMS]

# Text every match of a form pattern must contain (one per pattern, same order as _FORMS). The loop in
# parse_name reads the name 24 times; a plain `in` test says which patterns cannot match, so a name
# pays for the regexes of its own form only (30,000 names: tests/test_search_build_speed.py).
_FORM_NEEDLES: tuple[tuple[str, ...], ...] = (
    ("tab",), ("eff", "فوار"), ("chewable", "مضغ"), ("tab", "قرص", "قرا", "اقرص", " ق"),
    ("cap", "كبسول"), ("syr", "شراب"), ("susp", "معلق"), ("drop", "نقط", "نقاط"),
    ("amp", "امبول", "حقن"), ("vial", "فيال"), ("inj",), ("cream", "crm", "كريم"), ("oint", "مرهم"),
    ("gel", "جل", "جيل"), ("supp", "لبوس", "اقماع"), ("sach", "اكياس", "كيس", "ظرف"),
    ("spray", "بخاخ", "سبراي"), ("inhaler", "معلق استنشاق"), ("lotion", "لوشن"), ("shampoo", "شامبو"),
    ("sol", "محلول"), ("powder", "بودره"), ("lozenge", "استحلاب"), ("drop", "قطره عين"),
)
_FORM_CHECKS = [(rx, code, needles) for (rx, code), needles in zip(_FORM_RES, _FORM_NEEDLES, strict=True)]

# compatible groups: a 'tab' item may be written 'eff' only if truly eff, etc.
FORM_GROUP = {"tab": "solid", "chew": "solid", "cap": "solid", "eff": "eff", "lozenge": "solid",
              "syrup": "liquid", "susp": "liquid", "solution": "liquid", "drops": "drops",
              "eyedrops": "drops", "amp": "inj", "vial": "inj", "cream": "topical",
              "oint": "topical", "gel": "topical", "lotion": "topical", "supp": "supp",
              "sachet": "sachet", "powder": "sachet", "spray": "spray", "inhaler": "spray",
              "shampoo": "topical"}

_UNIT_MAP = {
    "mg": "mg", "milligram": "mg", "مجم": "mg", "ملجم": "mg", "مج": "mg", "مللجم": "mg", "م": "mg",
    "mcg": "mcg", "µg": "mcg", "ug": "mcg", "ميكروجرام": "mcg", "ميكروجم": "mcg", "مكجم": "mcg",
    "g": "g", "gm": "g", "gr": "g", "gram": "g", "grams": "g", "جم": "g", "جرام": "g",
    "ml": "ml", "مل": "ml", "مللي": "ml", "ملي": "ml", "ملل": "ml", "l": "l",
    "iu": "iu", "i.u": "iu", "وحده": "iu", "%": "%",
}
_UNIT_ALT = "|".join(sorted((re.escape(u) for u in _UNIT_MAP), key=len, reverse=True))
_NUM = r"\d+(?:\.\d+)?"
# 875/125 mg  |  500mg  |  1 gm  |  250mg/5ml  |  2%
_STRENGTH_RE = re.compile(
    rf"(?<![\w.])({_NUM}(?:\s*/\s*{_NUM})*)\s*({_UNIT_ALT})"
    rf"(?:\s*/\s*({_NUM})?\s*(ml|ملل|مل))?(?![a-z؀-ۿ])")
# pack count: '14 tab', '20 caps', 'x30', '30's', 'ع 20'
_COUNT_RE = re.compile(r"(?:(?<![\w.])x\s*(\d{1,4})\b|\b(\d{1,4})\s*'?s\b)")

_NOISE = {"new", "جديد", "the", "and", "for", "of", "film", "coated", "fc",
          "plain", "عاديه", "عادي", "pack", "box", "علبه", "عبوه", "strip", "شريط",
          "sr", "xr", "er", "mr", "cr", "retard"}
# release modifiers are meaningful and must not be dropped silently:
_MODIFIERS = {"sr", "xr", "er", "mr", "cr", "retard", "forte", "extra", "plus", "fort",
              "junior", "pediatric", "kids", "adult", "night", "cold", "duo", "max",
              "اكسترا", "فورت", "بلس", "نايت", "جونيور", "اطفال", "كولد",
              # a word more, and it is another medicine of the brand: «كونكور 5» and «كونكور 5 بلاس»
              "بلاس", "كو", "co", "كومب", "كومبو", "comp", "combo", "ماكس", "ريتارد", "الترا", "ultra", "ادفانس", "ادفانسد", "ادفانسيد", "advance", "advanced",
              # the men's and the women's of one brand are two boxes, and in a long name one letter stands between them
              "man", "men", "مان", "رجال", "رجالي", "للرجال", "woman", "women", "ومان", "سيدات", "للسيدات", "حريمي", "نسايي", "نساء", "للنساء"}
_MOD_CANON = {"اكسترا": "extra", "فورت": "forte", "fort": "forte", "بلس": "plus",
              "بلاس": "plus", "كو": "co", "كومب": "comp", "كومبو": "comp", "combo": "comp", "ماكس": "max", "ريتارد": "retard", "الترا": "ultra",
              "ادفانس": "advance", "ادفانسد": "advance", "ادفانسيد": "advance", "advanced": "advance",
              "نايت": "night", "جونيور": "junior", "اطفال": "kids", "pediatric": "kids",
              "كولد": "cold", "man": "men", "مان": "men", "رجال": "men", "رجالي": "men", "للرجال": "men",
              "woman": "women", "ومان": "women", "سيدات": "women", "للسيدات": "women", "حريمي": "women", "نسايي": "women", "نساء": "women", "للنساء": "women"}


@dataclass
class ParsedName:
    raw: str
    norm: str
    core: str                 # name tokens only, sorted for order-independence
    core_tokens: list[str] = field(default_factory=list)
    strength: str | None = None
    form: str | None = None
    pack_count: int | None = None
    content: str | None = None    # pack content: '100ml', '15g'
    modifiers: frozenset[str] = frozenset()
    skeleton: str = ""
    price: str | None = None          # written inside the name by a supplier («... 20 قرص 640ج»)

    def around_price(self) -> tuple[str, str, int] | None:
        """What is written before the price inside the name, what is after it, and the price in piasters: next month only the last one is new."""
        m = _P_PRICE.search(f" {self.norm} ") if self.price else None
        return (m.string[:m.start()].strip(), m.string[m.end():].strip(), int(Decimal(self.price) * 100)) if m else None


_N_THOUSAND = re.compile(r"(?<![\d.,])[1-9]\d{0,2}(?:,\d{3})+(?![\d,])")       # «1,000» is a thousand, as the sale reads it (app/sales/named.py)
_N_COMMA = re.compile(r"(?<=\d),(?=\d)")
_N_PUNCT = re.compile(r"[^\w\s.%/']")
# a number that begins with its point: «.5 mg», «(.05%)», «,5 mg». The point of «tab.20 mg» stands after a letter and ends a word
_N_POINT = re.compile(r"(?<![\w.])\.(?=\d)")
_MEASURE = rf"(?=\d+\s*(?:{_UNIT_ALT})(?![a-z\u0600-\u06ff]))"
_N_LEAD_COMMA = re.compile(r"(?<![\w.,])," + _MEASURE)
_N_DOT = re.compile(r"(?<!\d)\.|\.(?!\d)")
_N_DIGLET = re.compile(r"(\d)([a-z\u0600-\u06ff])")
_N_LETDIG = re.compile(r"(?<![a-z\u0600-\u06ff])([a-wyz])\s?(\d{1,2})(?![\d.])")
_N_LETDIG2 = re.compile(r"([a-z\u0600-\u06ff])(?<![^a-z\u0600-\u06ff][a-wyz])(?<!^[a-wyz])(\d)")
_N_SPACES = re.compile(r"\s+")


def normalize_text(s: str | None) -> str:
    if not s:
        return ""
    s = unicodedata.normalize("NFKC", s)
    s = s.translate(_AR_DIGITS).translate(_AR_NORMAL)
    s = _TASHKEEL.sub("", s).lower()
    if "," in s:
        s = _N_THOUSAND.sub(lambda m: m[0].replace(",", ""), s)
        s = _N_LEAD_COMMA.sub("0.", _N_COMMA.sub(".", s))       # 2,5 -> 2.5
    s = _N_PUNCT.sub(" ", s)
    if "." in s:
        s = _N_POINT.sub("0.", s)                       # .5 -> 0.5: without its point half a milligram was read as five
        s = _N_DOT.sub(" ", s)                          # keep decimal points only
    s = _N_DIGLET.sub(r"\1 \2", s)                     # 500mg -> 500 mg
    # letter->digit split ("x20", "tab14") except name codes such as vitamin
    # B12 / D3 / K2 / Q10 and Omega-3, which must stay distinct from B6 / Omega-6
    s = _N_LETDIG.sub(r"\1\2", s)
    s = _N_LETDIG2.sub(r"\1 \2", s)
    return _N_SPACES.sub(" ", s).strip()


_GLUED = re.compile(r"^\D*?([^\W\d_]+)[.,]" + _MEASURE)
_SHORTENED = frozenset("tab tabs tablet tablets cap caps capsule capsules amp amps ampoule ampoules vial vials syr syrup susp supp inj sach sachet sachets drop drops oint crm cream gel"
                       " sol spray fc no pcs قرص اقراص كبسول كبسوله كبسولات امبول امبولات فيال شراب معلق كريم مرهم جل لبوس اقماع كيس اكياس نقط حقن حقنه".split())


def point_unclear(name: str | None) -> bool:
    """«Zanopril.5mg»: five, or a half? The point stands between the name and its first number, which is a strength. It is read as the end of the
    word, as before, and whoever links a medicine by it asks a person first. «Tab.5 mg» and «S.R.100 mg» are words cut short, and five and a hundred."""
    if not name or "." not in (s := unicodedata.normalize("NFKC", name).translate(_AR_DIGITS).translate(_AR_NORMAL).lower()) and "," not in s:
        return False
    m = _GLUED.match(s)
    return bool(m) and len(m[1]) > 1 and m[1] not in _SHORTENED


_SKEL_DROP = str.maketrans("", "", "اوي")


def spelling_key(s: str | None) -> str:
    """Arabic spelling key for search (update 1, launch day): normalize_text, then the long vowels ا و ي dropped,
    so بكتول = بيكتول and جالهوم = جلهوم; ى/ي, ة/ه, أ/إ/ا are already one. SQL: SPELLING_SQL on a normalized column."""
    return " ".join(w for w in (w.translate(_SKEL_DROP) for w in normalize_text(s).split()) if w)


def spelling_sql(col: str) -> str:
    """`spelling_key` of an already-normalized column, in SQLite (native replace, fast on every row)."""
    expr = col
    for ch in "اأإآٱوؤيىئ":                 # works on raw text too (customer names): the variants drop with them
        expr = f"replace({expr},'{ch}','')"
    return f"lower(replace({expr},'ة','ه'))"


def letters_sql(col: str) -> str:
    """A name as it is read, in SQLite: one alef, one ya, ه for ة, every other letter where it stands (`normalize_text` of the letters)."""
    expr = col
    for a, b in (("أ", "ا"), ("إ", "ا"), ("آ", "ا"), ("ٱ", "ا"), ("ى", "ي"), ("ة", "ه"), ("ؤ", "و"), ("ئ", "ي")):
        expr = f"replace({expr},'{a}','{b}')"
    return f"lower({expr})"


def _fmt_num(x: float) -> str:
    return str(int(x)) if x == int(x) else ("%.4f" % x).rstrip("0").rstrip(".")


def _norm_strength(nums: str, unit: str, per: str | None, per_unit: str | None) -> str:
    unit = _UNIT_MAP.get(unit, unit)
    parts = [float(p) for p in re.split(r"\s*/\s*", nums)]
    if unit == "g":                      # grams -> mg so '1 gm' == '1000 mg'
        parts, unit = [p * 1000 for p in parts], "mg"
    out = "/".join(_fmt_num(p) for p in parts) + unit
    if per_unit:
        out += "/" + (_fmt_num(float(per)) if per else "1") + "ml"
    return out


_CONTENT_FORMS = {"cream", "oint", "gel", "lotion", "shampoo", "spray"}


_P_SLASH = re.compile(r"(?<=[a-z\u0600-\u06ff])/(?=[a-z\u0600-\u06ff])")
_P_SR = re.compile(r"(?<![a-z])([sxemc]) r(?![a-z])")
_P_FC = re.compile(r"(?<![a-z])f c(?![a-z])")
# «Zanpin 5 mg 20 tab 640ج», «... -640 ج», «... 45.5 L.E»: the price, which many a supplier writes inside the name. Under 5 it may be a gram («1ج»)
_P_PRICE = re.compile(r"(?<= )([5-9]|\d{2,6})(\.\d+)? (?:ج(?: م)?|جنيه|le|l e|egp)(?= )")
_DASH_PRICE = re.compile(r"[-\u2013]\s*[\d.,٫٬]+\s*(?:ج|l\.?\s*e|egp)", re.I)


_ONE = r"\d+(?:[.,٫]\d+)?"
# «40-12.5 مجم», «50÷1000 م» and «5-160-12.5 مجم» are combined strengths, as «40/12.5 مجم» is: 169 of 3,556 real names, each read by eye (25/12/2026). Only the last
# number was read as one
_COMBINED = re.compile(rf"(?:(?<![\w.,٫])|(?<=[\u0621-\u064a]{{3}})|(?<=[a-z]{{3}}))({_ONE})\s*[-\u2013÷]\s*"
                       rf"(?={_ONE}(?:\s*[-\u2013÷]\s*{_ONE})*\s*(?:mc?g|مجم|ملجم|مللجم|مج|مكجم|ميكروجم|ميكروجرام|م)(?![a-z\u0600-\u06ff]))", re.I)
# but the 10 of «كيو 10-240 مجم», the 3 of «Omega 3-1000 mg» and the 12 of «ب 12-1000 مكجم» belong to the name, joined to it or not
_OF_THE_NAME = re.compile(r"(?:omega|coq|وميج[اه]|وميغ[اه]|كيو|(?<!\w)(?:[bdkq]|[بدك][يى]?))[\s.-]*(?:[1-35-79]|1[02])$", re.I)
# what is written beside a name and names nothing: where it is kept, that it is not taken back, and «#وحدة» of a card that is sold by the piece («100 وحدة» is a strength)
_P_NOTE = re.compile(r" (?:لا ?يرتجع|[تث]لاجه|(?<=[\u0621-\u064a] )وحده)(?= )")
_P_GRAM = re.compile(r"(?<= )([1-4](?:\.\d+)?|0\.\d+) ج(?= )")                      # «1 ج 14 قرص»: nothing in the box costs a pound
_P_COUNTED = re.compile(r"(?<= )(\d{1,4}) (?:قرص|ا?قراص|قراس|اقرص|كبسول|ا?مبول|لبوس|كيس|اكياس|tab|cap|amp|supp|sach)")
_STRIP = re.compile(r"شر+ا?يط|strips?")
_TIMES_STRIPS = re.compile(r"[*×xX]\s*\d+\s*(?:شر|strip)")                          # «10 قرص* 10 شريط» may be a hundred: both numbers stay, and it is asked about


def parse_name(raw: str) -> ParsedName:
    norm = normalize_text(raw)
    work = f" {norm} "
    if raw and ("-" in raw or "÷" in raw or "\u2013" in raw) and _COMBINED.search(raw):
        work = f" {normalize_text(_COMBINED.sub(lambda m: m[0] if _OF_THE_NAME.search(raw[:m.end(1)]) else m[1] + '/', raw))} "
    if "يرتجع" in work or "لاجه" in work or " وحده" in work:
        work = _P_NOTE.sub("", work)
    if " ج " in work and not _DASH_PRICE.search(raw):
        work = _P_GRAM.sub(r"\1 جم", work)
    if "/" in work:
        work = _P_SLASH.sub(" ", work)
    # "S.R." / "X.R." are normalized to "s r": rejoin so the release modifier is kept
    if " r" in work:
        work = _P_SR.sub(r"\1r ", work)         # and «S.R.75MG» is 75: a letter and a number that touch are one code («B12»)
    if "f c" in work:
        work = _P_FC.sub("fc ", work)     # F.C. = film coated (noise)
    paid = _P_PRICE.search(work) if " ج " in work or " le " in work or " l e " in work or " egp " in work or " جنيه " in work else None
    if paid:
        work = f"{work[:paid.start()]} {work[paid.end():]}"

    form = None
    for rx, code, needles in _FORM_CHECKS:
        if any(n in work for n in needles) and rx.search(work):
            form = form or code
            work = rx.sub(" ", work)

    strengths, contents = [], []
    for m in _STRENGTH_RE.finditer(work):
        unit = _UNIT_MAP.get(m.group(2), m.group(2))
        value = _norm_strength(m.group(1), m.group(2), m.group(3), m.group(4))
        is_content = (unit in ("ml", "l") and not m.group(4)) or (
            unit == "g" and form in _CONTENT_FORMS and "/" not in m.group(1))
        if is_content:
            # keep grams as g for pack content (15g tube, not 15000mg)
            if unit == "g":
                value = _fmt_num(float(m.group(1))) + "g"
            contents.append(value)
        else:
            strengths.append(value)
    work = _STRENGTH_RE.sub(" ", work)
    if paid and form in _CONTENT_FORMS and not contents and not _DASH_PRICE.search(raw):
        work, paid = f"{work} {paid[1]} ", None          # «... cream 30ج» may be thirty grams: it stays a number that nobody explains, and is asked about

    pack = None
    m = _COUNT_RE.search(work)
    if m:
        pack = int(m.group(1) or m.group(2))
        work = _COUNT_RE.sub(" ", work)
    tokens = [t for t in work.split() if t]
    if ("شر" in work or "strip" in work) and not _TIMES_STRIPS.search(raw):
        i = next((i for i, t in enumerate(tokens[1:]) if _STRIP.fullmatch(t) and tokens[i].isdigit() and int(tokens[i])), None)
        if i is not None and any(int(n) % int(tokens[i]) == 0 for n in _P_COUNTED.findall(f" {norm} ")):
            del tokens[i:i + 2]                          # «24 قرص #2شريط» holds 24, and its strips count nothing more
    nums = [i for i, t in enumerate(tokens) if t.isdigit()]
    if pack is None and nums and form:
        # with a dosage form, the last bare number is the pack count ("Omega 3 30 caps")
        pack = int(tokens[nums[-1]])
        tokens.pop(nums[-1])
    # remaining bare numbers are part of the product name ("Omega 3", "Centrum 50+"):
    # keep them, otherwise "Omega 3" and "Omega 6" would look identical
    tokens = [t for t in tokens if t not in ("'", "/")]
    modifiers = frozenset(_MOD_CANON.get(t, t) for t in tokens if t in _MODIFIERS)
    core_tokens = [t for t in tokens if t not in _NOISE or t in _MODIFIERS]
    # single letters are kept: they tell apart Anti-A / Anti-D sera, Alveolin / Alveolin-P
    core_tokens = [t for t in core_tokens if len(t) > 1 or t.isdigit() or t.isalpha()]
    return ParsedName(
        raw=raw, norm=norm, core=" ".join(sorted(core_tokens)), core_tokens=core_tokens,
        strength="+".join(strengths) if strengths else None, form=form, pack_count=pack,
        content="+".join(contents) if contents else None,
        modifiers=modifiers, skeleton=skeleton(" ".join(core_tokens)), price=paid and paid[1] + (paid[2] or ""))


# «ج.م» and «ج م» are pounds, «جم» is grams
_RAW_PRICE = re.compile(r"\s*([-\u2013]?)\s*(?<![\d.,])(\d[\d.,٫٬]*)\s*(?:ج(?:(?:\s?\.\s?|\s)م\.?)?|جنيه|l\s?\.?\s?e\.?|egp)(?![A-Za-z\u0600-\u06ff])", re.I)


def new_card_name(raw: str) -> dict:
    """What a new card takes from a supplier's name for the item: without the price inside it, and in the box of its own language. A number before «ج» is
    surely the price when a dash stands before it, or when the name says a strength, a size, a count or a shape that is not sold by the gram. In
    «زانلاك لبن 400ج» it may be the grams of the tin: it stays, and the person sees it in the box before he saves."""
    p = parse_name(raw)
    sure = p.strength or p.content or p.pack_count or p.form not in (None, "powder")
    name = _RAW_PRICE.sub(lambda m: " " if m[1] or sure and normalize_text(m[2]) == p.price else m[0], raw)
    name = " ".join((re.sub(r"\(\s*\)|\[\s*\]", " ", name) if name != raw else raw).split()) or " ".join(raw.split())
    arabic = len(re.findall("[\u0621-\u064a]", name)) > len(re.findall("[A-Za-z]", name))                    # «زانبين XR 5 مجم» is an Arabic name
    return {"name_ar" if arabic else "name_en": name}


# ---------------------------------------------------------------------------
# Script-independent consonant skeleton: lets 'بانادول' and 'panadol' meet.
_AR_SKEL = {"ب": "b", "ت": "t", "ث": "s", "ج": "g", "ح": "h", "خ": "k", "د": "d",
            "ذ": "z", "ر": "r", "ز": "z", "س": "s", "ش": "s", "ص": "s", "ض": "d",
            "ط": "t", "ظ": "z", "ع": "", "غ": "g", "ف": "f", "ق": "k", "ك": "k",
            "ل": "l", "م": "m", "ن": "n", "ه": "h", "و": "", "ي": "", "ا": "", "ء": "",
            "پ": "b", "ڤ": "f", "چ": "g", "گ": "g"}
_EN_SUBS = [("ph", "f"), ("ch", "s"), ("sh", "s"), ("th", "t"), ("ck", "k"), ("qu", "k"),
            ("x", "ks"), ("c", "k"), ("q", "k"), ("p", "b"), ("v", "f"), ("j", "g"),
            ("w", ""), ("y", "")]


_SK_AR = re.compile(r"[؀-ۿ]")
_SK_NONLAT = re.compile(r"[^a-z]")
_SK_VOWEL = re.compile(r"[aeiou]")
_SK_DOUBLE = re.compile(r"(.)\1+")


@lru_cache(maxsize=65536)
def _skeleton_word(word: str) -> str:
    """The skeleton of one word. Words repeat all over a catalog (tab, mg, brand parts), so this is cached."""
    if _SK_AR.search(word):
        w = "".join(_AR_SKEL.get(ch, "") for ch in word)
    else:
        w = _SK_NONLAT.sub("", word)
        for a, b in _EN_SUBS:
            w = w.replace(a, b)
        w = _SK_VOWEL.sub("", w)
    w = _SK_DOUBLE.sub(r"\1", w)   # collapse doubles
    return w.replace("h", "") if len(w) > 2 else w


def skeleton(text: str) -> str:
    return " ".join(w for w in map(_skeleton_word, text.split()) if w)


_UNKNOWN_MAKER = {"غير معرفه", "غير معروف", "unknown", "-"}


def dedupe_key(name: str, strength: str | None, form: str | None, pack_size: int,
               manufacturer: str | None = None) -> str:
    """Identity of an item inside one pharmacy. The same generic name from two
    manufacturers (Ampicillin 500 12 cap) is two items, so a known maker is part
    of the key; an unknown maker is left out (never guessed)."""
    p = parse_name(name)
    s = strength_norm(strength) if strength else p.strength
    f = form or p.form
    # exact form, not FORM_GROUP: cream vs gel vs ointment of one brand are different items
    # a number before «ج» may be grams on a card typed by hand («400ج», «800ج»): two such cards are asked about as near ones, never refused as one
    return "|".join([p.core, s or "", f or "", p.content or "",
                     str(p.pack_count or "") + (f"@{p.price}" if p.price else ""), str(pack_size)]) + _maker(manufacturer)


def _maker(m: str | None) -> str:
    t = normalize_text(m) if m else ""
    return f"|m:{t}" if t and t not in _UNKNOWN_MAKER else ""


def strength_norm(text: str | None) -> str | None:
    if not text:
        return None
    p = parse_name(text)
    return p.strength or normalize_text(text).replace(" ", "")


_UNIT_WORDS = {"mg", "mcg", "ug", "µg", "g", "gm", "gram", "grams", "ml", "iu", "u", "unit", "units", "%", "mmol",
               "مجم", "ملجم", "مللجم", "جم", "جرام", "مل", "ملل", "وحده"}
_ING_SPLIT = re.compile(r"\+|/|,|،|&|;|\s+and\s+|\s+with\s+|\s+و\s+", re.I)


def ingredient_key(text: str | None) -> str | None:
    """The active ingredient(s) in one comparable form: order, case, spelling marks and strengths
    are ignored, so 'Amoxicillin 875mg + Clavulanic Acid 125mg' == 'clavulanic acid / amoxicillin'.
    Deterministic, no synonyms: 'paracetamol' and 'acetaminophen' stay different (the owner can put
    them in one therapeutic group)."""
    if not text:
        return None
    parts = set()
    for p in _ING_SPLIT.split(text):
        toks = [t for t in normalize_text(p).split()
                if not re.fullmatch(r"[\d.]+%?", t) and t not in _UNIT_WORDS and t.strip("%/'")]
        if toks:
            parts.add(" ".join(toks))
    return "+".join(sorted(parts)) or None


def normalize_form(text: str | None) -> str | None:
    if not text:
        return None
    t = f" {normalize_text(text)} "
    for rx, code in _FORM_RES:
        if rx.search(t):
            return code
    return None


# The «how many in the box?» question for an item saved with pack size 1 (owner, review h-ux item 1):
# tablets and capsules are sold by the strip; a sachet box by the sachet; every other form (syrup, cream,
# drops, injection, effervescent, spray, suppository, gel, lotion, shampoo, solution, powder...) is one piece.
_STRIP_FORMS = {"tab", "cap", "chew", "lozenge"}
_SACHET_FORMS = {"sachet"}


def pack_question(form: str | None, *names: str | None) -> str | None:
    """'strips', 'sachets' or None (no question). The form is the item's saved dosage form, else read from
    its names; an item whose form is not known keeps the strips question."""
    code = (form if form in FORM_GROUP else normalize_form(form)) if form else None
    for n in names:
        if code:
            break
        code = parse_name(n).form if n else None
    if code is None or code in _STRIP_FORMS:
        return "strips"
    return "sachets" if code in _SACHET_FORMS else None


def normalize_barcode(code: str | None) -> str | None:
    if not code:
        return None
    digits = re.sub(r"\D", "", str(code).translate(_AR_DIGITS))
    if not digits:
        return None
    # Excel often turns EAN-13 into a float like 6221000012345.0 -> handled by \D strip
    return digits


def valid_gtin(code: str) -> bool:
    """GS1 check digit for EAN-8/UPC-A/EAN-13/GTIN-14."""
    if not code.isdigit() or len(code) not in (8, 12, 13, 14):
        return False
    digits = [int(c) for c in code]
    check = digits.pop()
    total = sum(d * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(digits)))
    return (10 - total % 10) % 10 == check
