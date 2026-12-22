# معطّل بقرار 22/12/2026: لا يُستورد ولا يُنادى من أي مكان، ولا مسار يصل إليه، حتى يحقق قاعدة
# المطابقة التامة (كل رقم في الرسالة إما كمية مقروءة أو موجود في اسم الصنف المطابق).
"""المساعد المحلي لكشكول النواقص: يقرأ نص الرسالة ويقترح الصنف والكمية — يقترح فقط ولا يكتب شيئًا.

The owner asked for an assistant inside the shortage book that reads the message and suggests the item and the
quantity (21/12/2026), and the agreed plan added one thing to it: a message may name more than one item
(«أموكسيسيلين وبنادول»), and the assistant may propose a card for each of them, each accepted on its own. It
never splits a message into records by itself: its only write is its own suggestion row, and the real write
stays `shortage_book.convert()` in the hand of the person who holds `shortages.convert`.

This module is free, offline, deterministic and answers in milliseconds:
- it turns each piece of the sentence into a search query and a quantity; the matching itself is
  `catalog.search.search`, which already knows the pharmacy's Arabic spellings, its learned aliases, its
  supplier codes and its barcodes;
- one clear winner becomes a card. Two close candidates, or nothing close enough, produce no card at all: the
  assistant says nothing rather than guess between two strengths or two forms;
- the quantity comes only from what the person wrote. A sentence with no number gets no quantity, and the card
  then offers the item alone;
- every suggestion carries the reason it was made, and the candidates it saw, so a person can check it and a
  rejected suggestion can teach the vocabulary file later.
"""
from __future__ import annotations

import re

from ..catalog import normalize
from ..catalog import search as catalog_search
from ..core.numbers import DIGIT_TABLE
from ..core.permissions import Context
from ..db import Database

