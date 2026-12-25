"""Item search for the cashier, purchasing and everywhere else.

- English or Arabic name, internal code, barcode.
- Pieces of the name in any order: "asp 75" or "اسبو 75".
- Arabic spelling differences ignored (أ/إ/ا، ة/ه، ى/ي) by normalize_text.
- "%" in place of one or more letters you are unsure of: "asp%cid".
- Wrong keyboard language: "شسحخؤهي" (typed with the Arabic layout) also searches
  "aspocid", and the other way round. The caller is told so it can show it.
- The item's section as a tag: "#تلاجة" lists that section, "#تلاجة lan" searches inside it.
"""
from __future__ import annotations

import logging
import re

from . import merge_items
from ..core.numbers import normalize_digits
from ..core.permissions import Context
from ..db import Database
from . import gs1
from .normalize import normalize_barcode, normalize_text, parse_name, spelling_key, spelling_sql

log = logging.getLogger("pharm.search")

# Windows Arabic (101) layout: English key -> Arabic character
_EN_AR = {
    "q": "ض", "w": "ص", "e": "ث", "r": "ق", "t": "ف", "y": "غ", "u": "ع", "i": "ه", "o": "خ", "p": "ح",
    "[": "ج", "]": "د", "a": "ش", "s": "س", "d": "ي", "f": "ب", "g": "ل", "h": "ا", "j": "ت", "k": "ن",
    "l": "م", ";": "ك", "'": "ط", "z": "ئ", "x": "ء", "c": "ؤ", "v": "ر", "b": "لا", "n": "ى", "m": "ة",
    ",": "و", ".": "ز", "/": "ظ", "`": "ذ",
}
_AR_EN = {v: k for k, v in _EN_AR.items() if len(v) == 1}
# with Shift: أ is H, إ is Y, آ is N, and the vowel marks sit on Q W E R A S X (tatweel on J)
_AR_EN.update({"أ": "h", "إ": "y", "آ": "n", "َ": "q", "ً": "w", "ُ": "e", "ٌ": "r", "ِ": "a", "ٍ": "s", "ْ": "x", "ـ": "j"})
# one key, two letters: B types «لا»; with Shift, B types «لآ», G «لأ» and T «لإ» (also as one-sign forms)
_AR_PAIRS = (("ﻵ", "لآ"), ("ﻷ", "لأ"), ("ﻹ", "لإ"), ("ﻻ", "لا"))
_AR_KEYS = (("لآ", "b"), ("لأ", "g"), ("لإ", "t"))
FUZZY_MAX = 160
_ARABIC = re.compile(r"[؀-ۿﭐ-﷿ﹰ-﻿]")
_LATIN = re.compile(r"[a-z]", re.I)
_KEYS = re.compile(r"(?<=\d)[.,/](?=\d)|(.)", re.S)      # each key by itself; a sign between two digits (7.5, 5/160) is one on both keyboards


def layout_variants(q: str) -> list[str]:
    """The same physical keys typed with the other keyboard language (Windows Arabic 101 <-> US QWERTY), most
    likely reading first; empty if the query mixes both scripts or has no letters. The B key types «لا», two
    letters that are also G then H: both readings are offered, B first."""
    s = q.strip()
    if not s:
        return []
    if _ARABIC.search(s) and not _LATIN.search(s):
        for sign, letters in _AR_PAIRS:
            s = s.replace(sign, letters)
        for letters, key in _AR_KEYS:
            s = s.replace(letters, key.upper())          # upper case marks "already a key" (the rest is Arabic)
        out = []
        for text in dict.fromkeys((s.replace("لا", "B"), s)):
            alt = "".join(ch.lower() if "A" <= ch <= "Z" else _AR_EN.get(ch, ch) for ch in text)
            if _LATIN.search(alt):
                out.append(alt)
        return out
    if _LATIN.search(s) and not _ARABIC.search(s):
        return [_KEYS.sub(lambda m: _EN_AR.get(m[1], m[1]) if m[1] else m[0], s.lower())]
    return []


def swap_layout(q: str) -> str | None:
    """The same keys typed with the other keyboard language, or None if mixed/not letters."""
    return next(iter(layout_variants(q)), None)


