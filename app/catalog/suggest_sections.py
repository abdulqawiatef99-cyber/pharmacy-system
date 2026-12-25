"""A section for every item, in one sitting: what the program is sure of together, what it doubts one by one.

The program never files an item by itself. `suggest` reads each item with no section (and, once the pharmacy has a section
for each dosage form, the ones still in the one big medicines section): the words of its names (section_words.py), the
form and the unit on its card, its group in the old program, and what its neighbours are (the same brand, the same active
ingredient). Sure: the words name one shelf and nothing says another. All of those go together with one press (`apply_sure`),
after he saw how many go where and their names. The rest is a list, the most sold first, with the likely sections as
buttons. One press (`undo`) takes back everything of the sitting that nobody moved since."""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from contextlib import closing

from ..core.errors import Conflict, NotFound, ValidationFailed
from ..core.permissions import Context
from ..db import Database, new_id
from . import card
from .normalize import normalize_text, parse_name
from .section_words import Judged, group_kind, judge

OLD_NAMES = {"ثلاجة": "تلاجة"}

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
# the shelf a judged kind stands on. The kinds of a dosage form go to their own section when the pharmacy has made it
# (FORM_SECTIONS), and to the one medicines section otherwise.
KIND_SECTION = {"fridge": "ثلاجة", "inj": "حقن", "milk": "ألبان وأغذية أطفال", "supplies": "مستلزمات طبية", "care": "عناية واستعمال شخصي", "beauty": "مستحضرات تجميل"}
KIND_FORM = {k: FORM_SECTIONS[i][0] for i, k in enumerate(("solid", "liquid", "eye", "drops", "skin", "supp", "eff", "inhal"))}
ORDER = [*KIND_SECTION.values(), *KIND_FORM.values(), MEDICINES]


def form_section(en: str, ar: str, form: str) -> str | None:
    """The shelf section of one medicine from its dosage form, or None when its name does not say. «DROPS» alone is
    never guessed: eye drops and oral drops are the very mix the owner complains of, so a person decides it."""
    j = judge(en, ar, form)
    return KIND_FORM.get(j.kind) if j.sure else None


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


# ------------------------------------------------------------------ what the item's surroundings say
TRUST, TRUST_FROM = 0.95, 20         # a source is believed when this share of at least so many items agrees with their own names


def _old_groups(db: Database, ctx: Context) -> dict[str, str]:
    """{item: the name of its group in the old program}: {} when there is no archive or it keeps no groups."""
    from ..dataimport import estock_history as eh
    from ..dataimport.estock_units import ident
    if not eh.available(db):
        return {}
    try:
        con = eh._con(db, ctx)
    except NotFound:
        return {}                              # another pharmacy's archive
    with closing(con):
        a = eh._Arch(con)
        if not (a.has("Products") and a.has("Product_groups")):
            return {}
        c = lambda n: a.col("Product_groups", n)      # noqa: E731
        names = {ident(r["id"]): (r["ar"] or r["en"] or "").strip() for r in a.rows(
            f'SELECT {c("group_id")} id, {c("group_name_ar")} ar, {c("group_name_en")} en FROM "e_Product_groups"')}
        ours = a.map("items")
        return {ours[ident(r["pid"])]: names[ident(r["gid"])] for r in a.rows(
            f'SELECT {a.col("Products", "product_id")} pid, {a.col("Products", "group_id")} gid FROM "e_Products"')
            if ident(r["pid"]) in ours and names.get(ident(r["gid"]))}


def _brand(it) -> str | None:
    """The first word of the name, when it is long enough to be a brand."""
    word = next(iter(normalize_text(it["name_en"] or it["name_ar"]).split()), "")
    return word if len(word) >= 4 and not word.isdigit() else None


def _words(it) -> tuple[str, ...]:
    """The words of the name without its strength, its form and how many are in the box: the same medicine in another size."""
    return tuple(sorted(t for t in parse_name(it["name_en"] or it["name_ar"]).core_tokens if any(map(str.isalpha, t))))