# الأرقام كما تُكتب في المحادثة: ٢ و 2، وكلمات مثل «اتنين» و«نص» و«ربع».
_NUMBER_WORDS: dict[str, int] = {
    "واحد": 1, "واحدة": 1, "اتنين": 2, "اثنين": 2, "اتنتين": 2, "تلاتة": 3, "ثلاث": 3,
    "ثلاثة": 3, "تلات": 3, "اربعة": 4, "أربعة": 4, "اربع": 4, "خمسة": 5, "خمس": 5, "ستة": 6, "ست": 6,
    "سبعة": 7, "سبع": 7, "تمانية": 8, "ثمانية": 8, "تمن": 8, "تسعة": 9, "تسع": 9, "عشرة": 10, "عشر": 10,
    "عشرين": 20, "عشرون": 20, "تلاتين": 30, "ثلاثين": 30, "اربعين": 40, "أربعين": 40, "خمسين": 50,
    "ستين": 60, "سبعين": 70, "تمانين": 80, "ثمانين": 80, "تسعين": 90, "مية": 100, "مائة": 100,
    "ميتين": 200, "مائتين": 200,
}
# كلمات الوحدة: تُزال من نص البحث حتى يبقى اسم الصنف وحده، ولا تُقرأ كمية.
_UNIT_WORDS = {
    "علبة", "علب", "علبه", "شريط", "شرايط", "شرائط", "كيس", "اكياس", "أكياس", "امبول", "أمبول", "امبولات",
    "برطمان", "برطمانات", "زجاجة", "زجاجه", "كرتونة", "كرتونه", "كراتين", "باكت", "باكيت", "بوكس", "دستة",
    "وحدة", "وحدات", "قطعة", "قطع", "حبة", "حبات", "قرص", "اقراص", "أقراص", "لبوس", "نقط", "فيال",
}
# كلمات الحالة التي لا تعني صنفًا: «خلص» و«ناقص» و«اطلب» تقال في كل رسالة تقريبًا.
_STOP_WORDS = {
    "خلص", "خلصت", "ناقص", "ناقصة", "مش", "غير", "موجود", "موجودة", "مفيش", "لا", "يوجد", "اطلب", "اطلبوا",
    "محتاج", "محتاجين", "عايز", "عايزين", "من", "على", "في", "الرف", "الرفوف", "الصيدلية",
    "المخزن", "باقي", "فاضل", "كام", "منه", "منها", "برجاء", "لو", "سمحت", "يا", "ريت", "ياريت", "مطلوب",
    "وصل", "وصلت", "وصلوا", "جديد", "الكمية", "عدد", "برشام", "دوا", "علاج", "صنف", "الصنف", "هذا", "هذه",
    "خلصوا", "ناقصين", "محتاجينه", "محتاجينها", "برضه", "كمان", "تاني", "تانى",
}
_NUM = re.compile(r"^\d{1,6}$")
# كسر مكتوب بفاصلة عشرية: «1.5» أو «١٫٥» (بعد تحويل الأرقام العربية). الكسر ليس كمية أبدًا: لا نصف علبة
# في كارت الصنف، والاقتراح يعرض الصنف وحده بلا كمية. يُفحص قبل إزالة الترقيم، وإلا صار «1.5» خمسة عشر.
_FRACTION = re.compile(r"^\d{1,6}[.\u066B]\d{1,6}$")
# ما يُقصّ من طرفي الكلمة قبل فحص الكسر: علامات ترقيم حول الرقم لا داخله («(1.5)» أو «1.5،»).
_TRIM = ".,;:!?()[]{}\u00ab\u00bb\"'\u2026\u060c\u061b"
# كسر بالكلام: «ونص»، «وربع»، «إلا ربع»، «نص علبة»، «وثلاثة أرباع». أي كسر في الرسالة يلغي الكمية كلها:
# لا نصف علبة في كارت الصنف، والاقتراح يعرض الصنف وحده بلا كمية.
_FRACTION_WORDS = {"نص", "نصف", "ربع", "أرباع", "ارباع", "ربعاً", "نصفاً"}
# صيغ المثنى: «علبتين» كمية ٢، وهي كلمة واحدة لا رقم بجانبها.
_DUAL = {"علبتين": 2, "شريطين": 2, "كيسين": 2, "برطمانين": 2, "امبولتين": 2, "أمبولتين": 2, "كرتونتين": 2,
         "باكيتين": 2, "زجاجتين": 2, "قرصين": 2, "حبتين": 2, "قطعتين": 2}
# ما يجعل الرقم كمية: كلمة وحدة قبله أو بعده، أو كلمة «عدد».
_QTY_LEAD = {"عدد", "كمية", "الكمية"}
# عائلات الوحدة: ما يكتبه الشخص في الرسالة وما يسجّله كارت الصنف (عربي أو إنجليزي) عائلة واحدة.
# الشاشة تسأل بالعلبة، فما ليس علبة يُقسم على عدد الوحدات في العلبة (pack_size)، ولا كمية إن لم تخرج
# القسمة عددًا صحيحًا — «اموكسيسيلين ٣ شرايط» وعلبته ٣ شرايط = علبة واحدة، وعلبته ٢٠ قرصًا = لا كمية.
_UNIT_FAMILY = {
    "علبة": "box", "علب": "box", "علبه": "box", "علبتين": "box", "باكت": "box", "باكيت": "box",
    "باكيتين": "box", "بوكس": "box", "box": "box", "pack": "box",
    # الكرتونة والدستة أكبر من العلبة، وكارت الصنف مبيقولش كام علبة فيها: بلا كمية أحسن من كمية غلط
    # (٣ كراتين وعلبة الصنف ١٢ كيس = ٣٦ علبة، مش ٣).
    "كرتونة": "carton", "كرتونه": "carton", "كراتين": "carton", "كرتونتين": "carton", "carton": "carton",
    "دستة": "dozen", "دستتين": "dozen", "dozen": "dozen",
    "شريط": "strip", "شرايط": "strip", "شرائط": "strip", "شريطين": "strip", "strip": "strip",
    "كيس": "sachet", "اكياس": "sachet", "أكياس": "sachet", "كيسين": "sachet", "sachet": "sachet",
    "امبول": "ampoule", "أمبول": "ampoule", "امبولات": "ampoule", "امبولتين": "ampoule",
    "أمبولتين": "ampoule", "ampoule": "ampoule",
    "برطمان": "jar", "برطمانات": "jar", "برطمانين": "jar", "jar": "jar",
    "زجاجة": "bottle", "زجاجه": "bottle", "زجاجتين": "bottle", "bottle": "bottle",
    "فيال": "vial", "vial": "vial", "نقط": "drop", "drop": "drop",
    "لبوس": "suppository", "suppository": "suppository",
    "قرص": "tablet", "اقراص": "tablet", "أقراص": "tablet", "قرصين": "tablet",
    "حبة": "tablet", "حبات": "tablet", "حبتين": "tablet", "tablet": "tablet",
    "قطعة": "piece", "قطع": "piece", "قطعتين": "piece", "piece": "piece",
    "وحدة": "unit", "وحدات": "unit", "unit": "unit",
}

