"""«فحص بيانات الأصناف»: the ready corrections, each taken with one press and taken back with another.

The check (app/reports/item_health.py) only says what is wrong. Here is what the right value would be, when the program's own
records can say it: the price of the last invoice, the unit of the form, a name without the slip of a hand, a number that one of
the two names has wrong. Nothing changes until a person presses, and the answer is worked out again at the press: what he saw is
what is saved, or he is told to look again. A correction goes through the item's own door (service.update_item: its rights, its
price history, its audit row); that audit row carries the check's name, and taking it back reads the old values from it.
The spaces of the names («30قرص») and the spelling of their units («10 مج») say the same thing before and after, so they are put
right all together."""
from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter
from functools import lru_cache

from ..core import audit
from ..core.errors import Conflict, NotFound, ValidationFailed
from ..core.permissions import Context
from ..db import Database, new_id
from . import card, matching, service
from .normalize import FORM_GROUP, normalize_text, parse_name
from .tidy_names import tidy

FIELDS = ("name_ar", "name_en", "strength", "public_price", "base_unit_name", "barcode")      # what a correction may change
KEPT = (*FIELDS, "no_price")                                                                   # what taking it back restores
DOSE_OF = {"tab": "قرص", "cap": "كبسولة", "chew": "قرص", "lozenge": "قرص", "eff": "قرص", "supp": "لبوسة", "amp": "امبول", "vial": "فيال", "sachet": "كيس"}
IN_STRIPS = {"tab", "cap", "chew", "lozenge", "supp"}
_COUNTED = re.compile(r"(?<![\d.])(\d{1,4})(\s*/?\s*)(?=((?:قرص|اقراص|أقراص|قراص|قراس|كبسول|امبول|أمبول|فيال|لبوس|كيس|اكياس|أكياس|فيلم|tab|cap|amp|vial|supp|sach|film)[a-z\u0621-\u064a]*))", re.I)
_MEASURED = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)(\s*)(مجم|ملجم|مج|جم|جرام|mg|gm|g)(?![a-z\u0621-\u064a])", re.I)
_GRAMS = {"جم", "جرام", "gm", "g"}
_AMOUNTS = re.compile(r"^((?:\d+(?:\.\d+)?/)*\d+(?:\.\d+)?)mg$")


@lru_cache(maxsize=1 << 16)
def _parsed(name: str):
    return parse_name(name)


@lru_cache(maxsize=1 << 16)
def one_name(name: str) -> str:
    """The name the doubles are looked for under: two spellings of one name («5 ملل» and «5 مل») are one name."""
    t = tidy(name)
    return normalize_text(t.text if t else name)


def _amounts(strength: str | None) -> tuple[float, ...] | None:
    """The milligrams a strength names («500mg» or «50/1000mg»), None for anything else (a syrup's, a percent, two of them)."""
    m = _AMOUNTS.match(strength or "")
    return tuple(sorted(float(x) for x in m.group(1).split("/"))) if m else None


def _count(name: str) -> int | None:
    """How many the name says are in the box: the one number that stands before its form («48 قرص #4شرايط» is 48)."""
    found = {int(m.group(1)) for m in _COUNTED.finditer(name)}
    return found.pop() if len(found) == 1 else None


def _small_unit(it) -> str | None:
    """What one of the units the box is counted in is, when its name settles it: as many as the doses it names is the dose itself, and
    whole groups of them are strips («30 tab» in 3 is a strip, and in 30 a tablet). None when the name does not say, or says two things."""
    pack = it["pack_size"] or 1
    if pack == 1:
        return "علبة"
    form, said = _parsed(it["name_en"] or it["name_ar"] or "").form, {n for n in (_count(it["name_ar"] or ""), _count(it["name_en"] or "")) if n}
    if len(said) > 1:
        return None
    n = next(iter(said), None)
    if n == pack:
        # the word the number stands before says what is counted: «12 كيس فوار» are sachets, whatever fizzes in them
        doses = {DOSE_OF.get(_parsed(m.group(3)).form) for name in (it["name_ar"], it["name_en"]) for m in _COUNTED.finditer(name or "")} - {None}
        return None if len(doses) > 1 else doses.pop() if doses else DOSE_OF.get(form)
    if form in IN_STRIPS:
        return "شريط" if n and n > pack and n % pack == 0 else None
    return DOSE_OF.get(form) if n is None and form != "eff" else None


def _num(v: float) -> str:
    return str(int(v)) if v == int(v) else str(v)


