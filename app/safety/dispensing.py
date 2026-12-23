"""Dispensing rules by active ingredient (U2-21, widened for the inspectors' test purchase, owner 10/12/2026).

Two warnings, both impossible to miss:
  1. the moment an item with a listed ingredient enters the invoice: a full-screen notice the cashier must close
     (screen side, from `for_items`, once per ingredient and invoice) and a red line above the items;
  2. on saving the invoice: `findings` turns every listed item into a safety finding the cashier must answer
     before the sale completes, logged with his name (safety_events):
       confirm  type the prescription (doctor, date) or the patient's details   -> anyone selling
       block    an injectable reserve antibiotic (licensed medical facility only) -> owner/manager PIN + reason
       forbid   pseudoephedrine over one pack, or again for the same customer within a week -> never passes

Built in, each with its legal source (checked against the EDA texts 10/12/2026):
  * EDA decree 375/2026 guide: gabapentin, eszopiclone, cyclopentolate, tropicamide, clozapine
  * EDA decree 268/2024: the 11 reserve antibiotics (oral = stamped prescription with dose and duration,
    injectable = licensed medical facility only)
  * EDA guide for pseudoephedrine (release 2, 08/2025): one pack per patient per visit, again after a week
  * narcotics / psychotropic schedules: pregabalin (475/2019), tramadol (125/2012), ketamine and phenobarbital
    (858/2025), and the internationally scheduled psychotropics marked «محتاج تأكيد الجدول» in their source
Any other ingredient the owner adds starts disabled and marked «محتاج تأكيد» until he turns it on.

Stored as one JSON value in org_settings (key 'dispensing_notes'): no database change. An item matches when its
active ingredient (or its ingredient key) contains a listed name as a whole word, or its English or Arabic name does.
"""
from __future__ import annotations

import json
import re
from functools import lru_cache

from ..catalog.normalize import normalize_text
from ..core import audit
from ..core.errors import ValidationFailed
from ..core.permissions import Context
from ..db import Database

KEY = "dispensing_notes"
SOURCE = "دليل قرار هيئة الدواء 375 لسنة 2026"
RULES_375 = ["روشتة سارية", "أقصى كمية تكفي شهر", "الروشتة تتصرف لحد 3 مرات أو المدة المكتوبة فيها",
             "يتسجل في دفتر الوارد والمنصرف"]
SRC_RESERVE = "قرار هيئة الدواء 268 لسنة 2024 (المضادات الحيوية الاحتياطية)"
RULES_RESERVE = ["مضاد حيوي احتياطي: لا يُصرف إلا بروشتة مختومة بختم الطبيب المعالج ومكتوب فيها الجرعة ومدة العلاج",
                 "الحقن منه ممنوع صرفها من الصيدلية: تُصرف عن طريق منشأة طبية مرخصة بس"]
SRC_PSE = "دليل هيئة الدواء لصرف مستحضرات السودوإفيدرين (الإصدار 2، أغسطس 2025)"
RULES_PSE = ["علبة واحدة بس للمريض في المرة", "مايتصرفش تاني لنفس المريض إلا بعد أسبوع",
             "اتأكد من بيانات المريض قبل الصرف", "يتسجل في دفتر الوارد والمنصرف"]
RULES_SCHED = ["مدرج بجداول المخدرات أو المؤثرات النفسية: لا يُصرف إلا بروشتة طبية بالشروط الخاصة بالجداول",
               "يتسجل في دفتر الجداول"]


def _rule(rules, source, *, names=(), rx=True, max_packs=None, repeat_days=None, inj_block=False, group=""):
    return {"enabled": True, "confirmed": True, "rules": rules, "source": source, "names": list(names), "rx": rx,
            "max_packs": max_packs, "repeat_days": repeat_days, "inj_block": inj_block, "group": group}


DEFAULTS = {name: _rule(RULES_375, SOURCE, group="قد يُساء استخدامه")
            for name in ("gabapentin", "eszopiclone", "cyclopentolate", "tropicamide", "clozapine")}