def _with_neighbours(items: list, said: dict[str, Judged], groups: dict[str, str], filed: dict[str, str]) -> dict[str, Judged]:
    """The same answers after the old group and the neighbours were heard. A group whose name says a shelf settles a doubt
    when the pharmacy's own items prove it right (TRUST), and raises one when it says another kind of thing than the name
    does. A brand, an active ingredient or a nameless group only puts the likeliest section first: it settles nothing.
    An injection is asked for: no name says «not in the fridge», and a vaccine of an unknown name stood among the sure ones for
    «حقن», where anybody may take it back (24/12/2026). It is sure when he has already put the same medicine, in another size, among
    the injections (`filed`: {item: "inj" or "fridge"}). The same ingredient of another maker is asked for (one is kept cold and one is
    not), and the fridge comes first when something of its brand or ingredient is kept there. His answer is about the cold alone: an
    ampoule that is drunk, or a name that says no form, is still asked for."""
    by_group, by_brand, by_ingredient = defaultdict(Counter), defaultdict(Counter), defaultdict(Counter)
    warm, cold = set(), set()
    keys = {}
    agree = asked = 0
    for it in items:
        iid = it["id"]
        j, g = said[iid], groups.get(iid)
        named = group_kind(g) if g else None
        keys[iid] = (g, named, _brand(it), it["ingredient_key"])
        if j.sure:
            for counts, key in ((by_group, g), (by_brand, keys[iid][2]), (by_ingredient, it["ingredient_key"])):
                if key:
                    counts[key][j.kind] += 1
            if named:
                asked, agree = asked + 1, agree + (named == j.kind or named in j.others)
        if (filed.get(iid) or j.kind) == "fridge":
            cold.update({keys[iid][2], ("made of", it["ingredient_key"])})
        elif filed.get(iid) == "inj" and j.kind == "inj":
            warm.add(_words(it))              # this medicine in its other sizes; another maker's of the same ingredient may be a cold one
    warm, cold = warm - {()}, {k for k in cold if k and k != ("made of", None)}
    trusted = asked >= TRUST_FROM and agree >= TRUST * asked
    other_things = {"care", "beauty", "supplies", "milk"}

    def most(counts: Counter, least: int) -> str | None:
        if sum(counts.values()) < least:
            return None
        kind, n = counts.most_common(1)[0]
        return kind if kind and n >= 0.9 * sum(counts.values()) else None

    out = {}
    for it in items:
        j = said[it["id"]]
        g, named, brand, ingredient = keys[it["id"]]
        if named and j.sure and named != j.kind and trusted and (named in other_things) != (j.kind in other_things):
            j = Judged(named, False, (j.kind, *(o for o in j.others if o != named)), g)
        elif named and not j.sure and trusted and (j.kind in (None, named) or named in j.others):
            j = Judged(named, True, (), g)
        elif not j.sure:
            near = most(by_brand[brand], 2) if brand else None
            near = near or (most(by_ingredient[ingredient], 3) if ingredient else None) or named or (most(by_group[g], TRUST_FROM) if g else None)
            if near and near != j.kind:
                j = Judged(near, False, tuple(k for k in (j.kind, *j.others) if k and k != near), j.word)
        if j.kind == "inj" and cold & {brand, ("made of", ingredient)}:
            j = Judged("fridge", False, ("inj",), j.word)
        elif j.kind == "inj":
            j = Judged("inj", j.sure and _words(it) in warm, ("fridge", *j.others), j.word)
        out[it["id"]] = j
    return out


# ------------------------------------------------------------------ the sitting
SOLD_MONTHS = 6
DOUBTFUL_SHOWN = 300


def _sold(db: Database, ctx: Context) -> dict[str, int]:
    """{item: on how many invoices it was sold in the last six months}, the old program's and this one's."""
    if not ctx.can("purchases.read"):
        return {}
    from ..procurement import demand
    return {iid: sum(m["events"] for m in months.values())
            for iid, months in demand.monthly(db, ctx, months=SOLD_MONTHS)["items"].items()}