def _with_amount(name: str, old: float, new: float) -> str | None:
    """`name` with one strength put right, in its own way of writing: «1 جم» and «1000 مجم» are the same amount."""
    for m in _MEASURED.finditer(name):
        grams = m.group(3).lower() in _GRAMS
        if float(m.group(1)) * (1000 if grams else 1) == old:
            unit = m.group(3)
            if grams and new % 100:
                unit = "مجم" if re.search(r"[\u0621-\u064a]", unit) else "mg"
                grams = False
            return f"{name[:m.start()]}{_num(new / 1000 if grams else new)}{m.group(2)}{unit}{name[m.end():]}"
    return None


def _with_count(name: str, old: int, new: int) -> str | None:
    m = next((m for m in _COUNTED.finditer(name) if int(m.group(1)) == old), None)
    return f"{name[:m.start(1)]}{new}{name[m.end(1):]}" if m else None


def _facts(db: Database, ctx: Context, item_id: str | None = None) -> dict:
    """What the records say of each item (or of one): the last approved invoice's price and when, and the last change of the card's
    price; and `written`, which reads how the suppliers wrote an item on its last five lines, asked only where two names disagree."""
    one, args = (" AND l.item_id=?", (item_id,)) if item_id else ("", ())
    invoices = {r["item_id"]: r for r in db.all(
        "SELECT item_id, public_price, at, invoice_no FROM (SELECT l.item_id, l.public_price, p.approved_at at, p.invoice_no, row_number() OVER"
        " (PARTITION BY l.item_id ORDER BY p.approved_at DESC, l.line_no DESC) rn"
        " FROM purchase_invoice_lines l JOIN purchase_invoices p ON p.id=l.invoice_id AND p.org_id=l.org_id"
        f" WHERE l.org_id=? AND p.status='approved' AND l.item_id IS NOT NULL AND l.public_price>0{one}) WHERE rn=1", (ctx.org_id, *args))}
    changed = {r["item_id"]: r["at"] for r in db.all(
        "SELECT item_id, max(observed_at) at FROM item_price_history WHERE org_id=?" + (" AND item_id=?" if item_id else "") + " GROUP BY item_id", (ctx.org_id, *args))}
    written = lambda i: [r["raw_name"] or "" for r in db.all(      # noqa: E731
        "SELECT l.raw_name FROM purchase_invoice_lines l JOIN purchase_invoices p ON p.id=l.invoice_id AND p.org_id=l.org_id"
        " WHERE l.org_id=? AND l.item_id=? AND p.status='approved' AND l.match_status='confirmed' ORDER BY p.approved_at DESC LIMIT 5", (ctx.org_id, i))]
    return {"invoices": invoices, "changed": changed, "written": written}


def _newer_invoice(it, facts: dict):
    """The last invoice's line, when it came after the card's price was last set: a price changed since is somebody's decision."""
    inv = facts["invoices"].get(it["id"])
    return inv if inv and (facts["changed"].get(it["id"]) or "") < (inv["at"] or "") else None


def _row(it, key: str, status: str, text: str, *fixes: dict) -> dict:
    return {"item_id": it["id"], "name": it["name_en"] or it["name_ar"] or "", "code": it["code"], "key": key, "status": status, "text": text,
            "fixes": [{"choice": str(n), "changes": c} for n, c in enumerate(fixes) if c]}