# فاصل بين صنفين داخل رسالة واحدة: سطر جديد، فاصلة، علامة جمع، شرطة، أو «و» بين كلمتين.
_SEP = re.compile(r"[\n\r،,;؛+&/|]|\s+and\s+", re.IGNORECASE)
MAX_SUGGESTIONS = 5      # سقف الاقتراحات المحفوظة للرسالة الواحدة (الخطة، البند ١٢)
MAX_CANDIDATES = 5       # سقف الأصناف المحفوظة مع كل اقتراح


def _has_fraction(text: str) -> bool:
    """هل في النص كسر — بفاصلة عشرية («1.5»، «١٫٥») أو بالكلام («ونص»، «وربع»، «إلا ربع»، «وثلاثة أرباع»)؟
    يُفحص على الرسالة كاملة قبل تقسيمها إلى أصناف، وإلا ضاع الكسر في جزء وبقي الرقم في جزء آخر."""
    if not isinstance(text, str):
        return False
    for raw in text.translate(DIGIT_TABLE).split():
        if _FRACTION.match(raw.strip(_TRIM)):
            return True
        word = re.sub(r"[^\w\u0621-\u064A]", "", raw)
        bare = word[1:] if word.startswith("و") and len(word) > 2 else word
        if bare in _FRACTION_WORDS:      # «ونص» و«وربع»: الكسر بعد واو العطف
            return True
    return False


def quantity(text: str, pack_size=None, base_unit=None) -> int | None:
    """الكمية المكتوبة في الرسالة **بالعلب**، أو لا شيء. الكارت يسأل بالعلبة، فما كُتب بغير العلبة يُحوَّل:
    «٣ شرايط» وعلبة الصنف ٣ شرايط = علبة واحدة. ولا كمية إن لم يكن التحويل عددًا صحيحًا، ولا إن كانت الوحدة
    المكتوبة ليست وحدة العلبة (لا نعرف كم شريطًا في العلبة). وبلا وحدة مكتوبة: «عدد ٣» ثلاث علب، ورقم وحده
    مثل «٥٠٠» في اسم الصنف ليس كمية أصلًا. وأي كسر — رقمًا أو كلامًا — يلغي الكمية."""
    if not isinstance(text, str):
        return None
    if _has_fraction(text):              # كسر في الرسالة: لا كمية أصلًا
        return None
    # الكلمة تحمل شكلها الخام (لقراءة الكسر) وشكلها بعد إزالة الترقيم (لقراءة الرقم الصحيح والكلمات)
    tokens = []
    for raw in text.translate(DIGIT_TABLE).split():
        clean = re.sub(r"[^\w\u0621-\u064A]", "", raw)
        if clean:
            tokens.append((raw.strip(_TRIM), clean))
    words = [clean for _raw, clean in tokens]
    box_family = _UNIT_FAMILY.get((base_unit or "").strip(), "")
    size = pack_size if isinstance(pack_size, int) and not isinstance(pack_size, bool) and pack_size > 0 else None
    for i, (raw, w) in enumerate(tokens):
        unit = ""
        if w in _NUMBER_WORDS:
            n = _NUMBER_WORDS[w]
        elif w in _DUAL:
            n, unit = _DUAL[w], w          # «علبتين» و«شريطين»: الكلمة نفسها وحدة وكمية
        elif _NUM.match(w) and not _FRACTION.match(raw):
            n = int(w)
        else:
            continue
        if not 1 <= n <= 100000:          # نفس حد الكمية في شاشة النواقص (suppliers.QTY_MAX)
            continue
        if not unit:
            prev = words[i - 1] if i else ""
            nxt = words[i + 1] if i + 1 < len(words) else ""
            unit = prev if prev in _UNIT_WORDS else (nxt if nxt in _UNIT_WORDS else "")
            if not unit:
                if prev in _QTY_LEAD:     # «عدد ٣»: بلا وحدة، والعلبة هي الوحدة
                    return n
                continue
        family = _UNIT_FAMILY.get(unit, "")
        if family == "box":               # مكتوبة بالعلبة: كما هي
            return n
        if family in ("carton", "dozen"):  # أكبر من العلبة، وعدد العلب فيها مش مسجّل في الكارت: لا كمية
            return None
        # وحدة غير العلبة: تُقسم على عدد الوحدات في العلبة، وبلا كمية إن لم تخرج صحيحة أو لم تكن وحدة العلبة
        if size and family and family == box_family and n % size == 0:
            return n // size
        return None
    return None