DEFAULTS["gabapentin"]["names"] = ["جابابنتين"]
DEFAULTS["tropicamide"]["names"] = ["تروبيكاميد"]
DEFAULTS["clozapine"]["names"] = ["كلوزابين"]
for _n in ("aztreonam", "ceftaroline", "avibactam", "ceftolozane", "colistin", "colistimethate", "dalbavancin",
           "daptomycin", "linezolid", "tedizolid", "tigecycline"):
    DEFAULTS[_n] = _rule(RULES_RESERVE, SRC_RESERVE, inj_block=True, group="مضاد حيوي احتياطي")
DEFAULTS["linezolid"]["names"] = ["لينزوليد"]
DEFAULTS["pseudoephedrine"] = _rule(RULES_PSE, SRC_PSE, rx=False, max_packs=1, repeat_days=7, group="سودوإفيدرين",
                                    names=["سودوافدرين", "سودوافيدرين", "سودوإفيدرين", "سودوإفدرين", "سودوفيدرين"])
for _n, _src in (("pregabalin", "قرار وزير الصحة 475 لسنة 2019 (الجدول 3 بقانون المخدرات)"),
                 ("tramadol", "قرار وزير الصحة 125 لسنة 2012 (الجدول 1 بقانون المخدرات)"),
                 ("ketamine", "قرار هيئة الدواء 858 لسنة 2025 (الجدول الأول)"),
                 ("phenobarbital", "قرار هيئة الدواء 858 لسنة 2025 (الجدول الثاني)"),
                 ("phenobarbitone", "قرار هيئة الدواء 858 لسنة 2025 (الجدول الثاني)")):
    DEFAULTS[_n] = _rule(RULES_SCHED, _src, group="جداول")
DEFAULTS["pregabalin"]["names"] = ["بريجابالين"]
DEFAULTS["tramadol"]["names"] = ["ترامادول"]
_UNVERIFIED = "مؤثرات نفسية (القرار 172 لسنة 2011) — محتاج تأكيد الجدول من نص القرار"
for _n in ("nalbuphine", "alprazolam", "clonazepam", "bromazepam", "diazepam", "lorazepam", "midazolam", "zolpidem",
           "methylphenidate"):
    DEFAULTS[_n] = _rule(RULES_SCHED, _UNVERIFIED, group="جداول")
DEFAULTS["nalbuphine"]["names"] = ["نالبوفين"]
MAX_NOTES, MAX_RULES, MAX_TEXT = 100, 8, 160
LEGAL = ("source", "names", "rx", "max_packs", "repeat_days", "inj_block", "group")


def get(db: Database, org_id: str) -> dict:
    r = db.one("SELECT value FROM org_settings WHERE org_id=? AND key=?", (org_id, KEY))
    try:
        stored = json.loads(r["value"]) if r else {}
    except ValueError:
        stored = {}
    out = json.loads(json.dumps(DEFAULTS))
    for name, v in (stored if isinstance(stored, dict) else {}).items():
        if isinstance(v, dict):
            base = out.get(name, {"enabled": False, "confirmed": False, "rules": [], "source": None})
            merged = {**base, **v}
            if name in DEFAULTS:      # the legal limits and the source come from the code, never from the setting
                merged.update({k: DEFAULTS[name][k] for k in LEGAL})
            out[name] = merged
    return out


def save(db: Database, ctx: Context, notes: dict) -> dict:
    """Owner / settings.manage. notes: {ingredient: {enabled?, rules?}}; a new ingredient starts disabled and
    unconfirmed; turning one on confirms it."""
    ctx.require("settings.manage")
    if not isinstance(notes, dict) or len(notes) > MAX_NOTES:
        raise ValidationFailed("بيانات غير صحيحة")
    before = get(db, ctx.org_id)
    new = json.loads(json.dumps(before))
    for raw, v in notes.items():
        name = normalize_text(str(raw))[:60]
        if not name or not isinstance(v, dict):
            raise ValidationFailed("اكتب اسم المادة الفعالة")
        cur = new.get(name) or {"enabled": False, "confirmed": False, "rules": [], "source": None}
        if v.get("remove"):
            if name in DEFAULTS:
                raise ValidationFailed("المادة دي من دليل القرار: تتقفل بس، ماتتمسحش")
            new.pop(name, None)
            continue
        if "rules" in v:
            rules = v["rules"]
            if not isinstance(rules, list) or len(rules) > MAX_RULES:
                raise ValidationFailed(f"حتى {MAX_RULES} سطور")
            cur["rules"] = [str(x).strip()[:MAX_TEXT] for x in rules if str(x).strip()]
        if "enabled" in v:
            cur["enabled"] = bool(v["enabled"])
            if cur["enabled"]:
                cur["confirmed"] = True
        new[name] = cur
    stored = {k: v for k, v in new.items() if DEFAULTS.get(k) != v}
    with db.transaction():
        db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?,?,?) ON CONFLICT(org_id, key)"
                   " DO UPDATE SET value=excluded.value", (ctx.org_id, KEY, json.dumps(stored, ensure_ascii=False)))
        audit.record(db, ctx, "settings.dispensing_notes", "organization", ctx.org_id, before=before, after=new)
    return get(db, ctx.org_id)