def _two_names(it, facts: dict) -> list[dict]:
    """The Arabic and the English name that say two different boxes. The number that the card, its pack or the suppliers' invoices
    agree with comes first; the person has the box."""
    ar, en = it["name_ar"], it["name_en"]
    if not ar or not en:
        return []
    pa, pe, out = _parsed(ar), _parsed(en), []
    a, e = _amounts(pa.strength), _amounts(pe.strength)
    if a and e and len(a) == len(e) and a != e and sum(x != y for x, y in zip(a, e)) == 1:
        x, y = next((x, y) for x, y in zip(a, e) if x != y)
        votes = Counter(_amounts(_parsed(n).strength) for n in facts["written"](it["id"])) + Counter([_amounts(it["strength_norm"])] if it["strength"] else [])      # typed on the card, not read from a name
        fixes = [{"name_ar": _with_amount(ar, x, y)}, {"name_en": _with_amount(en, y, x)}]
        out.append(("التركيز", f"{_num(x)} مجم", f"{_num(y)} مجم", fixes, votes[a] > votes[e]))
    ca, ce = _count(ar), _count(en)
    if ca and ce and ca != ce:
        fits = lambda n: (it["pack_size"] or 1) > 1 and n % it["pack_size"] == 0      # noqa: E731
        votes = Counter(_count(n) for n in facts["written"](it["id"]))
        fixes = [{"name_ar": _with_count(ar, ca, ce)}, {"name_en": _with_count(en, ce, ca)}]
        out.append(("العدد", str(ca), str(ce), fixes, (votes[ca], fits(ca)) > (votes[ce], fits(ce))))
    rows = [_row(it, "names_differ", "bad", f"{what} في الاسم العربي {arabic} وفي الإنجليزي {english}: بص على العلبة",
                 *(c if all(c.values()) else {} for c in (fixes[::-1] if arabic_right else fixes))) for what, arabic, english, fixes, arabic_right in out]
    if not rows and pa.form and pe.form and FORM_GROUP.get(pa.form, pa.form) != FORM_GROUP.get(pe.form, pe.form):
        rows.append(_row(it, "names_differ", "bad", f"الاسمين لشكلين مختلفين: «{ar}» و«{en}»"))
    return rows


def of_item(it, facts: dict) -> list[dict]:
    """The problems this module finds in one item, each with its ready corrections (the likeliest first)."""
    out = _two_names(it, facts)
    slips = {f: t.text for f in ("name_ar", "name_en") if (t := tidy(it[f])) and not t.harmless}
    if slips:
        out.append(_row(it, "name_slip", "warn", "الاسم فيه حرف أو كلمة مكررة، أو وحدة مكتوبة بطريقة تانية", slips))
    named = _parsed(it["name_en"] or it["name_ar"] or "")
    mine, said = _amounts(it["strength_norm"]), _amounts(named.strength)
    if mine and said and it["strength"] and len(mine) == len(said) == 1 and mine != said:
        out.append(_row(it, "strength_field", "bad", f"خانة التركيز {it['strength']}، والاسم مكتوب فيه {_num(said[0])} مجم", {"strength": f"{_num(said[0])}mg"}))
    inv = _newer_invoice(it, facts)
    if inv and it["public_price"] and not it["is_service"] and inv["public_price"] != it["public_price"]:
        out.append(_row(it, "price_not_last", "bad", f"سعر الكارت {_egp(it['public_price'])}، وآخر فاتورة شراء بعده بسعر {_egp(inv['public_price'])}"
                        + (f" (فاتورة {inv['invoice_no']})" if inv["invoice_no"] else ""), {"public_price": inv["public_price"]}))
    return out


def _egp(p: int) -> str:
    return f"{p // 100:,}.{p % 100:02d}"


def ready(it, key: str, facts: dict, barcode: str | None = None) -> list[dict]:
    """The ready corrections of the problems the check itself finds (item_health.py)."""
    change: dict = {}
    if key == "no_public_price" and it["id"] in facts["invoices"]:
        change = {"public_price": facts["invoices"][it["id"]]["public_price"]}
    elif key == "no_unit":
        change = {"base_unit_name": _small_unit(it)}
    elif key == "barcode_is_other_code" and barcode:
        change = {"barcode": barcode}
    return [{"choice": "0", "changes": change}] if change and all(change.values()) else []


_LEFT = "item.check_left"


def _left(db: Database, ctx: Context) -> dict[tuple, str]:
    """{(item, check, what it said): when} of the rows a person looked at and left as they are. The words hold the values, so a new
    price or a new name is a new row and is asked again."""
    out = {}
    for r in db.all("SELECT entity_id, after_json, at FROM audit_log WHERE org_id=? AND action=? ORDER BY seq", (ctx.org_id, _LEFT)):
        a = json.loads(r["after_json"])
        if a["left"]:
            out[r["entity_id"], a["key"], a["text"]] = r["at"]
        else:
            out.pop((r["entity_id"], a["key"], a["text"]), None)
    return out


def leave(db: Database, ctx: Context, item_id: str, key, text, left) -> dict:
    """«سيبه كده»: the row goes out of the list (or comes back to it). Nothing of the item changes."""
    ctx.require("items.price")
    ctx.require("items.write")
    if not isinstance(key, str) or not isinstance(text, str) or not isinstance(left, bool) or not 0 < len(key) <= 40 or not 0 < len(text) <= 1000:
        raise ValidationFailed("اختر السطر من الشاشة", code="fix_invalid")
    if not db.one("SELECT 1 FROM items WHERE id=? AND org_id=?" + ("" if ctx.can("items.hidden") else " AND coalesce(hidden,0)=0"), (item_id, ctx.org_id)):
        raise NotFound("الصنف غير موجود")
    with db.transaction():
        audit.record(db, ctx, _LEFT, "item", item_id, after={"key": key, "text": text, "left": left})
    return {"left": left}