# a query meant in English but typed on the Arabic layout comes out as Arabic letters only: the keys that
# give ك ط ج د ذ و ز ظ are punctuation in English, so a mapped query with ; ' [ ] ` , . / where a letter would
# stand was Arabic (beside a digit the sign is a strength: 2.5, 5/160)
_SIGN_FOR_LETTER = re.compile(r"[;\[\]`]|(?<=[a-z])[,./'](?!\d)|[,./'](?=[a-z])")
_ARABIC_KEYS = re.compile(r"[;\[\]`]|,(?=[a-z;,])|(?<=[a-z;,]),(?!\s|$)", re.I)      # keys that are signs in English and letters in Arabic, where a letter would stand
LAYOUT_MIN_KEYS = 3    # fewer letters than this are not read as English ahead of an Arabic spelling guess
LAYOUT_GUESS_MIN = 0.6  # a guess from the other layout must be this close, as written, to a name in that script


def _letters(word: str) -> int:
    return sum(ch.isalpha() for ch in word)


def _scraps(mapped: str) -> bool:
    """An Arabic word on the English keys, and what is left of it without its signs is no name: «كونكورد» is ";,k;,v]", and
    the k and the v of it were found in another medicine (the testers' day, 24/12/2026)."""
    return bool(_SIGN_FOR_LETTER.search(mapped)) and any(0 < _letters(w) < LAYOUT_MIN_KEYS for w in normalize_text(mapped).split())


def _patterns(q: str) -> list[str]:
    toks = []
    for t in normalize_text(q).replace("%", " % ").split():
        toks.append(t)
    # glue "%" back to its neighbours: "asp % cid" -> "asp%cid"
    glued = " ".join(toks).replace(" % ", "%").replace("% ", "%").replace(" %", "%")
    return [f"%{t.strip('%')}%" if t.strip("%") else "%" for t in glued.split() if t.strip("%")]


def _cat_sql(category: str | None) -> tuple[str, tuple]:
    if not category:
        return "", ()
    if category == "none":
        return " AND category_id IS NULL", ()
    return " AND category_id=?", (category,)


def _tag_key(name: str | None) -> str:
    # ث written ت (ثلاجة / تلاجة) and the spaces of a name of several words ("_" in the tag) are one
    return normalize_text(str(name or "").replace("_", " ")).replace("ث", "ت").replace(" ", "")


def _section_tag(db: Database, org_id: str, q: str) -> tuple[dict | None, str]:
    """«#تلاجة lan» -> (the section, "lan"). Owner request 30 (2/12): the item's section is its tag. The whole
    name first, then a name that starts with what was typed. Sections are a handful of rows read once, and only
    for a query that starts with #, so the ordinary search does not change."""
    tag, _, rest = q[1:].strip().partition(" ")
    key = _tag_key(tag)
    if not key:
        return None, rest.strip()
    cats = [dict(r) for r in db.all("SELECT id, name FROM categories WHERE org_id=? AND is_active=1"
                                    " ORDER BY sort, name", (org_id,))]
    hit = (next((c for c in cats if _tag_key(c["name"]) == key), None)
           or next((c for c in cats if _tag_key(c["name"]).startswith(key)), None))
    return hit, rest.strip()