def query_text(text: str) -> str:
    """نص البحث: الرسالة بعد إزالة الأرقام وكلمات الوحدة وكلمات الحالة، فيبقى اسم الصنف وحده."""
    if not isinstance(text, str):
        return ""
    plain = text.translate(DIGIT_TABLE)
    words = []
    for raw in plain.split():
        word = re.sub(r"[^\w\u0621-\u064A%]", "", raw)
        if (not word or word.isdigit() or word in _UNIT_WORDS or word in _DUAL or word in _STOP_WORDS
                or word in _NUMBER_WORDS):
            continue
        words.append(word)
    return " ".join(words)[:100]


def _split_wa(chunk: str) -> list[str]:
    """«اموكسيسيلين وبنادول» جزءان: «و» الملتصقة بأول الكلمة تفصل صنفين، ولا تفصل «وصل» ولا «واحد» ولا
    «وحدة» عن كلامها، لأنها كلمات حالة أو وحدة أو عدد لا أسماء أصناف."""
    parts, cur = [], []
    for w in chunk.split():
        if w == "و":
            if cur:
                parts.append(" ".join(cur))
                cur = []
            continue
        bare = w[1:] if (w.startswith("و") and len(w) > 2) else ""
        if (bare and cur and bare not in _STOP_WORDS and bare not in _NUMBER_WORDS
                and bare not in _UNIT_WORDS and w not in _STOP_WORDS and w not in _NUMBER_WORDS
                and w not in _UNIT_WORDS):
            parts.append(" ".join(cur))
            cur = [bare]
        else:
            cur.append(w)
    if cur:
        parts.append(" ".join(cur))
    return parts


def segments(text: str) -> list[str]:
    """أجزاء الرسالة: كل جزء قد يكون صنفًا. رسالة بلا فاصل ترجع جزءًا واحدًا هو نصها كله."""
    if not isinstance(text, str):
        return []
    out: list[str] = []
    for chunk in _SEP.split(text):
        out.extend(_split_wa(chunk))
    parts = [p.strip() for p in out if p.strip()]
    return parts or ([text.strip()] if text.strip() else [])


def _score(item: dict, query: str, rank: int) -> int:
    """ثقة المطابقة من 0 إلى 1000: اسم مكتوب كما هو 1000، وبداية الاسم 850، وبعدها ترتيب البحث يتناقص."""
    want = normalize.normalize_text(query)
    if not want:
        return 0
    names = [normalize.normalize_text(item.get("name_ar")), normalize.normalize_text(item.get("name_en"))]
    if want in names:
        return 1000
    if any(n and (n.startswith(want) or want.startswith(n)) for n in names if n):
        return 850
    return max(300, 700 - rank * 60)