_plain = lru_cache(maxsize=4096)(normalize_text)      # the same names come back at every change of an open invoice


def _text(it: dict) -> str:
    """The item's names, each on a line of its own: a rule's name never runs from one into the next."""
    return "\n".join(_plain(it[f]) for f in ("active_ingredient", "ingredient_key", "name_en", "name_ar") if it.get(f))


def _matches(text: str, name: str, v: dict) -> bool:
    return any(n in text and re.search(rf"(?<![a-z؀-ۿ]){re.escape(n)}(?![a-z؀-ۿ])", text)
               for n in (name, *(v.get("names") or [])))


def _carried(it: dict, notes: dict) -> list[str]:
    """The notes this item carries, in their order. Its names are read once, not again for each of the forty rules."""
    text = _text(it)
    return [name for name, v in notes.items() if (name in text or v.get("names")) and _matches(text, name, v)]


def _injectable(it: dict) -> bool:
    from ..catalog.normalize import normalize_form
    form = (it.get("dosage_form") or it.get("form") or "").lower()
    if form in ("amp", "vial", "inj"):
        return True
    if any(normalize_form(it.get(f)) in ("amp", "vial") for f in ("name_en", "name_ar")):
        return True
    import re                           # infusion bags and IV solutions too (Codex P1 #776, as suggest_sections.py)
    text = " ".join(str(it.get(f) or "") for f in ("name_en", "name_ar", "dosage_form", "form")).lower()
    return bool(re.search(r"(?<![a-z])(inj|injection|infusion|inf|i\.?v|amp|ampoule|ampule|vial|bag)(?![a-z])"
                          r"|حقن|أمبول|امبول|فيال|تسريب|وريدي|محلول وريد", text))


def for_items(db: Database, org_id: str, items: list[dict]) -> list[dict]:
    """The enabled notes that apply to these items (dicts with active_ingredient / ingredient_key / name_en / name),
    one per ingredient, in the invoice's order."""
    notes = {k: v for k, v in get(db, org_id).items() if v.get("enabled") and v.get("rules")}
    out, seen = [], set()
    for it in items:
        for name in _carried(it, notes):
            v = notes[name]
            if name not in seen:
                seen.add(name)
                out.append({"ingredient": name, "rules": v["rules"], "source": v.get("source"),
                            "group": v.get("group") or "", "item": it.get("name") or it.get("name_en"),
                            "injectable_banned": bool(v.get("inj_block") and _injectable(it)),
                            "max_packs": v.get("max_packs")})
    return out


