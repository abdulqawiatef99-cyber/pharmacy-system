"""Customers: profile, credit account, monthly (chronic) orders the pharmacist confirms."""
from __future__ import annotations

import json
import re
from datetime import date, timedelta

from ..core import audit
from ..core.errors import Conflict, NotFound, ValidationFailed
from ..core.messages import day_read, msg
from ..core.numbers import normalize_digits, whole_number
from ..core.permissions import Context
from ..db import Database, new_id


from ..catalog.normalize import letters_sql, normalize_text, spelling_key, spelling_sql
from ..core.clock import local_day_bounds, local_day_text, local_month_sql, local_today

# update 1: a name also matches by its Arabic spelling key (جالهوم = جلهوم, ى/ي, ة/ه), every word of the query
SEARCH_SQL = ("c.name LIKE ? OR coalesce(c.name_alt,'') LIKE ? OR coalesce(c.phone,'') LIKE ?"
              " OR coalesce(c.phone2,'') LIKE ? OR coalesce(c.phone3,'') LIKE ?"
              f" OR ({spelling_sql('c.name')} LIKE ? AND ? <> '%%')"
              " OR (" + spelling_sql("coalesce(c.name_alt,'')") + " LIKE ? AND ? <> '%%')")
SEARCH_N = 9
TEXT_FIELDS = ("name", "name_alt", "address1", "address2", "phone", "phone2", "phone3", "notes")


EG_MOBILE = re.compile(r"(?:\+|00)?20(1[0125]\d{8})")


def clean_phone(v) -> str | None:
    """Keeps digits and a leading +; Arabic-Indic digits become 0-9. An Egyptian mobile in its international
    form (+20 / 0020 / 20) is saved as the local 01... number, so one buyer is one number (#324 M2-20)."""
    s = normalize_digits(str(v or "").strip())
    s = re.sub(r"[^\d+]", "", s)
    if not s:
        return None
    if not re.fullmatch(r"\+?\d{3,15}", s):
        raise ValidationFailed(msg("customer.phone_invalid").format(phone=v))
    m = EG_MOBILE.fullmatch(s)
    return "0" + m.group(1) if m else s


def search_terms(q: str) -> list[str]:
    """The SEARCH_SQL parameters: a whole Egyptian mobile typed in any form is looked up in the form it is saved
    in (01...), so +20 10... finds the customer; anything else (a name, part of a number) as typed."""
    q = str(q or "").strip()
    ph = q
    try:
        c = clean_phone(q)
        if c and re.fullmatch(r"01[0125]\d{8}", c):
            ph = c
    except ValidationFailed:
        pass
    key = "%" + "%".join(spelling_key(q).split()) + "%"
    return [f"%{q}%"] * 2 + [f"%{ph}%"] * 3 + [key, key] * 2


# update 1 (owner 21/11: «د محمد الشربيني», E-Stock code 335, not found): titles are not part of the name
_TITLES = {"د", "دكتر", "لدكتر", "دكتره", "لدكتره", "دك", "ا", "استاذ", "ستاذ", "استذ", "ستذ", "م", "مهندس", "مهندسه"}
_TITLE_PREFIXES = ("", "د/ ", "د/", "د ", "د. ", "د.", "دكتر ", "لدكتر ", "دكتره ")   # in spelling_sql form
_TITLE_LETTERS = ("", "د/ ", "د/", "د ", "د. ", "د.", "دكتور ", "الدكتور ", "دكتوره ", "الدكتوره ")   # the same titles as they are written
ESTOCK_TAG = "كود إي ستوك: "
# the E-Stock code as a number, for sorting (the move writes «كود إي ستوك: N» first in the notes)
CODE_SQL = (f"CASE WHEN substr(coalesce(c.notes,''), 1, {len(ESTOCK_TAG)}) = '{ESTOCK_TAG}'"
            f" THEN CAST(substr(c.notes, {len(ESTOCK_TAG) + 1}) AS INTEGER) END")