MIN_SCORE = 850        # أقل من ذلك لا كارت: المساعد لا يخمّن
CLEAR_LEAD = 120       # الفارق بين الأول والتاني: لو قريبين، لا كارت


def suggest_one(db: Database, ctx: Context, text: str, limit: int = 8, qty_allowed: bool = True) -> dict | None:
    """اقتراح واحد لجزء واحد من الرسالة، أو لا شيء. لا يكتب أي شيء: يُرجع ما يراه، وshortage_book هو من
    يحفظ السطر. `qty_allowed=False` عندما يحمل جزء آخر من الرسالة كسرًا: الكمية تُلغى للرسالة كلها."""
    if not isinstance(text, str) or not text.strip():
        return None
    if not ctx.can("items.read"):          # من لا يقرأ الأصناف لا يُقترح له صنف
        return None
    q = query_text(text)
    if not q:
        return None
    try:
        found = catalog_search.search(db, ctx, q, limit=limit).get("items") or []
    except Exception:                      # البحث لا يوقف رسالة أبدًا: أسوأ نتيجة ألا يقترح شيئًا
        return None
    scored = []
    for rank, item in enumerate(found):
        if item.get("is_service") or item.get("status") not in (None, "active"):
            continue                       # خدمة أو صنف موقوف لا يدخل قائمة النواقص أصلًا
        scored.append((_score(item, q, rank), item))
    if not scored:
        return None
    scored.sort(key=lambda pair: -pair[0])
    top_score, top = scored[0]
    if top_score < MIN_SCORE:
        return None
    if len(scored) > 1 and top_score - scored[1][0] < CLEAR_LEAD:
        return None                        # صنفان قريبان (تركيزان، شكلان): لا تخمين
    return {
        "item_id": top["id"],
        "name_ar": top.get("name_ar"),
        "name_en": top.get("name_en"),
        "pack_size": top.get("pack_size"),
        "base_unit_name": top.get("base_unit_name"),
        "qty": (quantity(text, top.get("pack_size"), top.get("base_unit_name"))
                if qty_allowed else None),
        "score": top_score,
        "reason": "exact" if top_score >= 1000 else ("prefix" if top_score >= 850 else "match"),
        "candidates": [{"item_id": i["id"], "name_ar": i.get("name_ar"), "name_en": i.get("name_en"),
                        "score": s} for s, i in scored[:MAX_CANDIDATES]],
    }


def suggest(db: Database, ctx: Context, text: str) -> list[dict]:
    """اقتراح لكل صنف في الرسالة، حتى MAX_SUGGESTIONS، بلا تكرار للصنف الواحد. رسالة بلا فاصل تُجرَّب
    كاملة مرة واحدة؛ رسالة بأجزاء يُجرَّب كل جزء وحده، فإن لم يعطِ جزءٌ شيئًا لا يُخترع له كارت."""
    out: list[dict] = []
    seen: set[str] = set()
    # الكسر يُقرأ على الرسالة كاملة قبل التقسيم: «بنادول ونص، اموكسيسيلين علبتين» كسر في أولها، فلا كمية
    # في أي جزء منها — لا ٢ في الجزء الثاني بعد أن ضاع الكسر في الجزء الأول
    qty_allowed = not _has_fraction(text)
    parts = segments(text)
    for part in parts:
        s = suggest_one(db, ctx, part, qty_allowed=qty_allowed)
        if s and s["item_id"] not in seen:
            seen.add(s["item_id"])
            out.append(s)
        if len(out) >= MAX_SUGGESTIONS:
            break
    if not out and len(parts) > 1:         # فاصل لم يكن بين صنفين (نص فيه «و» عادية): الرسالة كلها مرة واحدة
        s = suggest_one(db, ctx, text, qty_allowed=qty_allowed)
        if s:
            out.append(s)
    return out