def findings(db: Database, org_id: str, lines: list[dict], *, customer_id: str | None = None) -> list:
    """The save-time gate: what the cashier must answer before an invoice with listed items completes.
    lines: [{"item": item dict, "qty_base": int}]. One finding per item and rule, never silent."""
    from .engine import Finding
    notes = {k: v for k, v in get(db, org_id).items() if v.get("enabled") and v.get("rules")}
    out = []
    qty: dict[str, int] = {}
    for l in lines:
        qty[l["item"]["id"]] = qty.get(l["item"]["id"], 0) + int(l["qty_base"])
    # packs of each ingredient on the whole invoice: two different items with pseudoephedrine count together
    # a compound item counts for every listed ingredient it carries, not only the first one (Codex P2 #776)
    carried: dict[str, list[str]] = {}
    for l in lines:
        it = l["item"]
        if it["id"] not in carried:
            carried[it["id"]] = _carried(it, notes)
    from fractions import Fraction
    packs: dict[str, Fraction] = {}       # exact: one pack is one pack, no rounding (AGENTS.md quantities)
    for iid, names in carried.items():
        it = next(l["item"] for l in lines if l["item"]["id"] == iid)
        for n in names:
            packs[n] = packs.get(n, Fraction(0)) + Fraction(qty[iid], max(1, int(it.get("pack_size") or 1)))
    done = set()
    for l in lines:
        it = l["item"]
        if it["id"] in done:
            continue
        done.add(it["id"])
        name_shown = it.get("name_en") or it.get("name_ar") or it.get("name") or ""
        for name in carried[it["id"]]:
            v = notes[name]
            src = {"name": v.get("source") or "", "version": "", "ref": ""}
            title = v.get("group") or name
            if v.get("inj_block") and _injectable(it):
                out.append(Finding(code="reg_injectable", severity="critical", item_ids=[it["id"]], requires="block",
                                   basis="owner", source=src,
                                   message=f"{name_shown}: {title} حقن — ممنوع صرفه من الصيدلية، يُصرف عن طريق منشأة"
                                           " طبية مرخصة بس. لو هيتصرف لازم موافقة المالك أو المدير وسبب مكتوب."))
                continue                # this ingredient is decided; the item's other listed ingredients still apply
            if v.get("max_packs") and packs.get(name, 0) > v["max_packs"]:
                out.append(Finding(code="reg_quantity", severity="critical", item_ids=[it["id"]], requires="forbid",
                                   basis="owner", source=src,
                                   message=f"{name_shown}: الحد {v['max_packs']} علبة بس للمريض في المرة."
                                           " قلّل الكمية الأول."))
            if v.get("repeat_days") and customer_id and _bought_lately(db, org_id, customer_id, name, v,
                                                                        v["repeat_days"]):
                out.append(Finding(code="reg_repeat", severity="critical", item_ids=[it["id"]], requires="forbid",
                                   basis="owner", source=src,
                                   message=f"{name_shown}: العميل ده اتصرفله نفس المادة من أقل من"
                                           f" {v['repeat_days']} أيام. ممنوع الصرف تاني قبل المدة."))
            ask = ("اكتب اسم الطبيب وتاريخ الروشتة" if v.get("rx")
                   else "اكتب اسم المريض ورقم هاتفه المحمول (11 رقمًا) بعد التأكد من بياناته")
            out.append(Finding(code="reg_rx" if v.get("rx") else "reg_patient", severity="high", item_ids=[it["id"]],
                               requires="confirm", basis="owner", source=src, ask=ask, rule_id=f"reg:{name}",
                               message=f"{name_shown}: {title} — " + " · ".join(v["rules"])))
            # no break: every listed ingredient of a compound item applies its own limits (Codex P2 #776)
    return out


def _sold(db: Database, org_id: str, sale_id: str, name: str, v: dict) -> bool:
    """The completed invoice really sold the ingredient: an answer typed on an attempt whose item was later taken off
    the invoice is not a dispensing (Codex P2 on #789)."""
    rows = db.all("SELECT DISTINCT i.name_en, i.name_ar, i.active_ingredient, i.ingredient_key FROM sale_lines l"
                  " JOIN items i ON i.id=l.item_id AND i.org_id=?"
                  " WHERE l.sale_id=? AND l.qty_base>0", (org_id, sale_id))
    return any(_matches(_text(dict(r)), name, v) for r in rows)


def _bought_lately(db: Database, org_id: str, customer_id: str, name: str, v: dict, days: int) -> bool:
    from datetime import timedelta

    from ..core.accounts import iso, utcnow
    since = iso(utcnow() - timedelta(days=days))
    rows = db.all("SELECT DISTINCT i.name_en, i.name_ar, i.active_ingredient, i.ingredient_key FROM sales s"
                  " JOIN sale_lines l ON l.sale_id=s.id JOIN items i ON i.id=l.item_id"
                  " WHERE s.org_id=? AND s.customer_id=? AND s.status='completed' AND s.completed_at>=?",
                  (org_id, customer_id, since))
    return any(_matches(_text(dict(r)), name, v) for r in rows)