def search_clause(q: str) -> tuple[str, list, str, list]:
    """WHERE part and ORDER BY rank for a customer search, POS and the customers screen alike: name / second name /
    phones as typed; every word of the query in any order, by its Arabic spelling key (أإآ/ا, ى/ي, ة/ه, long
    vowels; «د/» «دكتور» dropped); and the E-Stock customer code exactly (kept in the notes by the move), ranked
    first. Returns (where_sql, params, rank_sql, rank_params)."""
    q = str(q or "").strip()[:100]
    parts, params = [SEARCH_SQL], search_terms(q)
    words = [w for w in spelling_key(q.replace("/", " ").replace(".", " ")).split() if w not in _TITLES]
    if words:
        one = f"({spelling_sql('c.name')} LIKE ? OR " + spelling_sql("coalesce(c.name_alt,'')") + " LIKE ?)"
        parts.append("(" + " AND ".join([one] * len(words)) + ")")
        for w in words:
            params += [f"%{w}%", f"%{w}%"]
    # exact, never LIKE (a typed % or _ is not a wildcard), and ٣٣٥ is 335 (the move writes ASCII digits)
    code = normalize_digits(q)
    code_sql = "(coalesce(c.notes,'') = ? OR substr(coalesce(c.notes,''), 1, length(?)) = ?)"
    code_params = [ESTOCK_TAG + code, ESTOCK_TAG + code + "؛", ESTOCK_TAG + code + "؛"]
    parts.append(code_sql)
    params += code_params
    # owner 21/11: the exact code first, then names starting with what was typed (a title before it allowed), then the rest.
    # The letters as they were typed come before a name that is only spelled near it: «محمود» stood after five «محمد» (a debt
    # goes to the account that is chosen, and Enter chooses the first; the tester's day, 23/12/2026)
    typed = [w for w in normalize_text(q.replace("/", " ").replace(".", " ")).split() if spelling_key(w) and spelling_key(w) not in _TITLES]
    name = letters_sql("c.name")

    def begins(expr, prefixes, start):
        return [f"substr({expr}, 1, length(?)) = ?"] * len(prefixes), [x for t in prefixes for x in (t + start, t + start)]
    first_sql, first_params = begins("c.name", ("",), q)
    if typed:
        a, b = begins(name, _TITLE_LETTERS, " ".join(typed))
        first_sql, first_params = first_sql + a, first_params + b
    held = " AND ".join([f"instr(' '||{name}, ?) > 0"] * len(typed)) or "0"        # every word typed begins a word of the name
    near_sql, near_params = begins(spelling_sql("c.name"), _TITLE_PREFIXES, " ".join(words)) if words else (["0"], [])
    rank = (f"CASE WHEN {code_sql} THEN 0 WHEN ? <> '' AND ({' OR '.join(first_sql)}) THEN 1 WHEN {held} THEN 2"
            f" WHEN {' OR '.join(near_sql)} THEN 3 ELSE 4 END")
    return " OR ".join(f"({p})" for p in parts), params, rank, code_params + [q] + first_params + [" " + w for w in typed] + near_params


def phone_forms(ph: str) -> list[str]:
    """Every way the same number may already be saved (numbers saved before the canonical form)."""
    if re.fullmatch(r"01[0125]\d{8}", ph):
        return [ph, "+2" + ph, "002" + ph, "2" + ph]
    return [ph]


def wa_number(phone: str | None) -> str | None:
    """International form for wa.me: Egyptian 01xxxxxxxxx -> 201xxxxxxxxx."""
    if not phone:
        return None
    p = phone.lstrip("+")
    if re.fullmatch(r"01[0125]\d{8}", p):
        return "2" + p
    if re.fullmatch(r"201[0125]\d{8}", p) or (phone.startswith("+") and len(p) >= 8):
        return p
    return None


def canonical(ph: str) -> str:
    """A saved number in the form clean_phone gives today (one saved before keeps its text if odd)."""
    try:
        return clean_phone(ph) or ph
    except ValidationFailed:
        return ph


