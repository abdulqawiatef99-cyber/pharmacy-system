"""Suggest a section for items that have none, from words in the name and the dosage form.

Only a suggestion: the owner sees every item under each suggested section, unticks what is
wrong and applies the rest himself (the program never files items by itself). Items that
match nothing stay without a section."""
from __future__ import annotations

import re

from ..core.permissions import Context
from ..db import Database
from . import card
from .normalize import normalize_form

OLD_NAMES = {"ثلاجة": "تلاجة"}
W = lambda *ws: re.compile(r"(?<![A-Z])(?:" + "|".join(ws) + r")(?![A-Z])")  # noqa: E731

# (default section name, English-name pattern, Arabic-name pattern, dosage forms) — first match wins
RULES = [
    ("ثلاجة", W("INSULIN", "LANTUS", "LEVEMIR", "TOUJEO", "MIXTARD", "INSULATARD", "ACTRAPID", "NOVORAPID", "NOVOMIX",
               "HUMALOG", "HUMULIN", "APIDRA", "TRESIBA", "RYZODEG", "OZEMPIC", "VICTOZA", "TRULICITY", "SAXENDA",
               "VACCINE", "VACC", "ERYTHROPOIETIN", "EPREX", "RECORMON", "NEUPOGEN", "CLEXANE", "INNOHEP"),
     re.compile(r"انسولين|أنسولين|فاكسين|مصل|طعم"), ()),
    ("حقن", W("AMP", "AMPS", "AMPOULE", "AMPOULES", "VIAL", "VIALS", "INJ", "INJECTION", "IV", "IM", "S\\.C", "I\\.V", "I\\.M",
             "PREFILLED", "PFS", "INFUSION"), re.compile(r"حقن|امبول|أمبول|فيال"), ("inj", "amp", "vial", "injection")),
    ("ألبان وأغذية أطفال", W("MILK", "FORMULA", "BEBELAC", "SIMILAC", "APTAMIL", "BIOMIL", "NOVALAC", "CERELAC", "NAN",
                             "PROSOBEE", "ISOMIL", "ENFAMIL", "HIPP", "GUIGOZ", "NUTRILON", "PEDIASURE", "NESTOGEN"),
     re.compile(r"لبن|ألبان|البان|حليب|سيريلاك"), ()),
    ("مستلزمات طبية", W("SYRINGE", "SYRINGES", "GAUZE", "BANDAGE", "PLASTER", "CANNULA", "CATHETER", "GLOVES", "GLOVE",
                         "MASK", "MASKS", "LANCET", "LANCETS", "THERMOMETER", "COTTON", "STRIPS", "TEST", "NEEDLE", "NEEDLES",
                         "URINE BAG", "ELASTIC", "CREPE", "SPLINT", "NEBULIZER", "GLUCOMETER"),
     re.compile(r"سرنجة|شاش|رباط|بلاستر|قسطرة|كانيولا|جوانتي|كمامة|ترمومتر|قطن|شرائط|جهاز"), ()),
    ("عناية واستعمال شخصي", W("SHAMPOO", "CONDITIONER", "SOAP", "WASH", "DEODORANT", "DEO", "TOOTHPASTE", "TOOTHBRUSH",
                               "MOUTHWASH", "DIAPER", "DIAPERS", "PADS", "WIPES", "RAZOR", "SANITARY", "FEMININE", "SPRAY DEO",
                               "BODY", "HAIR"),
     re.compile(r"شامبو|صابون|غسول|مزيل|معجون|فرشة|حفاض|بامبرز|فوط|مناديل"), ()),
    ("مستحضرات تجميل", W("SUNBLOCK", "SUNSCREEN", "SPF", "SERUM", "MAKEUP", "LIPSTICK", "MASCARA", "FOUNDATION",
                          "MOISTURIZER", "MOISTURISING", "WHITENING", "ANTI AGING", "ANTI-AGING", "NAIL"),
     re.compile(r"صن بلوك|واقي شمس|سيروم|ميكب|مكياج|روج|مرطب|تفتيح"), ()),
    ("أدوية", W("TAB", "TABS", "TABLET", "TABLETS", "CAP", "CAPS", "CAPSULE", "CAPSULES", "SYRUP", "SYR", "SUSP",
               "SUSPENSION", "DROPS", "DROP", "SUPP", "SUPPOSITORY", "SUPPOSITORIES", "SACHET", "SACHETS", "EFF",
               "EFFERVESCENT", "ORAL", "MG", "MCG", "GM", "ML"),
     re.compile(r"أقراص|اقراص|قرص|كبسول|شراب|نقط|لبوس|فوار|أكياس"), ("tab", "cap", "syrup", "susp", "drops", "supp")),
]