def _phones(text: str | None) -> set[str]:
    import re
    from ..core.numbers import DIGIT_TABLE
    digits = re.sub(r"\D", "", (text or "").translate(DIGIT_TABLE))
    return set(re.findall(r"(?=(01[0125]\d{8}))", digits))


SOLD_CODE = "reg_patient_sold"


def record_patients(db: Database, ctx, findings: list, decisions: dict, sale_id: str) -> None:
    """Inside the posting transaction: the patient answer the invoice really completed with, written once. An
    answer from a request that lost the race (the invoice was no longer a draft) rolls back with it, so the
    repeat-days check reads only these (Codex P2 on #789). decision 'shown' keeps them out of the confirm counts."""
    from ..db import new_id
    for i, f in enumerate(findings):
        if f.code != "reg_patient" or not (f.rule_id or "").startswith("reg:"):
            continue
        answer = decisions.get(i) if i in decisions else decisions.get(str(i))
        if not (answer or "").strip():
            continue
        db.execute("INSERT INTO safety_events (id, org_id, user_id, context_type, context_id, rule_id, rule_version,"
                   " finding_code, severity, message, decision, reason) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                   (new_id(), ctx.org_id, ctx.user_id, "sale", sale_id, f.rule_id, f.rule_version, SOLD_CODE,
                    f.severity, f.message, "shown", answer.strip()))


def check_answers(db: Database, org_id: str, findings: list, decisions: dict, sale_id: str,
                  customer_id: str | None = None) -> None:
    """Save time, for a rule with a repeat interval (pseudoephedrine): the patient's mobile number is required and
    is checked against the sales completed in the interval, so a cash sale with no customer is checked too
    (Codex P1 on #776). Raises; nothing is written."""
    from datetime import timedelta

    from ..core.accounts import utcnow
    from ..core.errors import Conflict, ValidationFailed
    from ..core.messages import msg
    if any(f.requires == "forbid" for f in findings):
        return                          # the law's refusal comes first, from resolve()
    notes = get(db, org_id)
    if customer_id:                     # again here: complete() calls this under the write lock too (Codex P1)
        for f in findings:
            name = (f.rule_id or "")[4:]
            v = notes.get(name) or {}
            if f.code == "reg_patient" and v.get("repeat_days") and v.get("enabled") and \
                    _bought_lately(db, org_id, customer_id, name, v, v["repeat_days"]):
                raise Conflict(msg("sale.dispense_repeat"), code="dispense_repeat")
    seen: set[str] = set()               # one patient per invoice, so the sale's last answer holds him (Codex P1)
    for i, f in enumerate(findings):
        if f.code != "reg_patient" or not (f.rule_id or "").startswith("reg:"):
            continue
        name = f.rule_id[4:]
        days = (notes.get(name) or {}).get("repeat_days")
        if not days:
            continue
        answer = decisions.get(i) if i in decisions else decisions.get(str(i))
        if not (answer or "").strip():
            continue                    # no answer yet: resolve() returns the findings so the screen shows the box
        mine = _phones(answer)
        if not mine:
            raise ValidationFailed(msg("sale.patient_phone_required"), code="patient_phone_required")
        if len(mine) > 1 or (seen and mine != seen):
            raise ValidationFailed(msg("sale.one_patient_per_invoice"), code="one_patient_per_invoice")
        seen = mine
        since = (utcnow() - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S")
        rows = db.all("SELECT e.context_id, e.reason FROM safety_events e"
                      " JOIN sales s ON s.id=e.context_id AND s.org_id=e.org_id"
                      " WHERE e.org_id=? AND e.finding_code=? AND e.rule_id=?"
                      " AND e.at>=? AND s.status='completed' AND s.id<>? ORDER BY e.at, e.rowid",
                      (org_id, SOLD_CODE, f.rule_id, since, sale_id))
        last = {r["context_id"]: r["reason"] for r in rows}   # the answer the sale completed with (Codex P2 x2)
        v = notes.get(name) or {}
        if any(mine & _phones(reason) and _sold(db, org_id, sid, name, v) for sid, reason in last.items()):
            raise Conflict(msg("sale.dispense_repeat"), code="dispense_repeat")