def _by_name(db: Database, org_id: str, q: str, limit: int, category: str | None = None) -> list[dict]:
    pats = _patterns(q)
    if not pats:
        return []
    csql, cparams = _cat_sql(category)
    where = " AND ".join("(name_norm LIKE ? OR coalesce(name_ar_norm,'') LIKE ?)" for _ in pats)
    params: list = []
    for p in pats:
        params += [p, p]
    first = pats[0].lstrip("%")
    # the name typed in full comes first, then names that start with what was typed: on the sale screen
    # Enter adds the first row, so «صنف ب» typed in full must not offer «صنف أ» above it
    whole = normalize_text(q)
    # and of two that begin alike, the one in which more of his words stand whole: «زوكا كريم» was answered with «زوكاهيل كريم» when that card's name was the
    # shorter one, and Enter sold it (25/12/2026). One letter or two are a word he has not finished; a number is that number
    words = [f" {w} " for w in (p.strip("%") for p in pats) if "%" not in w and (len(w) > 2 or w.isdigit())]
    standing = " + ".join(["(instr(' ' || name_norm || ' ' || coalesce(name_ar_norm,'') || ' ', ?) > 0)"] * len(words))
    rows = db.all(f"SELECT * FROM items WHERE org_id=? AND status='active' AND {where}{csql}"
                  " ORDER BY (name_norm=? OR coalesce(name_ar_norm,'')=?) DESC,"
                  " (substr(name_norm,1,length(?))=? OR substr(coalesce(name_ar_norm,''),1,length(?))=?) DESC,"
                  f" (name_norm LIKE ? OR coalesce(name_ar_norm,'') LIKE ?) DESC, {standing + ' DESC, ' if words else ''}length(name_norm)"
                  " LIMIT ?", (org_id, *params, *cparams, whole, whole, whole, whole, whole, whole, first, first, *words, limit))
    return [dict(r) for r in rows]


def _by_spelling(db: Database, org_id: str, q: str, limit: int, category: str | None, skip: set) -> list[dict]:
    """Arabic spelling variants (update 1): بكتول / بيكتول, ى / ي, ة / ه, every word of the query in the name's
    spelling key (`spelling_key` / `spelling_sql`); only after the exact patterns found too few."""
    words = normalize_text(q).split()
    ar = [spelling_key(w) for w in words if _ARABIC.search(w)]
    ar = [w for w in ar if w]
    if not ar:
        return []
    other = [w for w in words if not _ARABIC.search(w)]          # a strength or a Latin word stays required (Codex #400)
    csql, cparams = _cat_sql(category)
    col = spelling_sql("coalesce(name_ar_norm,'')")
    # the spelling key of a column is ten replace() calls a row: on 30,000 names that alone was 60 ms (#461).
    # Cheap tests first, so it runs only on rows that can match: the other words, then the letters of each
    # Arabic word in their order with anything between them (what dropping the long vowels leaves).
    where = " AND ".join(["(name_norm LIKE ? OR coalesce(name_ar_norm,'') LIKE ?)"] * len(other)
                         + ["name_ar_norm LIKE ?"] * len(ar) + [f"{col} LIKE ?"] * len(ar))
    params = []
    for w in other:
        params += [f"%{w}%", f"%{w}%"]
    params += ["%" + "%".join(t) + "%" for t in ar] + [f"%{t}%" for t in ar]
    rows = db.all(f"SELECT * FROM items WHERE org_id=? AND status='active' AND {where}{csql}"
                  " ORDER BY length(coalesce(name_ar_norm,'')) LIMIT ?",
                  (org_id, *params, *cparams, limit + len(skip)))
    return [dict(r) for r in rows if r["id"] not in skip]


def _other_number(db: Database, org_id: str, q: str, limit: int, category: str | None = None) -> list[dict]:
    """«vexal 7.5» where Vexal is there in 500 only: the items whose name holds every word he typed, whatever their
    number. Closer to what he asked than a name that only resembles it and has a 7.5."""
    from .matching import name_words
    words = name_words(parse_name(q))
    if not any(ch.isdigit() for ch in q) or max(map(_letters, words), default=0) < LAYOUT_MIN_KEYS:
        return []
    return _by_name(db, org_id, " ".join(words), limit, category)


def _exact_code(db: Database, org_id: str, q: str) -> list[dict]:
    """The code typed in full comes first (launch day: «3796» found nothing): the item code as typed or in any
    letter case, and E<code> (an E-Stock item moved without a code of its own gets E + its E-Stock id)."""
    # read from the code index alone (a third of the time of reading every item row, #461); an item without
    # a code cannot match
    rows = [dict(r) for r in db.all("SELECT * FROM items INDEXED BY ux_items_org_code WHERE org_id=? AND code IS NOT NULL"
                                    " AND (lower(code)=lower(?) OR code=?) ORDER BY code=? DESC", (org_id, q, f"E{q}", q))]
    return [r for r in merge_items.follow(db, org_id, rows) if r["status"] == "active"]      # the code of a card merged into another finds that one