MEDICINES = "أدوية"
# The owner's notes 41 and 42: injections shelved with the tablets, eye drops with the oral drops, «عاوزين نعمل زي
# اقسام». A shelf section per dosage form, inside the medicines: (name, what stands on it). They are made only when he
# asks for them; until then the suggestions stay as they were.
FORM_SECTIONS = [
    ("أقراص وكبسولات", "الأقراص والكبسولات وأقراص المضغ والاستحلاب. الفوار له قسم لوحده."),
    ("شراب ومعلق", "كل زجاجات الشراب والمعلق."),
    ("قطرات عين وأذن وأنف", "القطرات والمراهم والبخاخات التي للعين أو الأذن أو الأنف. لا توضع مع النقط التي تؤخذ بالفم."),
    ("نقط بالفم", "النقط التي تؤخذ بالفم فقط."),
    ("كريمات ومراهم", "الكريم والمرهم والجل واللوشن للجلد. مرهم العين مكانه قسم العين."),
    ("لبوس", "اللبوس والأقماع."),
    ("فوار وأكياس", "الأقراص الفوارة والأكياس."),
    ("بخاخات واستنشاق", "بخاخات الصدر والفم والجلد. بخاخ الأنف مكانه قسم الأنف."),
]
ABOUT = {**dict(FORM_SECTIONS), "حقن": "الأمبولات والفيالات والحقن الجاهزة. ما يحتاج إلى تبريد مكانه الثلاجة.",
         "ثلاجة": "كل ما يُحفظ مبرّدًا، حتى لو كان حقنة أو قطرة."}
_BY_FORM = {"tab": 0, "cap": 0, "chew": 0, "lozenge": 0, "syrup": 1, "susp": 1, "eyedrops": 2, "cream": 4, "oint": 4,
            "gel": 4, "lotion": 4, "supp": 5, "eff": 6, "sachet": 6, "spray": 7, "inhaler": 7}
_LOCAL = {"drops", "eyedrops", "oint", "gel", "cream", "solution", "spray"}     # forms an eye, ear or nose item comes in
_EYE_EAR_NOSE = (W("EYE", "EYES", "OPHTHALMIC", "OPHTH", "OPH", "EAR", "OTIC", "NASAL", "NOSE", "E\\.D", "E/D"),
                 re.compile(r"(?<![ء-ي])(?:ال|لل)?(?:عين|عيون|أذن|اذن|أنف|انف)(?![ء-ي])"))
_ORAL = (W("ORAL", "BY MOUTH"), re.compile(r"بالفم|للفم"))


def _form_code(en: str, ar: str, form: str) -> str | None:
    return form if form in _BY_FORM or form in _LOCAL else normalize_form(form) or normalize_form(en) or normalize_form(ar)


def form_section(en: str, ar: str, form: str) -> str | None:
    """The shelf section of one medicine from its dosage form, or None when its name does not say. «DROPS» alone is
    never guessed: eye drops and oral drops are the very mix the owner complains of, so a person decides it."""
    code = _form_code(en, ar, form)
    if code in _LOCAL and (_EYE_EAR_NOSE[0].search(en) or _EYE_EAR_NOSE[1].search(ar)):
        return FORM_SECTIONS[2][0]
    if code == "drops":
        return FORM_SECTIONS[3][0] if _ORAL[0].search(en) or _ORAL[1].search(ar) else None
    return FORM_SECTIONS[_BY_FORM[code]][0] if code in _BY_FORM else None


def add_form_sections(db: Database, ctx: Context) -> list[str]:
    """Make the dosage-form sections that are not there yet; a name he has already (open or closed) is left as it is.
    They take the return rule of the medicines section, so filing an item in one never changes what can be returned."""
    ctx.require("items.write")
    rows = {r["name"]: r for r in db.all("SELECT name, no_return FROM categories WHERE org_id=?", (ctx.org_id,))}
    no_return = rows[MEDICINES]["no_return"] if MEDICINES in rows else 0
    made = [name for name, _ in FORM_SECTIONS if name not in rows]
    if made and no_return:
        ctx.require("items.no_return")           # said before the first one is made, never half way
    for name in made:
        card.save_category(db, ctx, {"name": name, "no_return": no_return})
    return made