def suggest(db: Database, ctx: Context, show: int = 300) -> dict:
    """The sitting as it stands: "groups" (what is sure, by section: every id, the first `show` names, the most sold first),
    "doubtful" (the most sold first, each with its likely sections), "sold" (how far he is) and "last" (what can be taken back)."""
    ctx.require("items.write")
    cats = {r["name"]: dict(r) for r in db.all("SELECT id, name, no_return, mark FROM categories WHERE org_id=? AND is_active=1",
                                                (ctx.org_id,))}
    for new, old in OLD_NAMES.items():             # sections created before the wording change keep working
        if new not in cats and old in cats:
            cats[new] = cats[old]
    fine = {name for name in KIND_FORM.values() if name in cats}

    def section(kind: str | None) -> str | None:
        name = KIND_SECTION.get(kind) or (KIND_FORM.get(kind) if KIND_FORM.get(kind) in fine else MEDICINES if kind else None)
        return name if name in cats else None

    # with the dosage-form sections in use, an item already filed in the one big medicines section is offered its own
    # shelf too; an item he filed anywhere else is never touched
    big = cats[MEDICINES]["id"] if fine and MEDICINES in cats else None
    seen = "" if ctx.can("items.hidden") else " AND coalesce(hidden,0)=0"
    items = db.all("SELECT id, name_en, name_ar, dosage_form, base_unit_name, category_id, ingredient_key FROM items WHERE org_id=? AND status='active'"
                   f" AND coalesce(is_service,0)=0{seen}", (ctx.org_id,))
    sold = _sold(db, ctx)
    shelf = {cats[KIND_SECTION[k]]["id"]: k for k in ("inj", "fridge") if KIND_SECTION[k] in cats}
    said = _with_neighbours(items, {it["id"]: judge(it["name_en"], it["name_ar"], (it["dosage_form"] or "").lower(), it["base_unit_name"], it["ingredient_key"])
                                    for it in items}, _old_groups(db, ctx), {it["id"]: shelf[it["category_id"]] for it in items if it["category_id"] in shelf})
    open_ids = {c["id"] for c in cats.values()}
    groups: dict[str, list] = {}
    doubtful, left, unclear, filed, sure_sold = [], 0, 0, 0, 0
    row = lambda it: {"id": it["id"], "name_en": it["name_en"], "name_ar": it["name_ar"]}      # noqa: E731
    for it in sorted(items, key=lambda i: -sold.get(i["id"], 0)):
        has = it["category_id"] in open_ids
        filed += bool(has and sold.get(it["id"]))
        if has and it["category_id"] != big:
            continue
        j = said[it["id"]]
        to = section(j.kind)
        # «500 مجم» with no form is a medicine: enough for the one big section, not for a section of a form
        if j.sure and to and not (fine and j.kind == "medicine"):
            if has and to == MEDICINES:
                continue               # its form's section is closed: it is where it belongs already
            groups.setdefault(to, []).append(row(it))
            sure_sold += bool(not has and sold.get(it["id"]))
            continue
        drops = j.kind in ("drops", "eye") and "drops" in (j.kind, *j.others)
        unclear += bool(fine and drops)
        if has and not drops and j.kind not in ("inj", "fridge"):
            continue                   # filed in the medicines and nothing better to say: it stays, and is not «unmatched»
        left += not has
        options = dict.fromkeys(section(k) for k in (j.kind, *j.others, *(("solid",) if j.kind == "medicine" else ())))
        doubtful.append({**row(it), "sold": sold.get(it["id"], 0), "why": j.word, "was": it["category_id"] if has else None,
                         "options": [{"id": cats[n]["id"], "name": n} for n in options if n][:3]})
    # every id (to apply), but only the first `show` names to review on screen (light on weak computers)
    out = [{"category_id": cats[n]["id"], "category": cats[n]["name"], "no_return": cats[n]["no_return"], "mark": cats[n]["mark"],
            "count": len(groups[n]), "ids": [x["id"] for x in groups[n]], "items": groups[n][:show]} for n in ORDER if n in groups]
    return {"groups": out, "unmatched": left, "unclear_drops": unclear, "by_form": bool(fine), "last": _last_run(db, ctx),
            "doubtful": {"count": len(doubtful), "rows": doubtful[:DOUBTFUL_SHOWN]},
            "sold": {"items": sum(1 for it in items if sold.get(it["id"])), "filed": filed, "sure": sure_sold, "months": SOLD_MONTHS}}


def apply_sure(db: Database, ctx: Context, shown, off=()) -> dict:
    """Files everything the program is sure of, together: what he saw and nothing else. `shown`: {section id: how many the screen
    said}; when the shelves changed since, nothing is moved and he looks again. `off`: the items he unticked."""
    ctx.require("items.write")
    if not isinstance(shown, dict) or not shown or not isinstance(off, (list, tuple)) or not all(isinstance(i, str) for i in off):
        raise ValidationFailed("اعرض الاقتراح الأول، وبعده طبّقه")
    groups = suggest(db, ctx, show=0)["groups"]
    if {g["category_id"]: g["count"] for g in groups} != shown:
        raise Conflict("الاقتراح اتغيّر من ساعة ما ظهر. اضغط «اقتراح» وبص عليه تاني", code="suggestion_changed")
    run, off, moved = new_id(), set(off), 0
    with db.transaction():
        for g in groups:
            ids = [i for i in g["ids"] if i not in off]
            for i in range(0, len(ids), card.MOVE_MAX):
                moved += card.set_category(db, ctx, ids[i:i + card.MOVE_MAX], g["category_id"], run=run)
    return {"run": run, "moved": moved, "sections": len(groups)}