def _code_of(r: dict) -> str:
    """The code a row answered to: its own, or that of the card that was merged into it."""
    return r.get("asked") or r.get("code") or ""


_LABEL_KEY = re.compile(r"[0-9a-f]{12}")


def _own_label(db: Database, org_id: str, q: str) -> dict | None:
    """#292: an item with no barcode and no code gets a label whose bars hold the last 12 characters of its id
    (printing/labels.label_value). Scanning that label found nothing, so the program refused its own label. The
    scanner types those 12 characters, on the Arabic keyboard too (the letters a-f come as Arabic letters), so
    the query and its other-layout reading are both tried. Asked only for an exact 12-character key that no
    barcode answered (a real barcode is looked up first); ids end in 62 random bits, so two items never share
    one. Like a barcode, the key finds a stopped item too: the sale says why it cannot be sold."""
    from ..core.numbers import DIGIT_TABLE
    q = q.strip()
    if not 12 <= len(q) <= 24:                   # 12 keys; «لا» is one key typed as two letters
        return None
    for text in (q, *(layout_variants(q) if _ARABIC.search(q) else ())):
        key = text.translate(DIGIT_TABLE).lower()
        if not _LABEL_KEY.fullmatch(key):
            continue
        rows = db.all("SELECT * FROM items WHERE org_id=? AND substr(id, -12)=? LIMIT 2", (org_id, key))
        if len(rows) == 1:                   # two items on one key (never by design): no silent pick
            return dict(rows[0])
    return None


def search(db: Database, ctx: Context, q: str, limit: int = 20, category: str | None = None,
           scan: bool = False) -> dict:
    """{'items': [...], 'hint': None | {'kind': 'layout', 'query': 'aspocid'}}.
    Hidden items are left out for people without items.hidden.
    scan=True: the query is a code off a scanner or the camera, and only what that code IS answers (see _scan)."""
    r = _search(db, ctx, q, limit, category, scan)
    r["items"] = merge_items.follow(db, ctx.org_id, r["items"])
    if q and not scan and not category:
        old = merge_items.by_old_name(db, ctx.org_id, q)
        if old and (r["hint"] or {}).get("kind") in ("spelling", "fuzzy", "layout"):
            r = {**r, "items": old[:limit], "hint": None}      # he named it, by the name of a card that is in it now: no guess stands beside it
        elif old:
            r["items"] = list({i["id"]: i for i in (*r["items"], *old)}.values())[:limit]
    if not ctx.can("items.hidden"):
        r["items"] = [i for i in r["items"] if not i.get("hidden")]
    return r


def _scan(db: Database, ctx: Context, q: str, limit: int) -> dict:
    """A code that came off a barcode answers with the item it is, never with a name that looks like it.

    The ordinary search is right for typing: it falls back to names, to spelling guesses and to the other keyboard
    layout. A scanner (or the camera) does not type - it reads a whole code - so those guesses are exactly wrong
    here: a code nobody registered would come back as an item whose name happens to hold those digits, and the
    sale screen would put that item on a customer's bill. Only a barcode (matched by GTIN through item_barcodes), a
    GS1 2D code, a label this program printed, or an item code typed in full answers; anything else is
    "not_registered" and the screen offers the name search instead.

    A stopped item's barcode still answers, as it does in the plain search: the item is returned with its
    status, and the sale screen refuses it with a message that names the item and says it is suspended. What this
    function must not do is answer "not on any item", which names a different problem than the one the cashier has.
    """
    found: dict[str, dict] = {}
    hint = None
    code = gs1.parse(q)
    if code:                                     # 2D code on the pack: GTIN + expiry + batch
        keys = gs1.gtin_keys(code["gtin"])
        for row in db.all(f"SELECT DISTINCT i.* FROM item_barcodes b JOIN items i ON i.id=b.item_id"
                          f" WHERE b.org_id=? AND b.barcode IN ({','.join('?' * len(keys))})",
                          (ctx.org_id, *keys)):
            found.setdefault(row["id"], dict(row))
        hint = {"kind": "gs1", **code}
    else:
        bc = normalize_barcode(q)
        if bc and len(bc) >= 6 and bc == q:
            keys = gs1.gtin_keys(bc)
            for row in db.all(f"SELECT DISTINCT i.* FROM item_barcodes b JOIN items i ON i.id=b.item_id"
                              f" WHERE b.org_id=? AND b.barcode IN ({','.join('?' * len(keys))})",
                              (ctx.org_id, *keys)):
                found.setdefault(row["id"], dict(row))
        # one kind of answer, in the plain search's own order: a barcode, then this program's label, then the item
        # code. Never a mix: digits that are one item's barcode and another item's code are the barcode's item
        if not found:
            own = _own_label(db, ctx.org_id, q)  # a label this program printed for an item with no barcode (#292)
            if own:
                found[own["id"]] = own
        if not found:
            codes = _exact_code(db, ctx.org_id, q)
            # the code read in full answers alone, never together with its E-prefixed twin (_exact_code also
            # matches E<code>, the E-Stock item moved without a code of its own): two answers for a label the shop
            # printed would leave the cashier picking
            for row in [r for r in codes if _code_of(r).lower() == q.lower()] or codes:
                found.setdefault(row["id"], row)
    items = list(found.values())[:limit]
    if not items and hint is None:
        hint = {"kind": "not_registered", "code": q}
    return {"items": items, "hint": hint}