def shelf_guide(db: Database, ctx: Context) -> dict:
    """What stands where, for the person who fills the shelves: each section with what belongs on it and the places its
    items are recorded on, then the places that hold more than one section, with the items that do not belong there
    (the smaller sections of that place). Reads only. An item with no place or no section is counted, never guessed."""
    ctx.require("items.read")
    cats = {r["id"]: r for r in db.all("SELECT id, name, mark FROM categories WHERE org_id=? AND is_active=1"
                                       " ORDER BY sort, name", (ctx.org_id,))}
    hide = "" if ctx.can("items.hidden") else " AND coalesce(hidden,0)=0"
    count = dict.fromkeys(cats, 0)
    by_place: dict[str, dict[str, list]] = {}
    no_place = no_section = 0
    for it in db.all("SELECT id, name_en, name_ar, category_id, trim(coalesce(location,'')) place FROM items"
                     f" WHERE org_id=? AND status='active' AND coalesce(is_service,0)=0{hide}"
                     " ORDER BY coalesce(name_en, name_ar)", (ctx.org_id,)):
        cid = it["category_id"] if it["category_id"] in cats else None
        no_section += cid is None
        no_place += not it["place"]
        if cid:
            count[cid] += 1
        if cid and it["place"]:
            by_place.setdefault(it["place"], {}).setdefault(cid, []).append(it)
    places: dict[str, list] = {c: [] for c in cats}
    mixed = []
    for place in sorted(by_place):
        here = by_place[place]
        for cid, its in here.items():
            places[cid].append({"place": place, "items": len(its)})
        if len(here) > 1:
            order = sorted(here, key=lambda c: (-len(here[c]), cats[c]["name"]))
            mixed.append({"place": place, "section": cats[order[0]]["name"], "items": len(here[order[0]]),
                          "odd": [{"section": cats[c]["name"], "items": len(here[c]),
                                   "names": [{"id": x["id"], "name_en": x["name_en"], "name_ar": x["name_ar"]}
                                             for x in here[c][:ODD_NAMES]]} for c in order[1:]]})
    return {"sections": [{"id": c, "name": r["name"], "mark": r["mark"], "about": ABOUT.get(r["name"], ""),
                          "items": count[c], "places": places[c]} for c, r in cats.items()],
            "mixed": mixed, "no_place": no_place, "no_section": no_section}


ODD_NAMES = 20         # names listed under one section of a mixed place; the count is always the whole of it


def suggest(db: Database, ctx: Context, show: int = 300) -> dict:
    ctx.require("items.write")
    cats = {r["name"]: dict(r) for r in db.all("SELECT id, name, no_return, mark FROM categories WHERE org_id=? AND is_active=1",
                                                (ctx.org_id,))}
    for new, old in OLD_NAMES.items():             # sections created before the wording change keep working
        if new not in cats and old in cats:
            cats[new] = cats[old]
    groups: dict[str, list] = {}
    left = unclear = 0
    # with the dosage-form sections in use, an item already filed in the one big medicines section is offered its own
    # shelf too; an item he filed anywhere else is never touched
    fine = {name for name, _ in FORM_SECTIONS if name in cats}
    big = cats[MEDICINES]["id"] if fine and MEDICINES in cats else None
    for it in db.all("SELECT id, name_en, name_ar, dosage_form, category_id FROM items WHERE org_id=? AND status='active'"
                     " AND (category_id IS NULL OR category_id=?)"
                     + ("" if ctx.can("items.hidden") else " AND coalesce(hidden,0)=0"), (ctx.org_id, big or "")):
        en, ar, form = (it["name_en"] or "").upper(), it["name_ar"] or "", (it["dosage_form"] or "").lower()
        hit = None
        for name, pe, pa, forms in RULES:
            if name not in cats:
                continue
            if pe.search(en) or (ar and pa.search(ar)) or (form and form in forms):
                hit = name
                break
        if fine and hit in (None, MEDICINES):
            own = form_section(en, ar, form)
            unclear += own is None and _form_code(en, ar, form) == "drops"
            hit = own if own in fine else hit
        if it["category_id"] and hit not in fine and hit not in ("حقن", "ثلاجة"):
            continue                   # filed in the medicines and nothing better to say: it stays, and is not «unmatched»
        if not hit:
            left += 1
            continue
        groups.setdefault(hit, []).append({"id": it["id"], "name_en": it["name_en"], "name_ar": it["name_ar"]})
    # every id (to apply), but only the first `show` names to review on screen (light on weak computers)
    out = [{"category_id": cats[n]["id"], "category": cats[n]["name"], "no_return": cats[n]["no_return"], "mark": cats[n]["mark"],
            "count": len(groups[n]), "ids": [x["id"] for x in groups[n]], "items": groups[n][:show]}
           for n in [r[0] for r in RULES[:-1]] + [f[0] for f in FORM_SECTIONS] + [MEDICINES] if n in groups]
    return {"groups": out, "unmatched": left, "unclear_drops": unclear, "by_form": bool(fine)}