def _runs(db: Database, ctx: Context) -> list[dict]:
    """The moves of the sittings, oldest first: [{run, at, user, to, moves: [[item, the section it was in]], undo}]."""
    out = []
    for r in db.all("SELECT entity_id, user_id, at, after_json FROM audit_log WHERE org_id=? AND action='item.category'"
                    " AND json_extract(after_json,'$.run') IS NOT NULL ORDER BY seq", (ctx.org_id,)):
        a = json.loads(r["after_json"])
        out.append({"run": a["run"], "at": r["at"], "user": r["user_id"], "to": r["entity_id"], "moves": a["moves"], "undo": bool(a.get("undo")), "hand": bool(a.get("hand"))})
    return out


def _last_run(db: Database, ctx: Context) -> dict | None:
    """The last sitting that can still be taken back: how many items it moved, and when it began."""
    runs = _runs(db, ctx)
    undone = {r["run"] for r in runs if r["undo"]}
    live = [r for r in runs if r["run"] not in undone]
    if not live:
        return None
    mine = [r for r in live if r["run"] == live[-1]["run"]]
    return {"run": mine[0]["run"], "at": mine[0]["at"], "items": len({m[0] for r in mine for m in r["moves"]})}


def undo(db: Database, ctx: Context, run) -> dict:
    """Takes back a whole sitting: every item goes to the section it was in before it, unless somebody moved it since. What a person
    chose by hand in the doubtful list stays, and is said: forty answers of his went back with the 3,600 of the program (24/12/2026)."""
    ctx.require("items.write")
    mine = [r for r in _runs(db, ctx) if r["run"] == run]
    if not mine:
        raise NotFound("مفيش توزيع بالرقم ده")
    if any(r["undo"] for r in mine):
        raise Conflict("التوزيع ده اترجع قبل كده", code="already_undone")
    before, after, hand = {}, {}, {}
    for r in mine:
        for item, was in r["moves"]:
            before.setdefault(item, was)               # what it was before the first press of the sitting
            after[item], hand[item] = r["to"], r["hand"]
    seen = "" if ctx.can("items.hidden") else " AND coalesce(hidden,0)=0"          # an item he may not see is neither moved nor counted
    now = {r["id"]: r["category_id"] for r in db.all(f"SELECT id, category_id FROM items WHERE org_id=? AND id IN (SELECT value FROM json_each(?)){seen}",
                                                     (ctx.org_id, json.dumps(list(before))))}
    back: dict = defaultdict(list)
    his = 0
    for item, was in before.items():
        if item in now and now[item] == after[item] and was != after[item]:
            if hand[item]:
                his += 1
            else:
                back[was].append(item)
    with db.transaction():
        for was, ids in back.items():
            for i in range(0, len(ids), card.MOVE_MAX):
                card.set_category(db, ctx, ids[i:i + card.MOVE_MAX], was, run=run, undo=True)
        if not back:
            card.audit.record(db, ctx, "item.category", "category", None, after={"items": 0, "run": run, "moves": [], "undo": True})
    n = sum(map(len, back.values()))
    return {"back": n, "kept": sum(1 for i in now if before[i] != after[i]) - n - his, "his": his}


def file_one(db: Database, ctx: Context, item_ids: list, cat_id: str | None, hand: bool = False) -> int:
    """A press in the sitting: a section's own button (what the program chose, so «رجّع» takes it back with the rest), or one row of the
    doubtful list (`hand`: his choice, which stays). A new sitting begins when the last one was taken back, was somebody else's, or is of another day."""
    from ..core.accounts import iso, utcnow
    runs = _runs(db, ctx)
    undone = {r["run"] for r in runs if r["undo"]}
    last = next((r for r in reversed(runs) if r["run"] not in undone), None)
    run = last["run"] if last and last["user"] == ctx.user_id and last["at"][:10] == iso(utcnow())[:10] else new_id()
    return card.set_category(db, ctx, item_ids, cat_id, run=run, hand=hand)