def phone_doubles(db: Database, ctx: Context) -> list[dict]:
    """Customers that share one number in two forms, saved before the canonical form: for the owner to
    review and merge by hand (#324 M2-20). Nothing is changed here."""
    ctx.require("customers.manage")
    groups: dict[str, dict[str, dict]] = {}
    for r in db.all("SELECT id, name, phone, phone2, phone3 FROM customers WHERE org_id=? AND is_active=1"
                    " AND coalesce(phone, phone2, phone3) IS NOT NULL", (ctx.org_id,)):
        for k in ("phone", "phone2", "phone3"):
            if r[k]:
                groups.setdefault(canonical(r[k]), {})[r["id"]] = {"id": r["id"], "name": r["name"]}
    return [{"phone": ph, "customers": list(cs.values())} for ph, cs in sorted(groups.items()) if len(cs) > 1]


def check_phones(db: Database, org_id: str, phones: list[str], exclude: str | None = None) -> None:
    """Call inside the write transaction: two tills saving the same number cannot both pass."""
    for ph in phones:
        forms = phone_forms(ph)
        q = ",".join("?" * len(forms))
        r = db.one(f"SELECT id, name FROM customers WHERE org_id=? AND (phone IN ({q}) OR phone2 IN ({q})"
                   f" OR phone3 IN ({q}))" + (" AND id<>?" if exclude else ""),
                   (org_id, *forms, *forms, *forms) + ((exclude,) if exclude else ()))
        if r:
            raise Conflict(msg("customer.phone_taken"))
    if len(set(phones)) != len(phones):
        raise ValidationFailed(msg("customer.phone_duplicate"))


def _bal_sql() -> str:
    # org_id too: the ledger index is (org_id, customer_id); without it every balance read the whole ledger (#113)
    return "coalesce((SELECT sum(amount) FROM customer_ledger l WHERE l.org_id=c.org_id AND l.customer_id=c.id),0)"


def _due(at: str, every_days: int) -> date:
    """The day a monthly item is due: so many days after the pharmacy's day it was last taken on."""
    return date.fromisoformat(local_day_text(at)) + timedelta(days=every_days)


def next_refills(db: Database, org_id: str, ids: list[str] | None = None) -> dict[str, str]:
    """{customer: the day the first of his monthly items is due}, of all of them or of these. The list, the customer's card
    and the home screen say one day."""
    out: dict[str, str] = {}
    for r in db.all("SELECT customer_id, coalesce(last_at, created_at) at, every_days FROM customer_refills WHERE org_id=:org"
                    " AND (:ids IS NULL OR customer_id IN (SELECT value FROM json_each(:ids)))",
                    {"org": org_id, "ids": None if ids is None else json.dumps(ids)}):
        due = _due(r["at"], r["every_days"]).isoformat()
        out[r["customer_id"]] = min(due, out.get(r["customer_id"], due))
    return out


def listing(db: Database, ctx: Context, q: str = "", only: str | None = None, today: date | None = None,
            sort: str | None = None) -> list[dict]:
    """only: debt (they owe us) / credit (we owe them, biggest first; zero is in neither) / refill. Every customer is listed (owner 21/11: none hidden for E-Stock's flags). sort: code (the
    E-Stock code, default) / name / balance; a search puts the exact code first, then names starting with it."""
    ctx.require("sales.read")
    today = today or local_today()
    rank, rank_params = "1", []
    sql = (f"SELECT c.*, {_bal_sql()} balance, {CODE_SQL} estock_code," " {rank} rank"
           " FROM customers c WHERE c.org_id=?")
    params: list = [ctx.org_id]
    if q.strip():
        where, wp, rank, rank_params = search_clause(q)
        sql += f" AND ({where})"
        params += wp
    sql = sql.replace("{rank}", rank)
    params = rank_params + params
    # the filter runs before the 300 limit, so a big customer list never hides a debtor
    sql = f"SELECT * FROM ({sql}) WHERE 1=1"
    if only == "debt":
        sql += " AND balance > 0"
    elif only == "credit":                     # #291: the pharmacy owes them (negative ledger balance)
        sql += " AND balance < 0"
    elif only == "refill":
        soon = (today + timedelta(days=5)).isoformat()
        sql += " AND id IN (SELECT value FROM json_each(?))"
        params.append(json.dumps([cid for cid, due in next_refills(db, ctx.org_id).items() if due <= soon]))
    # «بالرصيد»: the biggest amount first; for the customers we owe (negative) that is the most negative first
    order = {"name": "name", "balance": "balance, name" if only == "credit" else "balance DESC, name",
             "code": "estock_code IS NULL, estock_code, name"}.get(sort or ("balance" if only in ("debt", "credit") else "code"))
    if order is None:
        raise ValidationFailed(msg("customer.sort_unknown"))
    sql += f" ORDER BY rank, {order} LIMIT 300"
    rows = [dict(r) for r in db.all(sql, tuple(params))]
    due = next_refills(db, ctx.org_id, [r["id"] for r in rows])
    return [{**r, "next_refill": due.get(r["id"])} for r in rows]