def whole(db: Database, ctx: Context, found: list[dict], by_id: dict) -> tuple[list[dict], dict, list[dict]]:
    """The check's rows with these ones added, each with its corrections, the most sold item first; the names that want their
    spaces; and the rows he left as they are. An item that sells every day with a wrong price comes before a hundred that sit still."""
    from ..procurement import demand
    facts = _facts(db, ctx)
    hide = "" if ctx.can("items.hidden") else " AND coalesce(hidden,0)=0"
    items = db.all("SELECT id, code, name_en, name_ar, strength, strength_norm, pack_size, base_unit_name, public_price, is_service FROM items"
                   f" WHERE org_id=? AND status='active'{hide}", (ctx.org_id,))
    more = [r for it in items for r in of_item(it, facts)]
    newer = {r["item_id"] for r in more if r["key"] == "price_not_last"}
    for r in found:
        r["fixes"] = ready(by_id[r["item_id"]], r["key"], facts, r.pop("barcode", None))
    rows = [r for r in found if not (r["key"] == "price_vs_purchase" and r["item_id"] in newer)] + more      # one row for one fault
    sold = demand.sold_on(db, ctx)
    for r in rows:
        r["sold"] = sold.get(r["item_id"], 0)
    rows.sort(key=lambda r: (r["status"] != "bad" and not r["fixes"], -r["sold"], r["status"] != "bad"))
    gone = _left(db, ctx)
    left = [r for r in rows if (r["item_id"], r["key"], r["text"]) in gone]
    rows = [r for r in rows if (r["item_id"], r["key"], r["text"]) not in gone]
    spaced = spaces(items)
    spaced.sort(key=lambda r: -sold.get(r[0]["id"], 0))
    return rows, {"count": len(spaced), "last": last_spaces(db, ctx),
                  "sample": [[old, new] for it, ar, en in spaced[:3] for old, new in ((it["name_ar"], ar), (it["name_en"], en)) if old != new][:3]}, left


# ------------------------------------------------------------------ one press, and back
_ITEM = ("SELECT id, code, name_en, name_ar, strength, strength_norm, pack_size, base_unit_name, public_price, is_service, coalesce(hidden,0) hidden"
         " FROM items WHERE id=? AND org_id=? AND status='active'")


def accept(db: Database, ctx: Context, item_id: str, key, changes, stock_price=None) -> dict:
    """Saves one ready correction, when it is still the program's answer for this item as it stands now. `stock_price`: what a new
    price does to the boxes on the shelf, as the item's card asks it (service._reprice_stock)."""
    ctx.require("items.price")                 # the check is the owner's and the manager's
    ctx.require("items.write")
    if not isinstance(key, str) or not isinstance(changes, dict) or not changes or not set(changes) <= set(FIELDS):
        raise ValidationFailed("اختر التصحيح من الشاشة", code="fix_invalid")
    it = db.one(_ITEM, (item_id, ctx.org_id))
    if not it or (it["hidden"] and not ctx.can("items.hidden")):
        raise NotFound("الصنف غير موجود")
    facts = _facts(db, ctx, item_id)
    offers = [f["changes"] for r in of_item(it, facts) if r["key"] == key for f in r["fixes"]]
    if "barcode" in changes:
        taken = db.one("SELECT 1 FROM item_barcodes b JOIN items o ON o.org_id=b.org_id AND o.code=b.barcode AND o.id<>b.item_id"
                       " WHERE b.org_id=? AND b.item_id=? AND b.barcode=?", (ctx.org_id, item_id, str(changes["barcode"])))
        offers += [f["changes"] for f in ready(it, key, facts, str(changes["barcode"]))] if taken else []
    else:
        still = {"no_public_price": not it["public_price"], "no_unit": str(it["base_unit_name"] or "unit").strip() in ("unit", "", "وحدة")}
        offers += [f["changes"] for f in ready(it, key, facts)] if still.get(key) else []
    if changes not in offers:
        raise Conflict("بيانات الصنف اتغيرت من ساعة ما ظهرت. اضغط «افحص تاني»", code="fix_changed")
    if "barcode" in changes:
        card.remove_barcode(db, ctx, item_id, changes["barcode"], note={"fix": key})
        return {"fixed": _last(db, ctx, item_id)}
    saved = service.update_item(db, ctx, item_id, changes, stock_price, require_answer=True, note={"fix": key})
    return {"fixed": _last(db, ctx, item_id), **({"warning": saved["warning"]} if saved.get("warning") else {})}