def _search(db: Database, ctx: Context, q: str, limit: int = 20, category: str | None = None,
            scan: bool = False) -> dict:
    ctx.require("items.read")
    q = (q or "").strip()[:100]
    if q.startswith("#"):
        section, rest = _section_tag(db, ctx.org_id, q)
        if not section or (category and category != section["id"]):
            return {"items": [], "hint": {"kind": "section_unknown"} if not section else None}
        # a code or barcode after the tag is looked up without the section: keep the tag's promise. A code
        # typed in full matches two items at most (the code, and E + the code), so two rows more are asked
        # for and an item outside the section never takes the place of one inside it
        r = _search(db, ctx, rest, limit + 2, section["id"], scan)
        r["items"] = [i for i in r["items"] if i.get("category_id") == section["id"]][:limit]
        r["hint"] = r["hint"] or {"kind": "section", "section": section["name"]}
        return r
    q = normalize_digits(q)                      # a barcode or a code typed in Arabic digits is the same one (names already were)
    if scan:
        return _scan(db, ctx, q, limit)
    if not q:
        csql, cparams = _cat_sql(category)
        rows = db.all(f"SELECT * FROM items WHERE org_id=? AND status='active'{csql}"
                      " ORDER BY coalesce(name_en, name_ar) LIMIT ?", (ctx.org_id, *cparams, limit))
        return {"items": [dict(r) for r in rows], "hint": None}
    code = gs1.parse(q)
    if code:                                     # 2D code on the pack: GTIN + expiry + batch
        keys = gs1.gtin_keys(code["gtin"])
        rows = db.all(f"SELECT DISTINCT i.* FROM item_barcodes b JOIN items i ON i.id=b.item_id WHERE b.org_id=?"
                      f" AND b.barcode IN ({','.join('?' * len(keys))})", (ctx.org_id, *keys))
        return {"items": [dict(r) for r in rows], "hint": {"kind": "gs1", **code}}
    bc = normalize_barcode(q)
    if bc and len(bc) >= 6 and bc == q:
        keys = gs1.gtin_keys(bc)
        r = db.one(f"SELECT i.* FROM item_barcodes b JOIN items i ON i.id=b.item_id"
                   f" WHERE b.org_id=? AND b.barcode IN ({','.join('?' * len(keys))})", (ctx.org_id, *keys))
        if r:
            return {"items": [dict(r)], "hint": None}
    own = _own_label(db, ctx.org_id, q)
    if own:                                      # a label this program printed for an item with no barcode (#292)
        return {"items": [own], "hint": None}
    arabic = next(iter(layout_variants(q)), "") if _ARABIC_KEYS.search(q) else ""
    if len(_ARABIC.findall(arabic)) >= LAYOUT_MIN_KEYS:
        # «;,k;,v» is «كونكور» typed with the keyboard left on English: ; and , inside a word are letters there, and no English name holds
        # them. What was left of it («k v») found other medicines, the first of them marked for Enter (the testers' day, 23/12/2026)
        rows = _by_name(db, ctx.org_id, arabic, limit, category)
        if rows:
            return {"items": rows[:limit], "hint": {"kind": "layout", "query": arabic}}
    codes = _exact_code(db, ctx.org_id, q)
    if re.fullmatch(r"[0-9]{3,5}", q) and codes and _code_of(codes[0]) == q:
        # Printed short codes are exact identifiers, even if another item's name contains the digits.
        return {"items": [codes[0]], "hint": None}
    found: dict[str, dict] = {}
    for r in codes:
        found.setdefault(r["id"], r)
    for row in _by_name(db, ctx.org_id, q, limit, category):
        found.setdefault(row["id"], row)
    hint = None
    alts = [a for a in layout_variants(q) if _ARABIC.search(a) or not _scraps(a)]
    plain = [a for a in alts if _ARABIC.search(a) or not _SIGN_FOR_LETTER.search(a)]      # the mapped text can be a name
    tried = set()
    if not found:
        # nothing as typed: the same keys on the other layout, before any guess by spelling. Only a mapped
        # query that reads as plain English may go first, so «بكتول» (f;j,g) still gets its spelling guess,
        # and only from three letters: «سا» is "sh", and two letters match too much to outrank a guess.
        for alt in plain:
            if _ARABIC.search(alt) or len(_LATIN.findall(alt)) < LAYOUT_MIN_KEYS:
                continue
            tried.add(alt)
            for row in _by_name(db, ctx.org_id, alt, limit, category):
                found.setdefault(row["id"], row)
            if found:
                return {"items": list(found.values())[:limit], "hint": {"kind": "layout", "query": alt}}
        rows = _other_number(db, ctx.org_id, q, limit, category)
        if rows:
            return {"items": rows, "hint": {"kind": "fuzzy"}}
    if len(found) < limit and "%" not in q:
        exact = bool(found)
        for row in _by_spelling(db, ctx.org_id, q, limit - len(found), category, set(found)):
            row["match"] = "spelling"            # per row: the hint is decided again after a stock filter (Codex #400)
            found.setdefault(row["id"], row)
        if found and not exact:
            hint = {"kind": "spelling"}          # a guess by spelling: Enter on the sale screen never adds it alone
    if not found:
        for alt in alts:
            if alt in tried:
                continue
            for row in _by_name(db, ctx.org_id, alt, limit, category):
                found.setdefault(row["id"], row)
            if found:
                hint = {"kind": "layout", "query": alt}
                break
    if not found and "%" not in q and not category:
        from . import matching
        # guesses: the sale screen asks for 500 rows to sort and filter by stock. Every guess that was compared
        # is handed over for that (FUZZY_MAX at most, so an in-stock guess is not cut before its balance is
        # read, Codex on #483), and they are read in one query (500 single reads cost more than the search)
        most = min(limit, FUZZY_MAX)
        guess = lambda text: matching.fuzzy_candidates(db, ctx.org_id, text, most, compare=FUZZY_MAX,   # noqa: E731
                                                       sure_from=None)        # guesses for a person: no proof asked

        def near(text: str, least: float, same_script: bool = False) -> list[dict]:
            ids = [c.item_id for c in guess(text) if not least or matching.letters_similarity(
                db, ctx.org_id, text, c.item_id, same_script) >= least]
            rows = {r["id"]: dict(r) for r in db.all(
                f"SELECT * FROM items WHERE org_id=? AND id IN ({','.join('?' * len(ids))})", (ctx.org_id, *ids))} if ids else {}
            return [rows[i] for i in ids if i in rows]

        # a number he typed may bring a name of its own, so then the letters have to be near by themselves
        rows, hint = near(q, matching.SUGGEST_MIN if any(map(str.isdigit, q)) else 0), {"kind": "fuzzy"}
        if not rows:
            # a misspelt name typed on the wrong layout. Only when there is no guess as typed (a weak right
            # guess is never replaced), and only guesses that are close, as written, to a name in the mapped
            # query's own script: the keys of an ordinary English typo are Arabic gibberish whose consonants
            # can resemble anything (review, 26/11: "banadol" must not become Lasix).
            for alt in plain:
                rows = _other_number(db, ctx.org_id, alt, limit) or near(alt, LAYOUT_GUESS_MIN, same_script=True)
                if rows:
                    hint = {"kind": "layout", "query": alt, "guess": True}
                    break
        for row in rows:
            found.setdefault(row["id"], row)
        if not found:
            hint = None
    return {"items": list(found.values())[:limit], "hint": hint}