def update(db: Database, ctx: Context, cid: str, data: dict) -> dict:
    ctx.require("customers.manage")
    c = db.one("SELECT * FROM customers WHERE id=? AND org_id=?", (cid, ctx.org_id))
    if not c:
        raise NotFound(msg("sale.customer_not_found"))
    ch = {}
    for k in TEXT_FIELDS:
        if k in data:
            ch[k] = clean_phone(data[k]) if k.startswith("phone") else (str(data[k] or "").strip() or None)
    if "name" in ch and not ch["name"]:
        raise ValidationFailed(msg("customer.name_required"))
    phones = [ch.get(k, c[k]) for k in ("phone", "phone2", "phone3")]
    if "credit_limit" in data:
        try:                                   # as on create: true is not 1 piaster, and no number SQLite cannot hold
            v = whole_number(data["credit_limit"])
        except (TypeError, ValueError):
            raise ValidationFailed(msg("customer.credit_limit_invalid"))
        if v < 0:
            raise ValidationFailed(msg("customer.credit_limit_invalid"))
        ch["credit_limit"] = v
    if "whatsapp_ok" in data:
        ch["whatsapp_ok"] = int(bool(data["whatsapp_ok"]))
    if "credit_only" in data:
        # «آجل فقط» (credit_only.py): set and cleared by the owner or a manager only, never by a slip of a form
        if not isinstance(data["credit_only"], bool):
            raise ValidationFailed(msg("credit_only.flag_invalid"))
        if int(data["credit_only"]) != c["credit_only"]:
            from .credit_only import PERMISSION
            ctx.require(PERMISSION)
            ch["credit_only"] = int(data["credit_only"])
    # a credit-only customer's credit sale needs no `sales.credit` from the seller (credit_only.py), so his limit is
    # the only brake on it: raising that limit is the owner's or a manager's call, not any customer editor's
    if ch.get("credit_only", c["credit_only"]) and ch.get("credit_limit", c["credit_limit"]) > c["credit_limit"]:
        from .credit_only import PERMISSION
        ctx.require(PERMISSION)
    # a credit-only customer with no credit limit could never buy anything: refused at the source
    if ch.get("credit_only", c["credit_only"]) and ch.get("credit_limit", c["credit_limit"]) <= 0 \
            and ("credit_only" in ch or "credit_limit" in ch):
        raise ValidationFailed(msg("credit_only.needs_limit"), code="credit_only_needs_limit")
    if ch:
        with db.transaction():
            if any(k.startswith("phone") for k in ch):        # inside the write, as on create (#324 M2-20)
                check_phones(db, ctx.org_id, [canonical(p) for p in phones if p], exclude=cid)
            try:
                db.execute(f"UPDATE customers SET {', '.join(f'{k}=?' for k in ch)} WHERE id=? AND org_id=?",
                           (*ch.values(), cid, ctx.org_id))
            except Exception as e:
                if "UNIQUE" in str(e):
                    raise Conflict(msg("customer.phone_taken")) from e
                raise
            audit.record(db, ctx, "customer.update", "customer", cid, before={k: c[k] for k in ch}, after=ch)
    return profile(db, ctx, cid)