def _fix_rows(db: Database, ctx: Context, item_id: str | None = None, limit: int = 60) -> list[dict]:
    """The corrections taken from here that still stand, the newest first."""
    rows = db.all("SELECT a.id, a.action, a.entity_id, a.at, a.before_json, a.after_json, i.name_en, i.name_ar, coalesce(i.hidden,0) hidden FROM audit_log a"
                  " JOIN items i ON i.id=a.entity_id AND i.org_id=a.org_id WHERE a.org_id=? AND a.action IN ('item.update','item.barcode_remove')"
                  " AND json_extract(a.after_json,'$.fix') IS NOT NULL" + (" AND a.entity_id=?" if item_id else "") +
                  " AND NOT EXISTS (SELECT 1 FROM audit_log u WHERE u.org_id=a.org_id AND u.entity_type='item' AND u.entity_id=a.entity_id"
                  "  AND json_extract(u.after_json,'$.fix_undo')=a.id) ORDER BY a.seq DESC LIMIT ?",
                  (ctx.org_id, *((item_id,) if item_id else ()), limit))
    out = []
    for r in rows:
        if r["hidden"] and not ctx.can("items.hidden"):
            continue
        was, now = json.loads(r["before_json"] or "{}"), json.loads(r["after_json"])
        out.append({"id": r["id"], "item_id": r["entity_id"], "name": r["name_en"] or r["name_ar"], "at": r["at"], "key": now["fix"],
                    "was": {k: was.get(k) for k in KEPT if k in was}, "now": {k: now.get(k) for k in KEPT if k in was and k != "barcode"},
                    "reprice_id": now.get("reprice_id")})
    return out


def _last(db: Database, ctx: Context, item_id: str) -> str | None:
    rows = _fix_rows(db, ctx, item_id, 1)
    return rows[0]["id"] if rows else None


def undo(db: Database, ctx: Context, fix_id: str) -> dict:
    """Puts the old values back, unless somebody changed them again since: the item's own, and the price of the boxes on the shelf
    that this very correction moved (`kept`: those whose price was changed after it)."""
    ctx.require("items.price")
    ctx.require("items.write")
    r = db.one("SELECT entity_id FROM audit_log WHERE id=? AND org_id=? AND entity_type='item' AND json_extract(after_json,'$.fix') IS NOT NULL", (fix_id, ctx.org_id))
    fix = next((f for f in _fix_rows(db, ctx, r["entity_id"], 1000) if f["id"] == fix_id), None) if r else None
    if not fix:
        raise NotFound("التصحيح ده مش موجود أو اترجع قبل كده", code="fix_gone")
    if "barcode" in fix["was"]:
        service.add_barcode(db, ctx, fix["item_id"], fix["was"]["barcode"], note={"fix_undo": fix_id})
        return {"back": fix["was"]}
    it = service.get_item(db, ctx, fix["item_id"])
    if any(it.get(k) != v for k, v in fix["now"].items()):
        raise Conflict("الصنف اتعدّل تاني بعد التصحيح ده، فمارجعش. افتح بطاقته وعدّله", code="fix_overtaken")
    kept = 0
    with db.transaction():
        if fix["reprice_id"]:
            kept = len(service.revert_stock_reprice(db, ctx, fix["item_id"], fix["reprice_id"])["skipped"])
            it = service.get_item(db, ctx, fix["item_id"])
        rest = {k: v for k, v in fix["was"].items() if it.get(k) != v}
        if rest:
            service.update_item(db, ctx, fix["item_id"], rest, note={"fix_undo": fix_id})      # the card alone, as the correction moved it alone
        else:
            audit.record(db, ctx, "item.update", "item", fix["item_id"], after={"fix_undo": fix_id})
    return {"back": fix["was"], **({"kept": kept} if kept else {})}


# ------------------------------------------------------------------ the spaces and the units of the names, all together
_SPACES = "item.names_spaced"
_NAMES = "id, name_ar, name_en, strength, dosage_form, pack_size, manufacturer, dedupe_key"