# Which reading of the names (`normalize_text`, `parse_name`) the kept keys are of, for each pharmacy in org_settings. Raise it with every change that reads
# a name otherwise: they are read again once, at the next start. 1 was release 43, the points alone; it wrote «names_read_with_their_point». 2: the thousands
# and the commas; 3: a price written inside the name; 4: «40 م», «60 ملل», «30 ق», «جيل»; 5: no name reads otherwise, and what was tied by itself
# before `matching.still_linked` is asked by its rules, once; 6: «40-12.5 مجم», «24 قرص #2شريط», «30قراص», «#وحدة», «ثلاجة», «1 ج»
READING, READING_KEY = 6, "names_reading"
_READ_OTHERWISE = re.compile(r"[.,٫٬،]\s*[0-9٠-٩]|[0-9٠-٩]\s*(?:ج|l\.?\s*e|egp|ق(?!\w)|م(?!\w)|ملل|مل[يى]|مكجم|ميكروجم)|جيل|امبول[ةه]"
                             r"|[0-9٠-٩]\s*[-\u2013÷]\s*[0-9٠-٩]|شر+ا?يط|strip|قرا[صس]|[تث]لاج|يرتجع|وحد", re.I)            # what a name must hold for a new reading to touch it


def _read_again(db: Database) -> None:
    """«.5 mg» was kept as 5 and «1,000 mg» as 1 (`normalize_text` until 25/12/2026). The cards, the spellings learned and the lines of the
    suppliers' lists that hold such a number are read again, once in each pharmacy, and only what reads otherwise is written: its keys,
    never a name. A line of a list that the program had linked by itself, and that reads otherwise or that today's rules deny, is looked at again, and so are one
    that it did not find and one of an invoice that is not approved yet; what a person said stays."""
    from . import matching
    from .service import read_from_names
    for org in [r["id"] for r in db.all("SELECT id FROM organizations")]:
        done = db.one("SELECT value FROM org_settings WHERE org_id=? AND key=?", (org, READING_KEY))
        if done and int(done["value"]) >= READING:
            continue
        otherwise = lambda sql, *names: [r["id"] for r in db.all(sql, (org,)) if any(_READ_OTHERWISE.search(r[n] or "") for n in names)]      # noqa: E731
        with db.transaction():
            for iid in otherwise("SELECT id, name_en, name_ar, strength FROM items WHERE org_id=? ORDER BY rowid", "name_en", "name_ar", "strength"):
                it = dict(db.one("SELECT * FROM items WHERE org_id=? AND id=?", (org, iid)))
                keys = {**read_from_names(it), "name_ar_norm": normalize_text(it["name_ar"]) or None}
                if keys["dedupe_key"] != it["dedupe_key"] and db.one("SELECT 1 FROM items WHERE org_id=? AND dedupe_key=?", (org, keys["dedupe_key"])):
                    keys["dedupe_key"] += f"|dup:{iid}"          # «.5» beside «0.5»: one name now, and still two cards
                if any(it[k] != v for k, v in keys.items()):
                    db.execute(f"UPDATE items SET {', '.join(f'{k}=?' for k in keys)} WHERE org_id=? AND id=?", (*keys.values(), org, iid))
            for aid in otherwise("SELECT id, alias_raw FROM item_aliases WHERE org_id=?", "alias_raw"):
                a = db.one("SELECT supplier_key, alias_raw, alias_norm FROM item_aliases WHERE org_id=? AND id=?", (org, aid))
                norm = normalize_text(a["alias_raw"])
                if norm != a["alias_norm"]:
                    if db.one("SELECT 1 FROM item_aliases WHERE org_id=? AND supplier_key=? AND alias_norm=?", (org, a["supplier_key"], norm)):
                        norm += f"|{aid}"                         # the right writing is known already: this one answers nobody
                    db.execute("UPDATE item_aliases SET alias_norm=? WHERE org_id=? AND id=?", (norm, org, aid))
            for lid in otherwise("SELECT id, raw_name FROM supplier_list_lines WHERE org_id=?", "raw_name"):
                l = db.one("SELECT raw_name, name_norm FROM supplier_list_lines WHERE org_id=? AND id=?", (org, lid))
                if normalize_text(l["raw_name"]) == l["name_norm"]:
                    continue
                db.execute("UPDATE supplier_list_lines SET name_norm=? WHERE org_id=? AND id=?", (normalize_text(l["raw_name"]), org, lid))
                db.execute("UPDATE supplier_list_lines SET match_status='new', match_method=NULL, match_score=NULL, item_id=NULL WHERE org_id=? AND id=?"
                           " AND match_status='auto'", (org, lid))
        # what an earlier release linked by itself, in a list that is still compared or an invoice not approved yet, asked by the rules of today: these alone are looked at again
        doubted = lambda sql: [r for r in db.all(sql, (org,)) if not matching.still_linked(                                                    # noqa: E731
            db, org, raw_name=r["raw_name"], item_id=r["item_id"], method=r["match_method"], supplier_id=r["supplier_id"])]
        listed = doubted("SELECT x.id, x.raw_name, x.item_id, x.match_method, l.supplier_id FROM supplier_list_lines x JOIN supplier_lists l ON l.id=x.list_id"
                         " WHERE x.org_id=? AND l.org_id=x.org_id AND l.status='current' AND x.match_status='auto'")
        bought = doubted("SELECT x.id, x.raw_name, x.raw_code, x.raw_barcode, x.item_id, x.match_method, x.match_score, p.supplier_id FROM purchase_invoice_lines x"
                         " JOIN purchase_invoices p ON p.id=x.invoice_id WHERE x.org_id=? AND p.org_id=x.org_id AND p.status='draft' AND x.match_status='auto'")
        with db.transaction():
            for r in listed:
                db.execute("UPDATE supplier_list_lines SET match_status='new', match_method=NULL, match_score=NULL, item_id=NULL WHERE org_id=? AND id=?"
                           " AND match_status='auto'", (org, r["id"]))
            for r in bought:                                        # as an invoice read today: the card that the paper names first. Never by itself, and no line loses its card
                m = matching.match_line(db, org, raw_name=r["raw_name"], raw_code=r["raw_code"], raw_barcode=r["raw_barcode"], supplier_id=r["supplier_id"])
                now = (m.item_id, m.method, m.score) if m.item_id else (r["item_id"], r["match_method"], r["match_score"])
                db.execute("UPDATE purchase_invoice_lines SET item_id=?, match_method=?, match_score=?, match_status='suggested' WHERE org_id=? AND id=?"
                           " AND match_status='auto'", (*now, org, r["id"]))
            # «غير موجود», or a guess, in a list that is still compared: the item may be found by the new reading, and nobody has answered it yet
            db.execute("UPDATE supplier_list_lines SET match_status='new', match_method=NULL, match_score=NULL, item_id=NULL WHERE org_id=? AND match_status IN"
                       " ('suggested','unmatched') AND list_id IN (SELECT id FROM supplier_lists WHERE org_id=? AND status='current')", (org, org))
            db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?,?,?) ON CONFLICT (org_id, key) DO UPDATE SET value=excluded.value", (org, READING_KEY, str(READING)))


def backfill_search_keys(db: Database) -> int:
    """Fill name_ar_norm for items saved before Arabic search existed (runs once, fast)."""
    try:
        _read_again(db)
    except Exception:                     # it never keeps the program from starting: the keys stay as they were, and the next start asks again
        log.exception("the names were not read again")
    rows = db.all("SELECT id, name_ar FROM items WHERE name_ar_norm IS NULL AND name_ar IS NOT NULL"
                  " AND name_ar <> ''")
    if not rows:
        return 0
    with db.transaction():
        for r in rows:
            db.execute("UPDATE items SET name_ar_norm=? WHERE id=?", (normalize_text(r["name_ar"]), r["id"]))
    return len(rows)