def profile(db: Database, ctx: Context, cid: str, today: date | None = None) -> dict:
    ctx.require("sales.read")
    c = db.one(f"SELECT c.*, {_bal_sql()} balance FROM customers c WHERE c.id=? AND c.org_id=?", (cid, ctx.org_id))
    if not c:
        raise NotFound(msg("sale.customer_not_found"))
    out = dict(c)
    k = db.one("SELECT id, name, discount_local_bp, discount_imported_bp, is_active FROM contracts WHERE id=?", (c["contract_id"],)) \
        if c["contract_id"] else None
    out["contract"] = dict(k) if k else None
    out["wa"] = [w for w in (wa_number(c[k]) for k in ("phone", "phone2", "phone3")) if w]
    if ctx.can("customers.manage"):
        # a customer's money history is for whoever runs the account, not every screen that may read a sale
        # (review full-2026-12-04 M-030)
        out["ledger"] = [dict(r) for r in db.all(
            "SELECT l.amount, l.kind, l.note, l.created_at, l.ref_id, u.full_name by_name FROM customer_ledger l LEFT JOIN users u"
            " ON u.id=l.created_by WHERE l.org_id=? AND l.customer_id=? ORDER BY l.created_at DESC LIMIT 100", (ctx.org_id, cid))]
    mine = "" if ctx.can("sales.totals") else " AND s.created_by=?"
    out["sales"] = [dict(r) for r in db.all(
        "SELECT s.id, s.sale_no, s.total, s.completed_at, s.status FROM sales s WHERE s.org_id=? AND s.customer_id=?"
        f" AND s.status<>'draft'{mine} ORDER BY s.completed_at DESC LIMIT 30",
        (ctx.org_id, cid) + (() if not mine else (ctx.user_id,)))]
    # what a colleague sold him is not shown to this person, and is never said to be nothing: how many, and no more
    out["sales_not_shown"] = db.one("SELECT count(*) n FROM sales s WHERE s.org_id=? AND s.customer_id=? AND s.status<>'draft' AND s.created_by<>?",
                                    (ctx.org_id, cid, ctx.user_id))["n"] if mine else 0
    today = today or local_today()
    from .service import Sales
    sales, refills = Sales(db, today), []
    for r in db.all("SELECT r.*, i.name_en, i.name_ar, i.pack_size, i.base_unit_name,"
                    " coalesce((SELECT sum(qty) FROM stock_balances b WHERE b.item_id=i.id AND b.org_id=r.org_id),0) stock"
                    " FROM customer_refills r JOIN items i ON i.id=r.item_id WHERE r.customer_id=? ORDER BY i.name_en", (cid,)):
        d = dict(r)
        if ctx.branch_id:                              # what «جهّز الطلب» can really add for him, as usual_items below
            d["stock"] = sales._held(ctx, ctx.branch_id, d["item_id"])[0]
        due = _due(d["last_at"] or d["created_at"], d["every_days"])
        d["due"], d["days_left"], d["in_stock"] = due.isoformat(), (due - today).days, d["stock"] >= d["qty_base"]
        refills.append(d)
    out["refills"] = refills
    first = db.one("SELECT min(completed_at) t FROM sales WHERE org_id=? AND customer_id=? AND status='completed'",
                   (ctx.org_id, cid))["t"]
    now = today.isoformat()[:7]
    month_of, args, *_ = local_month_sql("s.completed_at", local_day_text(first)[:7] or now, now)
    out["suggest_refills"] = [dict(r) for r in db.all(
        # bought the same item in 3+ different months: probably monthly medicine
        f"SELECT l.item_id, i.name_en, i.name_ar, count(DISTINCT {month_of}) months, max(l.qty_base) qty_base"
        " FROM sale_lines l JOIN sales s ON s.id=l.sale_id JOIN items i ON i.id=l.item_id WHERE s.org_id=? AND s.customer_id=?"
        " AND s.status='completed' AND l.item_id NOT IN (SELECT item_id FROM customer_refills WHERE customer_id=?)"
        " GROUP BY l.item_id HAVING months >= 3 ORDER BY months DESC LIMIT 10", (*args, ctx.org_id, cid, cid))]
    return out