def spaces(items) -> list[tuple]:
    """[(item, Arabic as it should stand, English as it should stand)] of the names that say the same thing before and after."""
    out = []
    for it in items:
        new = {f: t.text for f in ("name_ar", "name_en") if (t := tidy(it[f])) and t.harmless}
        if new:
            out.append((it, new.get("name_ar", it["name_ar"]), new.get("name_en", it["name_en"])))
    return out


def _write_names(db: Database, ctx: Context, rows: list[tuple], extra: dict) -> int:
    """Writes the names and what is read from them. An item whose name would then be another item's very name is left: the two are
    a double, and the check says so."""
    done, now = [], service._now()
    for it, ar, en in rows:
        item = {**dict(it), "name_ar": ar, "name_en": en}
        cols = {"name_ar": ar, "name_en": en, "name_ar_norm": normalize_text(ar) or None, **service.read_from_names(item), "updated_at": now}
        try:
            db.execute(f"UPDATE items SET {', '.join(f'{c}=?' for c in cols)} WHERE id=? AND org_id=?", (*cols.values(), it["id"], ctx.org_id))
            done.append((it, ar, en))
        except sqlite3.IntegrityError:
            continue
    for i in range(0, len(done) or 1, 500):
        part = done[i:i + 500]
        audit.record(db, ctx, _SPACES, "item", None, before={"names": [[r["id"], r["name_ar"], r["name_en"]] for r, _, _ in part]},
                     after={"names": [[r["id"], ar, en] for r, ar, en in part], "items": len(part), **extra})
    return len(done)


def tidy_spaces(db: Database, ctx: Context, count) -> dict:
    """Every name that only wants its spaces and its units, in one press."""
    ctx.require("items.price")
    ctx.require("items.write")
    hide = "" if ctx.can("items.hidden") else " AND coalesce(hidden,0)=0"
    with db.transaction():
        rows = spaces(db.all(f"SELECT {_NAMES} FROM items WHERE org_id=? AND status='active'{hide}", (ctx.org_id,)))
        if not rows or count != len(rows):
            raise Conflict("الأسماء اتغيرت من ساعة ما ظهرت. اضغط «افحص تاني»", code="fix_changed")
        run = new_id()
        n = _write_names(db, ctx, rows, {"run": run})
    matching.invalidate(ctx.org_id)
    return {"run": run, "items": n, "left": len(rows) - n}


def last_spaces(db: Database, ctx: Context) -> dict | None:
    """The last press of `tidy_spaces` that was not taken back."""
    gone, found = set(), {}
    for r in db.all("SELECT after_json, at FROM audit_log WHERE org_id=? AND action=? ORDER BY seq", (ctx.org_id, _SPACES)):
        a = json.loads(r["after_json"])
        if a.get("undo"):
            gone.add(a["run"])
        else:
            run = found.setdefault(a["run"], {"run": a["run"], "at": r["at"], "items": 0})
            run["items"] += a["items"]
    live = [v for k, v in found.items() if k not in gone]
    return live[-1] if live else None


def undo_spaces(db: Database, ctx: Context, run) -> dict:
    ctx.require("items.price")
    ctx.require("items.write")
    last = last_spaces(db, ctx)
    if not last or last["run"] != run:
        raise NotFound("مفيش ضبط أسماء بالرقم ده، أو اترجع قبل كده", code="fix_gone")
    was, now = {}, {}
    for r in db.all("SELECT before_json, after_json FROM audit_log WHERE org_id=? AND action=? AND json_extract(after_json,'$.run')=?", (ctx.org_id, _SPACES, run)):
        was |= {i: (ar, en) for i, ar, en in json.loads(r["before_json"])["names"]}
        now |= {i: (ar, en) for i, ar, en in json.loads(r["after_json"])["names"]}
    hide = "" if ctx.can("items.hidden") else " AND coalesce(hidden,0)=0"          # an item he may not see is neither written nor counted
    with db.transaction():
        here = db.all(f"SELECT {_NAMES} FROM items WHERE org_id=? AND id IN (SELECT value FROM json_each(?)){hide}", (ctx.org_id, json.dumps(list(was))))
        rows = [(r, *was[r["id"]]) for r in here if (r["name_ar"], r["name_en"]) == now[r["id"]]]
        n = _write_names(db, ctx, rows, {"run": run, "undo": True})
    matching.invalidate(ctx.org_id)
    return {"back": n, "kept": len(here) - n}