def save_refill(db: Database, ctx: Context, cid: str, item_id: str, qty_base: int, every_days: int = 30) -> dict:
    ctx.require("customers.manage")
    if not isinstance(qty_base, int) or qty_base <= 0 or not isinstance(every_days, int) or not 7 <= every_days <= 180:
        raise ValidationFailed(msg("customer.contract_qty_invalid"))
    if not db.one("SELECT 1 FROM customers WHERE id=? AND org_id=?", (cid, ctx.org_id)) or \
            not db.one("SELECT 1 FROM items WHERE id=? AND org_id=?", (item_id, ctx.org_id)):
        raise NotFound(msg("customer.customer_or_item_missing"))
    with db.transaction():
        db.execute("INSERT INTO customer_refills (id, org_id, customer_id, item_id, qty_base, every_days) VALUES (?,?,?,?,?,?)"
                   " ON CONFLICT(customer_id, item_id) DO UPDATE SET qty_base=excluded.qty_base, every_days=excluded.every_days",
                   (new_id(), ctx.org_id, cid, item_id, qty_base, every_days))
        audit.record(db, ctx, "customer.refill_save", "customer", cid, after={"item": item_id, "qty": qty_base, "days": every_days})
    return profile(db, ctx, cid)


def remove_refill(db: Database, ctx: Context, cid: str, item_id: str) -> dict:
    ctx.require("customers.manage")
    with db.transaction():
        db.execute("DELETE FROM customer_refills WHERE customer_id=? AND item_id=? AND org_id=?", (cid, item_id, ctx.org_id))
        audit.record(db, ctx, "customer.refill_remove", "customer", cid, after={"item": item_id})
    return profile(db, ctx, cid)


def prepare_refill(db: Database, ctx: Context, cid: str) -> str:
    """Open a cashier invoice for this customer with his monthly items (only what is in stock).
    The pharmacist reviews it and completes it like any sale."""
    from .service import Sales
    s = Sales(db)
    sid = s.create(ctx, cid)
    added = 0
    for r in db.all("SELECT item_id, qty_base FROM customer_refills WHERE customer_id=? AND org_id=?", (cid, ctx.org_id)):
        try:
            s.add_line(ctx, sid, r["item_id"], units=r["qty_base"])
            added += 1
        except Conflict:
            continue                     # not enough stock: left out, the screen shows it as missing
    if not added:
        s.discard(ctx, sid)
        raise Conflict(msg("customer.nothing_in_stock"), code="nothing_in_stock")
    return sid


def mark_refilled(db: Database, sale_id: str) -> None:
    """Called when a sale completes: items of the customer's monthly list restart their count."""
    s = db.one("SELECT customer_id, completed_at FROM sales WHERE id=?", (sale_id,))
    if not s or not s["customer_id"]:
        return
    db.execute("UPDATE customer_refills SET last_at=? WHERE customer_id=? AND item_id IN"
               " (SELECT item_id FROM sale_lines WHERE sale_id=?)", (s["completed_at"], s["customer_id"], sale_id))


REMINDER_TEXT = "أهلًا {name}، {when}. هل تحب أن نجهّزه لك؟ راسلنا هنا ونوصله إليك."


def whatsapp_reminder(db: Database, ctx: Context, cid: str, today: date | None = None) -> dict:
    """A free wa.me click-to-chat link (opens WhatsApp on this device with the text ready; the
    person presses send). No API, no subscription. The text never names the medicine: it leaves
    this program through WhatsApp."""
    from urllib.parse import quote
    ctx.require("customers.manage")
    p = profile(db, ctx, cid, today)
    if not p["whatsapp_ok"]:
        raise Conflict(msg("customer.whatsapp_opt_out"))
    if not p["wa"]:
        raise ValidationFailed(msg("customer.whatsapp_no_phone"))
    from ..printing import settings as ps
    org = db.one("SELECT name FROM organizations WHERE id=?", (ctx.org_id,))
    pharmacy = ps.get(db, ctx.org_id).get("title") or (org["name"] if org else "الصيدلية")
    due = min((r["due"] for r in p["refills"]), default=None)
    today = today or local_today()
    base = f"موعد طلبك الشهري من {pharmacy}"
    when = (f"اليوم {base}" if due == today.isoformat() else f"{base} مرّ" if due and due < today.isoformat()
            else f"{base} يوم {day_read(due)}" if due else f"{base} اقترب")
    text = REMINDER_TEXT.format(name=p["name"].strip(), when=when)
    with db.transaction():
        db.execute("UPDATE customers SET reminded_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=?", (cid,))
        audit.record(db, ctx, "customer.whatsapp_reminder", "customer", cid)
    return {"url": f"https://wa.me/{p['wa'][0]}?text={quote(text)}", "text": text, "phone": p["wa"][0]}


def usual_items(db: Database, ctx: Context, cid: str, months: int = 6, today: date | None = None) -> list[dict]:
    """U3-6 «أدوية العميل»: what this customer bought in the last `months` months (completed sales, net of what he
    returned), most often first, with his usual quantity (the last one), the stock now and, for his monthly list,
    the refill date. The sale screen adds one with a click."""
    ctx.require("customers.manage")
    if not db.one("SELECT 1 FROM customers WHERE id=? AND org_id=?", (cid, ctx.org_id)):
        raise NotFound(msg("sale.customer_not_found"))
    today = today or local_today()
    since = local_day_bounds(today - timedelta(days=31 * months))[0]
    rows = db.all(
        "SELECT l.item_id, i.name_en, i.name_ar, i.pack_size, i.base_unit_name, i.is_service, count(DISTINCT s.id) times,"
        " max(s.completed_at) last_at,"
        # the last purchase that he kept something of: all its lines of this item, net of returns (Codex P2 on #419)
        " (SELECT sum(a3.qty_base - a3.returned_qty) FROM sale_lines l3 JOIN sale_allocations a3 ON a3.sale_line_id=l3.id"
        "   WHERE l3.item_id=l.item_id AND l3.sale_id=(SELECT s2.id FROM sales s2 JOIN sale_lines l2 ON l2.sale_id=s2.id"
        "     WHERE s2.org_id=s.org_id AND s2.customer_id=s.customer_id AND s2.status='completed' AND l2.item_id=l.item_id"
        "     AND s2.completed_at>=?"
        "     AND (SELECT coalesce(sum(a2.qty_base - a2.returned_qty),0) FROM sale_allocations a2 WHERE a2.sale_line_id=l2.id) > 0"
        "     ORDER BY s2.completed_at DESC LIMIT 1)) last_qty,"
        " coalesce((SELECT sum(b.qty) FROM stock_balances b WHERE b.item_id=l.item_id AND b.org_id=s.org_id"
        "   AND b.branch_id=?),0) stock"
        " FROM sale_lines l JOIN sales s ON s.id=l.sale_id AND s.org_id=l.org_id JOIN items i ON i.id=l.item_id"
        " WHERE s.org_id=? AND s.customer_id=? AND s.status='completed' AND s.completed_at>=? AND i.status='active'"
        + ("" if ctx.can("items.hidden") else " AND coalesce(i.hidden,0)=0") +     # Codex P2 on #419: as search
        " AND (SELECT coalesce(sum(a.qty_base - a.returned_qty),0) FROM sale_allocations a WHERE a.sale_line_id=l.id) > 0"
        " GROUP BY l.item_id ORDER BY times DESC, last_at DESC LIMIT 30", (since, ctx.branch_id, ctx.org_id, cid, since))
    refills = {r["item_id"]: r for r in profile(db, ctx, cid, today)["refills"]}
    out = []
    from .service import Sales
    sales = Sales(db, today)                          # expiry on the same day as the window (review of #419)
    for r in rows:
        d = dict(r)
        if not d["is_service"] and ctx.branch_id:      # what the sale path can really sell: no expired, recalled
            d["stock"] = sales._held(ctx, ctx.branch_id, d["item_id"])[0]      # or hospital lots (Codex P2 on #419)
        rf = refills.get(d["item_id"])
        d["refill_due"], d["refill_days_left"] = (rf["due"], rf["days_left"]) if rf else (None, None)
        # some stock but less than his usual: the button stays on and adds what is there (review of #419)
        want = d["last_qty"] or 1
        d["in_stock"] = bool(d["is_service"]) or d["stock"] > 0
        d["add_qty"] = want if d["is_service"] else max(0, min(want, d["stock"]))
        out.append(d)
    return out
