"""U4-2: the purchases tool («أداة المشتريات»), rebuilt on demand.monthly() and the owner's weekly-order rules.

Read-only for money and stock: it never orders, never sends anything and never changes a price. The only things
it stores are the order tracking (one JSON value in org_settings, key 'purchase_orders': no database change, so it
ships through «تحديث») and the supplier's own name for an item (item_aliases with the supplier's key, the same
table invoice matching reads, so a remembered name also matches that supplier's next invoice).

Rules (owner's playbook, the 12 COMPLETE months before this one; the current month is partial and would pull every
average down):
- regular      = sold in >= 6 of the 12 months and in >= 2 of the last 3;
- semi-regular = sold in 4 or 5 of the 12;
- irregular    = anything else that sold; dead = no sale in 12 months.
- in the list by default: (regular or semi-regular, AND sold in the last 3 months) and short for the longest
  column (a month), OR marked short (the shortage book / a customer asked), whatever its class.
- monthly average = max(average of the last 3 months, average of the last 6), base units;
- quantity for D days = ceil(avg x D / 30 - stock - arrived not entered - on order), in whole packs;
  stock = non-expired on hand (negative counts as 0); arrived not entered = draft purchase invoices + order lines
  marked arrived whose invoice is not entered yet; on order = order lines marked sent (for SENT_DAYS days; an
  older one is listed under ask-about instead). An order line is cleared by any supplier's invoice for the item,
  its own supplier's first.
- medicines only (coalesce(is_drug, 1) = 1) unless supplies are asked for; a shortage-book item always shows.
Discounts: each active supplier's latest purchase in the last year, across the program and the E-Stock archive.
The program wins on the same invoice day. Free units and the net price (including fixed margins) determine
the real discount. A tax the invoice adds on top of the net price is paid too: suppliers are ranked, and the order is
priced, by what a box costs with it ("paid_bp"; N2, review 15/12/2026: 80.00 and 14% on top is dearer than 88.00 with
none), while "discount_bp" stays the supplier's own discount. A tax written once at the foot of an invoice names no
item and is not in it. The archive's quotes have theirs when its own invoices say it is on top (_archive_tax_on_top). Unmapped archive suppliers are visible but cannot receive an order.
Discounts are the owner's to see (costs.read), as on the smart order (#402).
The plausibility line (N1, review 15/12/2026) is the owner's switch, off until he turns it on (new purchase behaviour
ships off, OWNER_RULES §6). When on, a real discount above the ceiling (60% unless he sets another) or a net price of
0 never ranks: the quote stays on the screen, is never the best supplier nor «أرخص» on the order cost, and the row
says «خصم غير منطقي — راجع» with its invoice and date (check_discounts). Each quote is judged on its own, never
against the other suppliers: a box bought at the list price or a real bonus deal is no slip (independent reviews of
#841). Always, switch or not: an archive line paid 0 or less is skipped like a quantity of 0, and an archive line
saved without its list price has no discount (N9: never today's price).
The whole-box rule (owner's note: «بعض الأصناف لو في منها رصيد شريط لو شريطين بنحتاج نوفر كمان علبة عشان أحياناً بعض
العملاء بيطلبوا علبة») is the owner's switch too, off until he turns it on (keep_box): an item with strips left and no
whole box here or coming gets one box, even when the strips cover the period. See _open_box for which items.
What ran out and stopped selling (the owner's switch, off until he turns it on) comes as a list of its own beside the
rows, "sold_out": see sold_out.py. Off, nothing of it is in the answer.
"""
from __future__ import annotations

import io
import json
import threading
import time
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, localcontext
from fractions import Fraction
from heapq import merge
from math import floor

from ..core import audit
from ..core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from ..core.messages import day_read, msg
from ..core.permissions import Context
from ..db import Database, new_id
from .smart_order import (EXPENSIVE_DEFAULT, HISTORY_DAYS, LATEST_PURCHASE_FIRST, PURCHASE_DAY_SQL, _official_bp,
                          real_discount_bp)
from ..core.clock import local_day_text, local_today

PERIODS = (7, 14, 30)
PERIOD_DEFAULT = 7
SENT_DAYS = 14                 # a sent line nobody marked counts as on order this long, then it is "old"
SAME_ORDER_SECONDS = 120       # the same order again this soon is a double press, not a second order
KEEP_DAYS = 120                # tracked orders older than this are dropped from the stored list
MAX_ORDERS = 300
MAX_LINES = 500
MAX_PACKS = 100000
KEY = "purchase_orders"
LINE_STATUS = ("sent", "arrived", "partial", "na")
CLASS_AR = {"regular": "منتظم", "semi": "شبه منتظم", "irregular": "متقطع", "dead": "راكد"}
# N1 (review 15/12/2026): the plausibility line. The owner's switch and its ceiling are one value in org_settings
# ({"enabled": bool, "bp": int}, no database change), off until he turns it on; the zero price is fixed.
DISCOUNT_CEILING_KEY = "purchase_discount_ceiling"
DISCOUNT_CEILING_DEFAULT = 6000          # 60%: a real discount above it is a slip to check, not the best price
DISCOUNT_CEILING_MIN, DISCOUNT_CEILING_MAX = 100, 10000
IMPLAUSIBLE_AR = "خصم غير منطقي — راجع"


# ------------------------------------------------------------------ the rules (pure)
def classify(units: list[int]) -> str:
    """units: the 12 complete months, oldest first."""
    n12 = sum(1 for u in units if u > 0)
    n3 = sum(1 for u in units[-3:] if u > 0)
    if n12 >= 6 and n3 >= 2:
        return "regular"
    if 4 <= n12 <= 5:
        return "semi"
    return "irregular" if n12 else "dead"


def monthly_avg(units: list[int]) -> Fraction:
    return Fraction(max(2 * sum(units[-3:]), sum(units[-6:])), 6)


def packs_for(avg, days: int, *, stock: int, arrived: int, on_order: int, pack: int) -> int:
    avg = avg if isinstance(avg, Fraction) else Fraction(avg)
    cover = max(int(stock), 0) + int(arrived) + int(on_order)
    denominator = 30 * avg.denominator
    need = avg.numerator * days - cover * denominator
    return max(0, -(-need // (denominator * max(int(pack), 1))))


# ------------------------------------------------------------------ stored orders
def _now(now) -> str:
    if isinstance(now, datetime):
        dt = now
    elif isinstance(now, date):
        dt = datetime(now.year, now.month, now.day, 12, 0, tzinfo=timezone.utc)
    else:
        dt = datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _load(db: Database, org_id: str) -> list[dict]:
    r = db.one("SELECT value FROM org_settings WHERE org_id=? AND key=?", (org_id, KEY))
    try:
        v = json.loads(r["value"]) if r else []
    except (TypeError, ValueError):
        v = []
    return v if isinstance(v, list) else []


def _save(db: Database, org_id: str, orders: list[dict], now: str) -> None:
    cut = (datetime.fromisoformat(now.replace("Z", "+00:00")) - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%dT%H:%M:%S")
    orders = [o for o in orders if str(o.get("created_at", "")) >= cut]
    kept, per = [], {}
    for o in reversed(orders):                 # newest first: the cap is per branch, never one branch for another
        b = o.get("branch_id")
        per[b] = per.get(b, 0) + 1
        if per[b] <= MAX_ORDERS:
            kept.append(o)
    orders = list(reversed(kept))
    db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?,?,?) ON CONFLICT(org_id, key)"
               " DO UPDATE SET value=excluded.value", (org_id, KEY, json.dumps(orders, ensure_ascii=False)))


def _packs(v) -> int:
    from ..core.numbers import whole_number
    try:
        n = whole_number(v)
    except (TypeError, ValueError):
        raise ValidationFailed("الكمية لازم رقم صحيح (علب)")
    if not 1 <= n <= MAX_PACKS:
        raise ValidationFailed("الكمية لازم من 1 لـ 100000 علبة")
    return n


def create_order(db: Database, ctx: Context, *, supplier_id: str, lines: list, now=None) -> dict:
    """The owner sent this order himself (the program never sends): it is tracked from now."""
    ctx.require("purchases.create")
    if not isinstance(lines, list) or not lines or len(lines) > MAX_LINES:
        raise ValidationFailed("الطلبية فاضية أو كبيرة")
    sup = db.one("SELECT id, name FROM suppliers WHERE id=? AND org_id=?", (str(supplier_id or ""), ctx.org_id))
    if not sup:
        raise NotFound("المورد غير موجود")
    at = _now(now)
    out, seen = [], set()
    for ln in lines:
        if not isinstance(ln, dict):
            raise ValidationFailed("بيانات الطلبية غير صحيحة")
        iid = str(ln.get("item_id") or "")
        if iid in seen:
            raise ValidationFailed("الصنف مكرر في الطلبية")
        seen.add(iid)
        packs = _packs(ln.get("packs"))
        it = db.one("SELECT id, coalesce(name_en, name_ar) n FROM items WHERE id=? AND org_id=?", (iid, ctx.org_id))
        if not it:
            raise NotFound("الصنف غير موجود")
        out.append({"item_id": iid, "label": it["n"], "packs": packs, "status": "sent", "got": 0, "at": None})
    order = {"id": new_id(), "supplier_id": sup["id"], "supplier": sup["name"], "branch_id": ctx.branch_id,
             "created_at": at, "created_by": ctx.user_id, "lines": out}
    with db.transaction():
        orders = _load(db, ctx.org_id)
        same = _same_order(orders, order)
        if same is not None:
            shaped = {**_shape(same), "already_recorded": True}
        else:
            orders.append(order)
            _save(db, ctx.org_id, orders, at)
            audit.record(db, ctx, "purchase_order.create", "purchase_order", order["id"],
                         after={"supplier_id": sup["id"], "lines": [(x["item_id"], x["packs"]) for x in out]})
            shaped = _shape(order)
    hidden = _hidden_of(db, ctx, [x["item_id"] for x in shaped.get("lines", [])])     # review M-040 on #779
    return {**shaped, "lines": _masked(shaped.get("lines", []), hidden)} if hidden else shaped


def _same_order(orders: list[dict], new: dict) -> dict | None:
    """The same order (branch, supplier, items and packs) recorded within SAME_ORDER_SECONDS and still all sent:
    two quick presses without the screen's request key record it once (review c-purchasing 9)."""
    t = datetime.fromisoformat(new["created_at"].replace("Z", "+00:00"))
    want = sorted((x["item_id"], x["packs"]) for x in new["lines"])
    for o in reversed(orders):
        try:
            age = (t - datetime.fromisoformat(str(o.get("created_at", "")).replace("Z", "+00:00"))).total_seconds()
        except ValueError:
            continue
        if (0 <= age <= SAME_ORDER_SECONDS and o.get("branch_id") == new["branch_id"]
                and o.get("supplier_id") == new["supplier_id"]
                and all(ln.get("status") == "sent" for ln in o.get("lines", []))
                and sorted((ln.get("item_id"), ln.get("packs")) for ln in o.get("lines", [])) == want):
            return o
    return None


def set_line(db: Database, ctx: Context, order_id: str, item_id: str, *, status: str, got=None, now=None) -> dict:
    """sent / arrived (all of it) / partial (got packs of it) / na (the supplier did not have it)."""
    ctx.require("purchases.create")
    if status not in LINE_STATUS:
        raise ValidationFailed("حالة غير صحيحة")
    at = _now(now)
    with db.transaction():
        orders = _load(db, ctx.org_id)
        o = next((x for x in orders if x.get("id") == order_id and x.get("branch_id") == ctx.branch_id), None)
        ln = next((x for x in (o or {}).get("lines", []) if x.get("item_id") == item_id), None)
        if not ln:
            raise NotFound("الطلبية أو الصنف غير موجود")
        before = {"status": ln["status"], "got": ln.get("got", 0)}
        if status == "partial":
            g = _packs(got)
            if g >= int(ln["packs"]):
                raise ValidationFailed("الجزئي لازم أقل من المطلوب؛ لو وصل كله اختار «وصل»")
            ln["got"] = g
        else:
            ln["got"] = int(ln["packs"]) if status == "arrived" else 0
        ln["status"], ln["at"] = status, (at if status in ("arrived", "partial") else None)
        if status in ("sent", "na"):
            ln.pop("receipts", None)               # a reset line carries no deliveries any more
            ln.pop("receipt_keys", None)           # ...and no keys standing for them, so a new delivery counts again
            ln.pop("last_key", None)
        _save(db, ctx.org_id, orders, at)
        audit.record(db, ctx, "purchase_order.line", "purchase_order", order_id, before=before,
                     after={"item_id": item_id, "status": status, "got": ln["got"]})
    return _shape_for(db, ctx, o)


def _receipt_keys(ln: dict) -> list:
    """The keys of the deliveries already recorded on this line. A line written before the keys were kept as a list
    carries only its last one (Codex P2 on #625: keeping just the last key let a late retry of an older delivery
    through and recorded it twice: 3 + 3 of 10 came out 9)."""
    keys = ln.get("receipt_keys")
    keys = list(keys) if isinstance(keys, list) else []
    last = ln.get("last_key")
    if last is not None and last not in keys:
        keys.append(last)
    return keys


def add_receipt(db: Database, ctx: Context, order_id: str, item_id: str, *, packs, key=None, now=None) -> dict:
    """الوارد: one delivery recorded on a line — how many boxes came and when. Two deliveries add up, the line
    becomes «وصل» when the whole quantity is in, and more than was ordered is refused instead of swallowed.
    A record only: stock still moves through the approved purchase invoice (night 05/12, P4)."""
    ctx.require("purchases.create")
    n = _packs(packs)
    at = _now(now)
    with db.transaction():
        orders = _load(db, ctx.org_id)
        o = next((x for x in orders if x.get("id") == order_id and x.get("branch_id") == ctx.branch_id), None)
        ln = next((x for x in (o or {}).get("lines", []) if x.get("item_id") == item_id), None)
        if not ln:
            raise NotFound("الطلبية أو الصنف غير موجود")
        if key and key in _receipt_keys(ln):
            return _shape_for(db, ctx, o)                       # the same submit twice is one delivery, not two
        if ln.get("status") == "na":
            raise ValidationFailed("السطر ده متعلم «مش موجود عنده»؛ رجّعه «اتبعتت» الأول")
        want, got = int(ln.get("packs") or 0), int(ln.get("got") or 0)
        if got + n > want:
            raise ValidationFailed(f"الواصل أكبر من المطلوب: الباقي {want - got} علبة بس")
        receipts = ln.get("receipts") if isinstance(ln.get("receipts"), list) else []
        receipts.append({"at": at, "packs": n, "by": ctx.user_id})
        ln["receipts"] = receipts
        if key:
            ln["receipt_keys"] = _receipt_keys(ln) + [key]
            ln["last_key"] = key                   # kept as well: a build without the list still sees the last key
        ln["got"] = got + n
        ln["status"] = "arrived" if ln["got"] >= want else "partial"
        ln["at"] = at
        _save(db, ctx.org_id, orders, at)
        audit.record(db, ctx, "purchase_order.receipt", "purchase_order", order_id,
                     before={"got": got, "status": "sent" if not got else "partial"},
                     after={"item_id": item_id, "packs": n, "got": ln["got"], "status": ln["status"]})
    return _shape_for(db, ctx, o)


def _status(o: dict) -> str:
    st = {ln["status"] for ln in o.get("lines", [])}
    if st == {"sent"}:
        return "sent"
    if st <= {"arrived"}:
        return "arrived"
    if st & {"sent", "partial"}:
        return "partial"                # a partial line stays open: a later delivery can still be ticked (Codex P2)
    return "done"


def _shape(o: dict) -> dict:
    """received = what the deliveries brought so far; missing = what the supplier still owes (a line he did not
    have is not owed)."""
    lines = o.get("lines", [])
    received = sum(int(ln.get("got") or 0) for ln in lines)
    missing = sum(max(int(ln.get("packs") or 0) - int(ln.get("got") or 0), 0)
                  for ln in lines if ln.get("status") != "na")
    return {**o, "status": _status(o), "received": received, "missing": missing}


def _shape_for(db: Database, ctx: Context, o: dict) -> dict:
    """_shape(), with a hidden item's name masked for who may not see it (review M-040 on #779)."""
    shaped = _shape(o)
    hidden = _hidden_of(db, ctx, [ln.get("item_id") for ln in shaped.get("lines", []) if isinstance(ln, dict)])
    return {**shaped, "lines": _masked(shaped.get("lines", []), hidden)} if hidden else shaped


def list_orders(db: Database, ctx: Context) -> list[dict]:
    ctx.require("purchases.read")
    mine = [_shape(o) for o in reversed(_load(db, ctx.org_id)) if o.get("branch_id") == ctx.branch_id]
    hidden = _hidden_of(db, ctx, [ln.get("item_id") for o in mine for ln in o.get("lines", []) if isinstance(ln, dict)])
    return [{**o, "lines": _masked(o.get("lines", []), hidden)} for o in mine] if hidden else mine


def _invoiced(db: Database, ctx: Context, since: str) -> tuple[dict[str, str], dict[str, list]]:
    """({item: the latest time any supplier's invoice (draft or approved) with it was created},
        {item: [[created_at, packs paid + free, supplier], ...] oldest first}) for invoices since `since`."""
    latest, per = {}, {}
    for r in db.all("SELECT p.supplier_id s, l.item_id i, p.created_at t, coalesce(l.qty,0) + coalesce(l.bonus_qty,0) n"
                    " FROM purchase_invoices p JOIN purchase_invoice_lines l ON l.invoice_id=p.id WHERE p.org_id=?"
                    " AND p.branch_id=? AND p.status IN ('draft','approved') AND p.created_at>=? AND l.item_id IS NOT NULL"
                    " ORDER BY p.created_at, l.line_no", (ctx.org_id, ctx.branch_id, since)):
        if r["t"] > latest.get(r["i"], ""):
            latest[r["i"]] = r["t"]
        per.setdefault(r["i"], []).append([r["t"], max(int(r["n"]), 0), r["s"]])
    return latest, per


def _covered(invoices: list, since: str, need: int, supplier=None) -> int:
    """Packs of `need` that invoices entered since `since` cover, oldest invoice first; what they cover is used up,
    so one invoice never clears two orders (Codex P2). With `supplier`, only that supplier's invoices."""
    got = 0
    for cell in invoices:
        if got >= need:
            break
        if cell[0] >= since and cell[1] > 0 and (supplier is None or cell[2] == supplier):
            take = min(cell[1], need - got)
            cell[1] -= take
            got += take
    return got


def _tracked(db: Database, ctx: Context, today: date, pack: dict) -> tuple[dict, dict, list]:
    """({item: on order units}, {item: arrived-not-entered units}, [ask-about lines])."""
    keep = _now(today - timedelta(days=KEEP_DAYS))
    orders = [o for o in _load(db, ctx.org_id) if o.get("branch_id") == ctx.branch_id
              and str(o.get("created_at", "")) >= keep]          # past retention: never counted, write or not (Codex P2)
    if not orders:
        return {}, {}, []
    orders.sort(key=lambda o: str(o["created_at"]))            # the oldest order takes an invoice first
    latest, per = _invoiced(db, ctx, orders[0]["created_at"])
    old = _now(today - timedelta(days=SENT_DAYS))
    # What each line waits for an invoice for: a sent line all its packs, an arrived / partial line what came.
    todo = []
    for o in orders:
        for ln in o.get("lines", []):
            if pack.get(ln["item_id"]) is None:
                continue
            need = int(ln["packs"]) if ln["status"] == "sent" else \
                int(ln.get("got") or 0) if ln["status"] in ("arrived", "partial") else 0
            todo.append([o, ln, need, 0])
    # Coverage is by item (review c-purchasing 10): the supplier's own invoices first, then what is left of any
    # other supplier's invoice for the item (ordered from one, delivered on another's invoice). Oldest line first,
    # and an invoice's packs are used up, so one invoice never clears two lines.
    for same in (True, False):
        for t in todo:
            o, ln, need, got = t
            if got < need:
                t[3] += _covered(per.get(ln["item_id"], []), o["created_at"], need - got,
                                 o["supplier_id"] if same else None)
    on_order, arrived, ask = {}, {}, []
    for o, ln, need, got in todo:
        iid, p = ln["item_id"], pack[ln["item_id"]]
        left = need - got
        if ln["status"] == "sent":
            if left > 0 and o["created_at"] >= old:
                on_order[iid] = on_order.get(iid, 0) + left * p
            elif left > 0:
                # nobody marked it for two weeks: no longer counted as coming, so it is shown (review c-purchasing 11)
                ask.append({"item_id": iid, "label": ln.get("label"), "supplier": o.get("supplier"),
                            "missing_packs": left, "why": "old_sent", "since": local_day_text(o["created_at"])})
        elif ln["status"] in ("arrived", "partial"):
            # what came is counted until its invoice is entered (before or after the line was ticked)
            if left > 0:
                arrived[iid] = arrived.get(iid, 0) + left * p
            if latest.get(iid, "") >= (ln.get("at") or o["created_at"]):
                continue                    # bought since (here or elsewhere): nothing left to ask about
            if ln["status"] == "partial":
                ask.append({"item_id": iid, "label": ln.get("label"), "supplier": o.get("supplier"),
                            "missing_packs": int(ln["packs"]) - int(ln.get("got") or 0), "why": "partial"})
        elif ln["status"] == "na":
            if latest.get(iid, "") >= o["created_at"]:
                continue                    # bought elsewhere since
            ask.append({"item_id": iid, "label": ln.get("label"), "supplier": o.get("supplier"),
                        "missing_packs": int(ln["packs"]), "why": "na"})
    return on_order, arrived, ask


def still_coming(db: Database, ctx: Context, item_id: str, today: date) -> int:
    """Packs of one item that the open orders still wait for. What an invoice entered since the order covers has
    arrived, whether anybody ticked the line or not, and a line ticked as partly arrived waits for the rest of it
    (Codex on 919). The same orders, the same coverage and the same two weeks as `_tracked`."""
    keep, recent = _now(today - timedelta(days=KEEP_DAYS)), _now(today - timedelta(days=SENT_DAYS))
    lines = sorted(((str(o["created_at"]), o, ln) for o in _load(db, ctx.org_id) for ln in o.get("lines", [])
                    if o.get("branch_id") == ctx.branch_id and str(o.get("created_at", "")) >= keep
                    and ln["item_id"] == item_id and ln["status"] != "na"), key=lambda x: x[0])
    if not lines:
        return 0
    invoices, covered = _invoiced(db, ctx, lines[0][0])[1].get(item_id, []), [0] * len(lines)
    for same in (True, False):                       # the supplier's own invoices first, then anybody's
        for n, (since, o, ln) in enumerate(lines):
            covered[n] += _covered(invoices, since, int(ln["packs"]) - covered[n], o["supplier_id"] if same else None)
    return sum(max(0, int(ln["packs"]) - max(int(ln.get("got") or 0), got)) for (since, _, ln), got in zip(lines, covered)
               if ln["status"] == "partial" or ln["status"] == "sent" and since >= recent)


# ------------------------------------------------------------------ the plausibility line (N1, review 15/12/2026)
def ceiling_setting(db: Database, org_id: str) -> dict:
    """The owner's switch for the plausibility line and its ceiling in basis points: {"enabled": bool, "bp": int}.
    Off, 60%, until he sets it; a missing or damaged value reads as off, and a damaged ceiling as 60%."""
    out = {"enabled": False, "bp": DISCOUNT_CEILING_DEFAULT}
    r = db.one("SELECT value FROM org_settings WHERE org_id=? AND key=?", (org_id, DISCOUNT_CEILING_KEY))
    try:
        v = json.loads(r["value"]) if r else {}
    except (TypeError, ValueError):
        return out
    if not isinstance(v, dict):
        return out
    bp = v.get("bp")
    if isinstance(bp, int) and not isinstance(bp, bool) and DISCOUNT_CEILING_MIN <= bp <= DISCOUNT_CEILING_MAX:
        out["bp"] = bp
    out["enabled"] = v.get("enabled") is True
    return out


def discount_ceiling(db: Database, org_id: str) -> int | None:
    """The ceiling the plan and the order cost judge with, or None while the owner's switch is off."""
    s = ceiling_setting(db, org_id)
    return s["bp"] if s["enabled"] else None


def set_discount_ceiling(db: Database, ctx: Context, *, enabled, bp=None) -> dict:
    """The owner turns the plausibility line on or off and may set its ceiling (basis points, 6000 = 60%; None keeps
    the one stored), with its audit record. The plan and the order cost read it on their next call."""
    ctx.require("settings.manage")
    if not ctx.is_owner:
        raise Forbidden("تشغيل فحص الخصم غير المنطقي وإيقافه للمالك فقط", code="owner_only")
    if not isinstance(enabled, bool):
        raise ValidationFailed("اختر تشغيل الفحص أو إيقافه", code="switch_invalid")
    n = None
    if bp is not None:
        from ..core.numbers import whole_number
        try:
            n = whole_number(bp)
        except (TypeError, ValueError):
            raise ValidationFailed("يجب أن يكون سقف الخصم رقمًا صحيحًا") from None
        if not DISCOUNT_CEILING_MIN <= n <= DISCOUNT_CEILING_MAX:
            raise ValidationFailed("يجب أن يكون سقف الخصم بين 1% و100%")
    with db.transaction():
        before = ceiling_setting(db, ctx.org_id)
        after = {"enabled": enabled, "bp": before["bp"] if n is None else n}
        db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?,?,?) ON CONFLICT(org_id, key)"
                   " DO UPDATE SET value=excluded.value", (ctx.org_id, DISCOUNT_CEILING_KEY, json.dumps(after)))
        audit.record(db, ctx, "settings.purchase_discount_ceiling", "organization", ctx.org_id,
                     before=before, after=after)
    return after


# ------------------------------------------------------------------ the whole-box rule (owner's note, item 123)
KEEP_BOX_KEY = "purchase_keep_box"       # {"enabled": bool, "items": {item_id: bool}} in org_settings, no database change


def keep_box_setting(db: Database, org_id: str) -> dict:
    """The owner's switch and his own answers per item (true = always, false = never). A damaged value reads as off."""
    v = _setting(db, org_id, KEEP_BOX_KEY, {})
    items = v.get("items") if isinstance(v.get("items"), dict) else {}
    return {"enabled": v.get("enabled") is True, "items": {k: x for k, x in items.items() if isinstance(x, bool)}}


def set_keep_box(db: Database, ctx: Context, *, enabled) -> dict:
    ctx.require("settings.manage")
    if not ctx.is_owner:
        raise Forbidden(msg("keepbox.owner_only"), code="owner_only")
    if not isinstance(enabled, bool):
        raise ValidationFailed(msg("keepbox.choice_invalid"), code="switch_invalid")
    with db.transaction():
        s = keep_box_setting(db, ctx.org_id)
        _put_setting(db, ctx.org_id, KEEP_BOX_KEY, {**s, "enabled": enabled})
        audit.record(db, ctx, "settings.purchase_keep_box", "organization", ctx.org_id,
                     before={"enabled": s["enabled"]}, after={"enabled": enabled})
    return {"enabled": enabled}


def set_keep_box_item(db: Database, ctx: Context, item_id, keep) -> dict:
    """One item's own answer: true = always keep a whole box, false = never, None = back to the general rule."""
    ctx.require("purchases.approve")
    if keep is not None and not isinstance(keep, bool):
        raise ValidationFailed(msg("keepbox.choice_invalid"))
    iid = str(item_id or "")
    if (not db.one("SELECT 1 FROM items WHERE id=? AND org_id=? AND status='active'", (iid, ctx.org_id))
            or _hidden_of(db, ctx, [iid])):
        raise NotFound(msg("purchase.item_missing"))
    with db.transaction():
        s = keep_box_setting(db, ctx.org_id)
        before = s["items"].pop(iid, None)
        if keep is not None:
            s["items"][iid] = keep
        _put_setting(db, ctx.org_id, KEEP_BOX_KEY, s)
        audit.record(db, ctx, "purchase_plan.keep_box", "item", iid, before={"keep": before}, after={"keep": keep})
    return {"item_id": iid, "keep_box": keep}


def _open_box(rule: dict, item, *, pack: int, on_hand: int, coming: int, steady: bool, dear: bool) -> bool:
    """Strips left, no whole box here and none coming. An item the owner answered for follows his answer; the general
    rule takes the items that sell steadily, and never an expensive or a fridge item: he is asked about those."""
    if not rule["enabled"] or pack <= 1 or not 0 < on_hand < pack or on_hand + coming >= pack:
        return False
    own = rule["items"].get(item["id"])
    return own if own is not None else steady and not dear and item["mark"] != "fridge"


def _implied_bp(rec: dict, price_today) -> int | None:
    """For a quote without a discount (no list price on its line): the discount its delivered box price would be
    against today's public price of the item. Only to judge plausibility: never shown, never ranked (N9)."""
    if not price_today or int(price_today) <= 0:
        return None
    p = _unit_price(rec)
    return None if p is None else 10000 - _half_up(p["exact"] * 10000 / int(price_today))


def _doubt(rec: dict, ceiling: int | None, price_today=None) -> str | None:
    """What is wrong with one purchase's price on its own: paid 0, a real discount above the ceiling, or, on a line
    without a list price, a price that would be above the ceiling against today's public price. Nothing while the
    owner's switch is off (ceiling None)."""
    if ceiling is None:
        return None
    net, bp = rec.get("unit_net_price"), rec.get("discount_bp")
    if net is not None and int(net) <= 0:
        return "zero_price"
    if bp is not None:
        return "ceiling" if int(bp) > ceiling else None
    implied = _implied_bp(rec, price_today)
    return "price" if implied is not None and implied > ceiling else None


def _judge(quotes: list[dict], ceiling: int, price_today=None) -> None:
    """Marks in place each supplier's latest purchase of one item (`quotes`) whose price cannot be right:
    "zero_price", "ceiling" or "price" (see _doubt; `price_today` is the item's public price now). Each quote is
    judged on its own, never against the other suppliers: a box bought at the list price or a real bonus deal is no
    slip (independent reviews of #841). A marked quote stays on the screen but is never the best supplier and never
    «أرخص». The plan and the order cost judge the same way."""
    for q in quotes:
        q["implausible"] = _doubt(q, ceiling, price_today)


def _pct(bp) -> str:
    """Basis points the way the screen writes a discount (12.50%), from integers only."""
    bp = int(bp)
    sign, bp = ("-" if bp < 0 else ""), abs(bp)
    return f"{sign}{bp // 100}.{bp % 100:02d}%"


def _egp(v) -> str:
    """Piasters the way the screen writes money (12.50), from integers only."""
    v = int(v)
    sign, v = ("-" if v < 0 else ""), abs(v)
    return f"{sign}{v // 100}.{v % 100:02d}"


def _odd_text(rec: dict, ceiling: int, price_today=None) -> str:
    """The line the owner reads, in simplified fus-ha (docs/GLOSSARY.md): which supplier's price is wrong and why, on
    which invoice, of which day."""
    why, bp = rec.get("implausible"), rec.get("discount_bp")
    if why == "price":                       # no discount is made up for it: its own price and today's
        what = (f"السعر الصافي {_egp(rec['unit_net_price'])} ج بدون سعر للجمهور، وهو أقل كثيرًا من سعر الجمهور"
                f" اليوم {_egp(price_today)} ج")
    elif why == "zero_price" or bp is None:
        what = "السعر الصافي صفر"
    else:
        what = f"الخصم {_pct(bp)} أعلى من الحد المسموح {_pct(ceiling)}"
    no = rec.get("invoice_no")
    paper = (f"فاتورة إي ستوك {no}" if rec.get("source") == "estock" else f"فاتورة {no}") if no else "فاتورة بدون رقم"
    day = str(rec.get("date") or "")
    when = f"{day[8:10]}/{day[5:7]}/{day[:4]}" if len(day) >= 10 else (day or "غير معروف")
    return f"{IMPLAUSIBLE_AR}: {rec.get('supplier') or 'مورد'}، {what} ({paper}، التاريخ {when})"


def _paid_bp(line, bp: int | None) -> int | None:
    """The discount left once the line's tax on top is paid; `bp`, the discount before it, on a line without one."""
    public, net, boxes = line["public_price"], line["unit_net_price"], line["qty"] + (line["bonus_qty"] or 0)
    if bp is None or not line["tax"] or not public or public <= 0 or net is None:
        return bp
    return 10000 - _half_up(Fraction((net * line["qty"] + line["tax"]) * 10000, public * boxes))


# ------------------------------------------------------------------ the plan
def _live_purchases(db: Database, ctx: Context, since: str, until: str, sups: dict, item_ids):
    params = {"org": ctx.org_id, "branch": ctx.branch_id, "since": since, "until": until,
              "items": None if item_ids is None else json.dumps(list(item_ids))}
    # Drive the join by invoice and use the line's invoice index, even when there are many lines in the org.
    for r in db.all(f"""
            WITH invoices AS MATERIALIZED (
                SELECT p.id, p.supplier_id, p.approved_at, p.invoice_no, {PURCHASE_DAY_SQL} day
                FROM purchase_invoices p WHERE p.org_id=:org AND p.branch_id=:branch AND p.status='approved'
            )
            SELECT l.item_id, p.supplier_id, p.id inv, p.invoice_no invoice_no, p.day day, p.approved_at approved_at,
                   l.qty, l.bonus_qty, l.public_price, l.discount_bp,
                   CASE WHEN l.tax_included=1 THEN 0 ELSE coalesce(l.tax_amount,0) END tax,
                   l.unit_net_price + l.distributor_margin unit_net_price, l.raw_name, l.match_status, l.match_method
            FROM invoices p CROSS JOIN purchase_invoice_lines l ON l.invoice_id=p.id
            WHERE p.day BETWEEN :since AND :until AND +l.org_id=:org AND l.item_id IS NOT NULL AND l.qty>0
              AND (:items IS NULL OR l.item_id IN (SELECT value FROM json_each(:items)))
            ORDER BY {LATEST_PURCHASE_FIRST}, l.line_no
            """, params):
        sup = sups.get(r["supplier_id"])
        bp = real_discount_bp(r["public_price"], r["unit_net_price"], r["qty"], r["bonus_qty"], r["discount_bp"])
        yield {"item_id": r["item_id"], "supplier_id": r["supplier_id"], "supplier": sup["name"] if sup else None,
               "date": r["day"], "qty": r["qty"], "bonus": r["bonus_qty"] or 0, "public_price": r["public_price"],
               "unit_net_price": r["unit_net_price"], "source": "program", "inv": r["inv"], "raw_name": r["raw_name"],
               "invoice_no": (str(r["invoice_no"]).strip() or None) if r["invoice_no"] is not None else None,
               "active": bool(sup and sup["is_active"]),
               "discount_bp": bp, "tax": r["tax"], "paid_bp": _paid_bp(r, bp),
               "unsure": r["match_status"] == "suggested" or
               (r["match_method"] == "fuzzy" and r["match_status"] != "confirmed")}


# The archive's purchase lines read for one plan, per archive file state (review c-purchasing 3): the query walks
# every purchase line of the archive (about half a million at a real pharmacy, no usable index), and every open of
# the plan screen asked it again. The archive only changes by a new import (a new file time or size).
_ARCH_ROWS: dict = {}
_ARCH_ROWS_MAX = 4
_arch_lock = threading.Lock()


def _archive_rows(path, con, org_id: str, sql: str, params: tuple, make=None):
    """What the archive answers to one question, kept until its file changes: the rows, or what `make` counts from them."""
    st = path.stat()
    key = (str(path), st.st_mtime_ns, st.st_size, org_id, sql, params)
    with _arch_lock:
        hit = _ARCH_ROWS.get(key)
    if hit is not None:
        return hit
    rows = con.execute(sql, params)
    rows = [dict(r) for r in rows] if make is None else make(rows)
    with _arch_lock:
        if len(_ARCH_ROWS) >= _ARCH_ROWS_MAX:
            _ARCH_ROWS.clear()
        _ARCH_ROWS[key] = rows
    return rows


TAX_VOTES, TAX_SHARE = 10, Fraction(9, 10)     # old invoices with a taxed line that must say it, and how many of them must agree
TAX_BILLS = 1000                               # the last ones written are asked: the quotes of the plan are of the last year


def _archive_tax_on_top(a, read) -> bool:
    """Is E-Stock's `tax_price` paid on top of a unit's `buy_price`? Its own invoices answer: the total of one that has a taxed
    line is one of the two sums. Too few that say it, or no agreement: no tax is read from the archive, as before."""
    head, lines = "Purchase_header", "Purchase_details"
    of = a.col(lines, "purchase_id", "l")
    return read(f'SELECT h.rowid inv, {a.col(head, "total_bill", "h")} total, {a.col(lines, "amount", "l")} qty,'
                f' {a.col(lines, "buy_price", "l")} net, {a.col(lines, "tax_price", "l")} tax'
                f' FROM "e_{lines}" l JOIN "e_{head}" h ON {of}={a.col(head, "purchase_id", "h")}'
                f' WHERE {of} IN (SELECT {a.col(lines, "purchase_id", "t")} FROM "e_{lines}" t WHERE CAST({a.col(lines, "tax_price", "t")} AS REAL)>0'
                f' GROUP BY 1 ORDER BY max(t.rowid) DESC LIMIT {TAX_BILLS})', (), _say_on_top)


def _say_on_top(rows) -> bool:
    """The votes of _archive_tax_on_top. The figures are the old program's own text, added and compared exactly: read as binary
    fractions, an invoice that is five piasters from both sums gave a vote (Codex on 956 and 957)."""
    from ..dataimport.estock_history import _dec
    bills: dict = {}
    on_top = without = 0
    with localcontext(prec=100):
        for r in rows:
            bill = bills.setdefault(r["inv"], [_dec(r["total"]), 0, 0])
            qty = _dec(r["qty"]) or 0
            bill[1] += qty * (_dec(r["net"]) or 0)
            bill[2] += qty * (_dec(r["tax"]) or 0)
        for total, net, tax in bills.values():
            if total and net and tax > 0:
                far = abs(total - net), abs(total - net - tax)
                near = max(Decimal("0.05"), total * Decimal("0.002"))
                if min(far) <= near < max(far):
                    on_top, without = on_top + (far[1] < far[0]), without + (far[0] < far[1])
    return on_top + without >= TAX_VOTES and on_top >= TAX_SHARE * (on_top + without)


def _archive_purchases(db: Database, ctx: Context, since: str, until: str, sups: dict, item_ids):
    from ..dataimport import estock_history as eh
    from ..dataimport.estock_db import piasters
    from .demand import _archive_branch_ok, _id

    if not eh.archive_path(db) or not _archive_branch_ok(db, ctx):
        return
    try:
        con = eh._con(db, ctx)
    except NotFound:
        return                         # no archive for this organization
    with closing(con):
        a = eh._Arch(con)
        head, lines = "Purchase_header", "Purchase_details"
        if not (a.has(head) and a.has(lines)):
            return
        items = a.map("items")
        if item_ids is not None:
            items = {eid: iid for eid, iid in items.items() if iid in item_ids}
        if not items:
            return
        suppliers = a.map("suppliers")
        names = {}
        if a.has("Vendor"):
            names = {_id(r["id"]): eh._txt(r["name"]) for r in a.rows(
                f'SELECT {a.col("Vendor", "vendor_id")} id,'
                f" coalesce(nullif(trim({a.col('Vendor', 'vendor_name_ar')}), ''),"
                f" nullif(trim({a.col('Vendor', 'vendor_name_en')}), ''),"
                f' {a.col("Vendor", "vendor_code")}) name FROM "e_Vendor"')}
        # Use the invoice day even when entry into E-Stock took place on a different day.
        entered = a.col(head, "insert_date", "h")
        bill = a.col(head, "bill_date", "h")
        at = f"coalesce(nullif(trim({bill}), ''), {entered})"
        inv = a.col(head, "purchase_id", "h")
        pid = a.col(lines, "product_id", "l")
        # Exported IDs are text. Match the two numeric renderings and ignore padding before reading a quote.
        product_ids = json.dumps([raw for eid in items for raw in (eid, eid + ".0")])
        sql = f"""SELECT {pid} pid, {inv} inv, substr({at},1,10) day, {a.col(head, "vendor_id", "h")} vid,
                         {a.col(head, "bill_number", "h")} bill,
                         {a.col(lines, "amount", "l")} qty, {a.col(lines, "bouns", "l")} bonus,
                         {a.col(lines, "sell_price", "l")} public, {a.col(lines, "buy_price", "l")} net,
                         {a.col(lines, "tax_price", "l")} tax
                  FROM "e_Purchase_details" l JOIN "e_Purchase_header" h
                    ON {a.col(lines, "purchase_id", "l")}={inv}
                  WHERE trim({pid}) IN (SELECT value FROM json_each(?)) AND substr({at},1,10) BETWEEN ? AND ?
                  ORDER BY day DESC, replace({at}, ' ', 'T') DESC, {entered} DESC, {inv} DESC, l.rowid"""
        read = lambda text, params, make=None: _archive_rows(eh.archive_path(db), con, ctx.org_id, text, params, make)   # noqa: E731
        rows = read(sql, (product_ids, since, until))
        taxed = any(r["tax"] and (eh._dec(r["tax"]) or 0) > 0 for r in rows) and _archive_tax_on_top(a, read)
        for r in rows:
            qty, bonus = eh._dec(r["qty"]), eh._dec(r["bonus"]) or 0
            public, net = eh._dec(r["public"]), eh._dec(r["net"])
            # A line paid 0 or less (a gift, a transfer, «مصادر متفرقة») is no purchase price: skipped like a quantity
            # of 0 (N1). A line with no net price at all stays, with no discount, as before.
            if qty is None or qty <= 0 or bonus < 0 or (net is not None and net <= 0):
                continue
            # The discount comes from the exact prices (0.8549 against 1.0000 is 14.51%, not 15.00%). Only the
            # prices shown next to it are rounded to the piaster, and the discount is rounded once, at the end.
            # N9: a line saved without its own list price has no discount. The item's price in E-Stock today is not
            # the price it was bought against (75.00 for a 100.00 box read 50% once the box was 150.00).
            exact_public = public if public is not None and public > 0 else None
            exact_net = net
            public = piasters(exact_public) if exact_public is not None else None
            net = piasters(exact_net) if exact_net is not None else None
            tax = eh._dec(r["tax"]) if taxed else None
            tax = tax if tax is not None and tax > 0 and exact_net is not None else 0
            disc = paid = None
            if public and exact_net is not None:  # a list price under half a piaster has no discount, as before
                boxes = Fraction(qty) / (Fraction(exact_public) * Fraction(qty + bonus))
                disc, paid = (10000 - floor(Fraction(v) * boxes * 10000 + Fraction(1, 2))      # half up, same rule as real_discount_bp
                              for v in (exact_net, exact_net + tax))
            vid = _id(r["vid"])
            sid = suppliers.get(vid)
            sup = sups.get(sid)
            yield {"item_id": items[_id(r["pid"])], "supplier_id": sid if sup else None,
                   "supplier": sup["name"] if sup else names.get(vid), "estock_supplier_id": vid,
                   "date": r["day"], "qty": int(qty) if qty == int(qty) else str(qty),
                   "bonus": int(bonus) if bonus == int(bonus) else str(bonus), "public_price": public,
                   "unit_net_price": net, "source": "estock", "inv": r["inv"], "raw_name": None,
                   # the paper number E-Stock kept, else its own purchase number: both find it in the old invoices
                   "invoice_no": _id(r["bill"]) or _id(r["inv"]) or None,
                   "active": bool(sup and sup["is_active"]), "discount_bp": disc,
                   "tax": _half_up(Fraction(tax) * Fraction(qty) * 100), "paid_bp": paid, "unsure": False}


def _purchases(db: Database, ctx: Context, today: date, sups: dict, item_ids=None) -> tuple[dict, dict]:
    """Latest purchase per item and two distinct invoices per supplier, newest first."""
    if item_ids is not None and not item_ids:
        return {}, {}
    since, until = (today - timedelta(days=HISTORY_DAYS)).isoformat(), today.isoformat()
    live = _live_purchases(db, ctx, since, until, sups, item_ids)
    archive = _archive_purchases(db, ctx, since, until, sups, item_ids)
    last, per = {}, {}
    for rec in merge(live, archive, key=lambda r: (r["date"], r["source"] == "program"), reverse=True):
        iid = rec.pop("item_id")
        last.setdefault(iid, rec)
        sid = rec["supplier_id"]
        if sid is None and rec["source"] == "program":
            continue
        key = ("program", sid) if sid is not None else ("estock", rec["estock_supplier_id"])
        history = per.setdefault(iid, {}).setdefault(key, [])
        if not history or (len(history) == 1 and (history[0]["source"], history[0]["inv"]) !=
                           (rec["source"], rec["inv"])):
            history.append(rec)
    return last, per


def plan(db: Database, ctx: Context, *, today: date | None = None, scope: str = "default", supplies: bool = False,
         expensive_from: int = EXPENSIVE_DEFAULT) -> dict:
    ctx.require("purchases.read")
    if scope not in ("default", "all"):
        raise ValidationFailed("نطاق غير صحيح")
    from . import demand, sold_out
    from .service import Procurement
    clock = [time.perf_counter()]
    tm: dict[str, int] = {}

    def lap(name: str) -> None:                  # where the time goes, in ms (shown in the answer: "timings_ms")
        now = time.perf_counter()
        tm[name] = round((now - clock[0]) * 1000)
        clock[0] = now

    p = Procurement(db, today=today)
    today = p.today
    o = ctx.org_id
    m = demand.monthly(db, ctx, months=13, today=today)
    lap("sales_history")
    months = m["months"][:-1]                           # the 12 complete months
    d = p._all_items(ctx, 1)                            # stock (expired apart) and draft invoices only
    sups = {r["id"]: dict(r) for r in db.all(
        "SELECT id, name, supplier_type, base_discount_local_bp, base_discount_imported_bp, is_active FROM suppliers"
        " WHERE org_id=?", (o,))}
    lap("stock")
    items = db.all("SELECT i.id, i.code, i.name_en, i.name_ar, i.pack_size, i.public_price, i.is_imported, i.shortage_at,"
                   " coalesce(i.is_drug, 1) drug, c.mark FROM items i LEFT JOIN categories c ON c.id=i.category_id"
                   " WHERE i.org_id=? AND i.status='active' AND i.is_service=0"
                   + ("" if ctx.can("items.hidden") else " AND coalesce(i.hidden,0)=0"), (o,))     # review M-040
    pack = {r["id"]: max(int(r["pack_size"] or 1), 1) for r in items}
    sent, arrived_t, ask = _tracked(db, ctx, today, pack)
    stale: dict[str, list] = {}
    for a in ask:
        if a["why"] == "old_sent":
            stale.setdefault(a["item_id"], []).append(a)
    lap("orders")
    see = ctx.can("costs.read")
    rule = keep_box_setting(db, o)
    look, found = sold_out.enabled(db, o), []
    needed, counts = [], {"regular": 0, "semi": 0, "irregular": 0, "dead": 0, "hidden": 0}
    for it in items:
        iid, pk = it["id"], pack[it["id"]]
        asked = bool(it["shortage_at"])
        if not (it["drug"] or supplies or asked):
            continue
        hist = m["items"].get(iid, {})
        units = [int(hist.get(mo, {}).get("units", 0)) for mo in months]
        cls = classify(units)
        avg = monthly_avg(units)
        total, expired = d["stock"].get(iid, (0, 0))
        on_hand = total - expired
        arrived = d["on_order"].get(iid, 0) + arrived_t.get(iid, 0)
        on_order = sent.get(iid, 0)
        month_qty = packs_for(avg, 30, stock=on_hand, arrived=arrived, on_order=on_order, pack=pk)
        recent = any(u > 0 for u in units[-3:])
        steady = cls in ("regular", "semi") and recent
        open_box = _open_box(rule, it, pack=pk, on_hand=on_hand, coming=arrived + on_order, steady=steady,
                             dear=(it["public_price"] or 0) >= expensive_from)
        if open_box:
            month_qty = max(month_qty, 1)
        shown = asked or open_box or (steady and month_qty > 0)
        if not shown:
            now_units = int(hist.get(m["months"][-1], {}).get("units", 0)) if look else 0
            if look and on_hand <= 0 and not arrived and not on_order and sold_out.worth_a_look(units, now_units):
                found.append((it, pk, units, now_units, expired, on_hand))
            if month_qty <= 0:
                continue
            counts["hidden"] += 1
            if scope == "default":
                continue
        qty = {str(n): packs_for(avg, n, stock=on_hand, arrived=arrived, on_order=on_order, pack=pk)
               for n in PERIODS[:-1]}
        qty["30"] = month_qty
        if asked and max(on_hand, 0) + arrived + on_order <= 0:
            qty = {k: max(v, 1) for k, v in qty.items()}     # a customer asked and nothing is coming: one box
        if open_box:
            qty = {k: max(v, 1) for k, v in qty.items()}
        needed.append((it, pk, asked, units, cls, avg, expired, on_hand, arrived, on_order, qty, shown, open_box, None))

    last, per = _purchases(db, ctx, today, sups, {it["id"] for it, *_ in needed + found})
    lap("purchases")
    ran_out = []
    if look:
        needed += sold_out.pick(db, ctx, found, months=months, cut=m["cutoff"], last=last, today=today)
        lap("sold_out")
    ceiling = discount_ceiling(db, o) if see else None
    rows, odd_of = [], {}
    for it, pk, asked, units, cls, avg, expired, on_hand, arrived, on_order, qty, shown, open_box, gone in needed:
        iid = it["id"]
        if gone is None:
            counts[cls] += 1
        histories = per.get(iid, {})
        if ceiling is not None:                    # the owner's switch is on (and he may read costs)
            _judge([recs[0] for recs in histories.values()], ceiling, it["public_price"])
        side = []
        for recs in histories.values():
            rec = recs[0]
            s = sups.get(rec["supplier_id"]) or {}
            prev = recs[1] if len(recs) > 1 else None
            side.append({k: rec.get(k) for k in ("supplier_id", "supplier", "active", "discount_bp", "date",
                                                 "unsure", "raw_name", "source", "estock_supplier_id", "bonus",
                                                 "unit_net_price", "paid_bp", "implausible")} |
                        {"prev_bp": prev["discount_bp"] if prev else None, "kind": s.get("supplier_type"), "taxed": bool(rec["tax"]),
                         "_prev_paid": prev["paid_bp"] if prev else None,
                         # a slip on the invoice before stays shown as recorded, and is never compared with
                         "_prev_ok": bool(see and prev and prev["discount_bp"] is not None
                                          and _doubt(prev, ceiling) is None)})
        best = None
        if see:
            side.sort(key=lambda x: (not x["active"], -(x["paid_bp"] if x["paid_bp"] is not None else -1)))
            # N1: a quote that cannot be right is never the recommendation, not even as the only active supplier
            best = next((x for x in side if x["active"] and x["discount_bp"] is not None and not x["implausible"]),
                        None) or next((x for x in side if x["active"] and not x["implausible"]), None)
        lst = last.get(iid)
        flags = []
        price = it["public_price"]
        if price is not None and price >= expensive_from:
            flags.append("expensive")
        if it["mark"] == "fridge":
            flags.append("fridge")
        official = _official_bp(sups.get(best["supplier_id"]) if best else None, bool(it["is_imported"]))
        if best and best["discount_bp"] is not None:
            if official is not None and best["discount_bp"] < official:
                flags.append("below_official")
            # only believable discounts are a reference: a slip on the last purchase or on the invoice before would
            # make every honest price read «lower than last time»
            last_ok = lst is not None and not (lst.get("implausible") or _doubt(lst, ceiling))
            ref = [x for x in ((lst or {}).get("paid_bp") if last_ok else None,
                               best["_prev_paid"] if best["_prev_ok"] else None) if x is not None]
            if ref and best["paid_bp"] < max(ref):
                flags.append("below_last")
        unsure = next((x for x in (best, lst) if x and x.get("unsure")), None)   # the recommended one too (Codex P2)
        if unsure:
            flags.append("unsure_match")
        reasons = [f"{CLASS_AR[cls]}: اتباع في {sum(1 for u in units if u > 0)} شهر من 12"
                   f" ({sum(1 for u in units[-3:] if u > 0)} من آخر 3)"]
        if avg:
            reasons.append(f"متوسط الشهر {float(avg) / pk:.1f} علبة")
        if gone is not None:
            reasons = gone["reasons"]
        if asked:
            reasons.append("مسجل ناقصًا (كشكول النواقص / طلب عميل)")
        if open_box:
            reasons.append(msg("keepbox.reason", qty=on_hand))
        if arrived:
            reasons.append(f"وصل ومش متسجل: {arrived} وحدة")
        if on_order:
            reasons.append(f"متطلب ولسه موصلش: {on_order} وحدة")
        for a in stale.get(iid, ()):
            reasons.append(f"طلبية قديمة من {a['supplier'] or ''} ({day_read(a['since'])}) لسه «اتبعتت»: {a['missing_packs']} علبة"
                           f" مش محسوبة في الطريق بعد {SENT_DAYS} يوم")
        if expired:
            reasons.append(f"منتهي ومش محسوب: {expired} وحدة")
        # N1: every quote that cannot be right, said on the row with its invoice and date (whoever reads costs only)
        odd = [recs[0] for recs in histories.values() if recs[0].get("implausible")] if see else []
        reasons.extend(_odd_text(rec, ceiling, it["public_price"]) for rec in odd)
        if odd:
            odd_of[iid] = odd
        if not see:
            # Use a cost-independent tiebreaker when suppliers share a display name.
            side = sorted(({**x, "discount_bp": None, "prev_bp": None, "bonus": None, "unit_net_price": None,
                            "paid_bp": None, "taxed": None, "implausible": None} for x in side),
                          key=lambda x: (x["supplier"] or "", x["supplier_id"] or "", x["estock_supplier_id"] or ""))
            lst = {k: lst[k] for k in ("supplier_id", "supplier", "date", "active")} if lst else None
        elif lst:
            lst = {k: v for k, v in lst.items() if k not in ("tax", "paid_bp")}
        unsure_raw = unsure["raw_name"] if unsure else None
        private = ("unsure", "raw_name", "_prev_ok", "_prev_paid", "taxed")
        # what is paid with the tax is said beside a quote that has one, and only there
        side = [{k: v for k, v in x.items() if k not in private and (k != "paid_bp" or x["taxed"])} for x in side]
        if best:
            best = {k: v for k, v in best.items() if k not in private and (k != "paid_bp" or best["taxed"])}
        (rows if gone is None else ran_out).append({"unsure_raw": unsure_raw, "item_id": iid, "code": it["code"], "label": it["name_en"] or it["name_ar"], "pack_size": pk,
                     "public_price": price, "on_hand": on_hand, "arrived": arrived, "on_order": on_order,
                     "expired": expired, "units": units, "avg_month": round(float(avg), 2), "class": cls,
                     "qty": qty, "asked": asked, "shown": shown, "supply": not it["drug"], "flags": flags,
                     "implausible_discount": bool(odd), "open_box": open_box,
                     "keep_box": rule["items"].get(iid) if rule["enabled"] else None,
                     "suppliers": side, "best": best, "last": lst, "reasons": reasons, **(gone["row"] if gone else {})})
    for part in (rows, ran_out):
        part.sort(key=lambda r: (not r["asked"], -(r["public_price"] or 0) * r["qty"]["30"], r["label"] or ""))
    # the plan's check list for discounts, in the rows' order: what to look at on which old invoice
    check_discounts = [{"item_id": r["item_id"], "label": r["label"], "supplier_id": rec["supplier_id"],
                        "supplier": rec["supplier"], "estock_supplier_id": rec.get("estock_supplier_id"),
                        "discount_bp": rec["discount_bp"], "why": rec["implausible"], "source": rec["source"],
                        "inv": rec["inv"], "invoice_no": rec.get("invoice_no"), "date": rec["date"],
                        "text": _odd_text(rec, ceiling, r["public_price"])}
                       for r in rows for rec in odd_of.get(r["item_id"], ())]
    ids = {r["item_id"] for r in rows}
    no_sup = [{"item_id": r["item_id"], "label": r["label"], "why": "no_supplier"} for r in rows
              if r["shown"] and not any(x["active"] for x in r["suppliers"])]
    ask_about = no_sup + [a for a in ask + p._stale_drafts(ctx) if a["item_id"] in pack]     # + old drafts (N4)
    check = [{"item_id": r["item_id"], "label": r["label"], "raw_name": r["unsure_raw"],
              "pack_size": r["pack_size"]} for r in rows if r["unsure_raw"] is not None]
    used = sorted({(r["best"] or {}).get("supplier_id") for r in rows} - {None},  # empty without costs.read
                  key=lambda s: sups[s]["name"] if s in sups else "")
    lap("rows")
    return {"rows": rows, **({"sold_out": ran_out} if look else {}),
            "months": months, "periods": list(PERIODS), "period_default": PERIOD_DEFAULT,
            "counts": counts, "ask_about": ask_about, "check_names": check, "expensive_from": expensive_from,
            "keep_box": {"enabled": rule["enabled"], "can_switch": bool(ctx.is_owner and ctx.can("settings.manage")),
                         "can_pick": ctx.can("purchases.approve"), "own": len(rule["items"])},
            "check_discounts": check_discounts, "discount_ceiling_bp": ceiling,
            "suppliers": [{"id": s, "name": sups[s]["name"], "kind": sups[s]["supplier_type"]} for s in used],
            "all_suppliers": [{"id": k, "name": v["name"]} for k, v in sups.items() if v["is_active"]],
            "shown_ids": len(ids), "estock_archive": bool(m.get("archive_from")), "estock_units": m.get("estock_units"),
            "timings_ms": tm}


# ------------------------------------------------------------------ what the split costs (night 05/12, P2)
def _half_up(v: Fraction) -> int:
    """Piasters, rounded half up once. Money is carried exact and rounded only where it is shown or added up, so a
    fraction of a piaster a box never becomes a piaster a box across a whole order (Codex P1 on #625)."""
    return int(v + Fraction(1, 2))


def _unit_price(rec: dict) -> dict | None:
    """The price of one box as delivered: the net price and the tax on top of it, with the bonus spread over the free boxes,
    and the real discount the split ranks on. Both from the same purchase, so money and ranking cannot point two ways.

    `exact` is that box price as an exact fraction and is the one multiplied by a quantity; `eff` is the same
    figure in whole piastres, for the screen only."""
    from ..dataimport import estock_history as eh      # the archive stores a fractional quantity as text
    net, qty, bonus = rec.get("unit_net_price"), eh._dec(rec.get("qty")), eh._dec(rec.get("bonus")) or 0
    bp = rec.get("paid_bp", rec.get("discount_bp"))
    if net is None or qty is None or qty <= 0 or bonus < 0:
        return None
    den = qty + bonus
    exact = (Fraction(int(net)) * Fraction(qty) + (rec.get("tax") or 0)) / Fraction(den)   # piastres per delivered box, exact
    return {"net": int(net), "eff": _half_up(exact), "exact": exact,
            "bp": int(bp) if bp is not None else None}


def order_cost(db: Database, ctx: Context, groups, *, today: date | None = None) -> dict:
    """What the picked order costs per supplier, and what taking the cheaper supplier would have saved.

    Read-only: no price is changed and nothing is ordered. The price of a line is the net price per box on that
    supplier's latest purchase in the last year (bonus already inside real_discount_bp), the same figure the split
    recommends on. A line whose supplier has no purchase in that year has no known price and is counted, never
    guessed; the E-Stock archive counts as a purchase. A price the plan marks as implausible (N1) is no known price
    either: its line says why ("implausible"), and it is never the cheaper one. Costs only for whoever may read
    costs (as on #402)."""
    ctx.require("purchases.read")
    ctx.require("costs.read")
    if not isinstance(groups, list) or len(groups) > 100:
        raise ValidationFailed("بيانات الطلبية غير صحيحة")
    day = today or local_today()
    clean, item_ids = [], set()
    for g in groups:
        if not isinstance(g, dict):
            raise ValidationFailed("بيانات الطلبية غير صحيحة")
        sid = str(g.get("supplier_id") or "") or None
        lines = g.get("lines")
        if not isinstance(lines, list) or len(lines) > MAX_LINES:
            raise ValidationFailed("بيانات الطلبية غير صحيحة")
        out = []
        for ln in lines:
            if not isinstance(ln, dict):
                raise ValidationFailed("بيانات الطلبية غير صحيحة")
            iid = str(ln.get("item_id") or "")
            if iid in item_ids:
                raise ValidationFailed("الصنف مكرر في الطلبية")
            item_ids.add(iid)
            out.append({"item_id": iid, "packs": _packs(ln.get("packs"))})
        clean.append({"supplier_id": sid, "lines": out})
    if not item_ids:
        return {"groups": [], "total": 0, "unknown": 0, "suppliers": 0,
                "prices_from": "آخر شراء لكل مورد في آخر سنة"}
    items = {r["id"]: r for r in db.all(
        "SELECT id, coalesce(name_en, name_ar) label, public_price FROM items WHERE org_id=? AND id IN (%s)"
        % ",".join("?" * len(item_ids)), (ctx.org_id, *sorted(item_ids)))}
    if item_ids - set(items):
        raise NotFound("الصنف غير موجود")
    sups = {r["id"]: dict(r) for r in db.all(
        "SELECT id, name, is_active FROM suppliers WHERE org_id=?", (ctx.org_id,))}
    for g in clean:
        if g["supplier_id"] and g["supplier_id"] not in sups:
            raise NotFound("المورد غير موجود")
    _last, per = _purchases(db, ctx, day, sups, item_ids)
    ceiling = discount_ceiling(db, ctx.org_id)
    prices = {}
    for iid, histories in per.items():
        if ceiling is not None:                    # the same line as the plan (N1), while the owner's switch is on
            _judge([recs[0] for recs in histories.values()], ceiling, items[iid]["public_price"])
        for key, recs in histories.items():
            rec = recs[0]
            if key[0] != "program" or not rec.get("supplier_id"):
                # an unmapped archive supplier cannot receive the order, and a line with no supplier has no price
                continue
            p = _unit_price(rec)
            if p is None:
                continue
            prices.setdefault(iid, {})[rec["supplier_id"]] = {
                **p, "supplier": rec.get("supplier"), "active": bool(rec.get("active")),
                "date": rec.get("date"), "implausible": rec.get("implausible"),
                "text": _odd_text(rec, ceiling, items[iid]["public_price"]) if rec.get("implausible") else None}
    total, unknown, per_group = 0, 0, []
    for g in clean:
        gcost, gunknown, glines = 0, 0, []
        for ln in g["lines"]:
            iid, packs = ln["item_id"], ln["packs"]
            known = prices.get(iid, {})
            mine = known.get(g["supplier_id"]) if g["supplier_id"] else None
            odd = None
            if mine is not None and mine["implausible"]:
                # N1: a price nobody believes is no price: the line counts as unknown, never added up or compared
                odd = {"why": mine["implausible"], "bp": mine["bp"], "date": mine["date"], "text": mine["text"]}
                mine = None
            # the exact box price times the packs, rounded once: 300 boxes of 66.66... cost 20000, not 20100
            cost = _half_up(mine["exact"] * packs) if mine else None
            if cost is None:
                gunknown += 1
            else:
                gcost += cost
            cheaper = None
            if mine is not None:
                # the money decides: the cheapest box delivered among the suppliers we can still buy from. The
                # discount stays beside it only to say why; the split ranks by discount, the money by price.
                # A price that cannot be right (N1: a 99% slip, a gift typed in at 0.00) is never «أرخص», and
                # neither is one without a discount (no list price on its line, N9): it is never guessed (review of
                # #841, P1-2: a 1.00 slip on such a line read «أرخص … 740.00»), switch or not.
                best = min((v for k, v in known.items() if v["active"] and k != g["supplier_id"]
                            and not v["implausible"] and v["bp"] is not None),
                           key=lambda v: v["exact"], default=None)
                if best is not None and best["exact"] < mine["exact"]:
                    # the saving is exact too, rounded once at the line (Codex P1 on #625). Under half a piaster on
                    # this whole order there is nothing to save, and a note saying 0 is not worth the screen space.
                    diff = _half_up((mine["exact"] - best["exact"]) * packs)
                    if diff:
                        cheaper = {"eff_unit": best["eff"], "date": best["date"], "bp": best["bp"],
                                   "supplier": best.get("supplier"), "diff": diff}
            glines.append({"item_id": iid, "label": items[iid]["label"], "packs": packs,
                           "net_unit": mine["net"] if mine else None, "eff_unit": mine["eff"] if mine else None,
                           "date": mine["date"] if mine else None, "bp": mine["bp"] if mine else None,
                           "cost": cost, "cheaper": cheaper, "implausible": odd})
        sid = g["supplier_id"]
        per_group.append({"supplier_id": sid, "supplier": (sups.get(sid) or {}).get("name"),
                          "lines": len(glines), "packs": sum(x["packs"] for x in glines), "cost": gcost,
                          "unknown": gunknown, "items": glines})
        total += gcost
        unknown += gunknown
    return {"groups": per_group, "total": total, "unknown": unknown,
            "suppliers": len({g["supplier_id"] for g in clean if g["supplier_id"]}),
            "prices_from": "آخر شراء لكل مورد في آخر سنة"}


# ------------------------------------------------------------------ names, Excel, message
def supplier_names(db: Database, ctx: Context, supplier_id: str | None, item_ids: list[str]) -> dict[str, str]:
    """The supplier's own name for each item: the one the owner remembered, else the name on that supplier's
    latest invoice line, else ours."""
    out = {}
    for iid in item_ids:
        it = db.one("SELECT coalesce(name_en, name_ar) n FROM items WHERE id=? AND org_id=?", (iid, ctx.org_id))
        if not it:
            raise NotFound("الصنف غير موجود")
        name = None
        if supplier_id:
            a = db.one("SELECT alias_raw FROM item_aliases WHERE org_id=? AND item_id=? AND supplier_key=? AND"
                       " source='manual' ORDER BY created_at DESC, rowid DESC LIMIT 1", (ctx.org_id, iid, supplier_id))
            if a:
                name = a["alias_raw"]
            else:
                ln = db.one("SELECT l.raw_name FROM purchase_invoice_lines l JOIN purchase_invoices p ON p.id=l.invoice_id"
                            " WHERE p.org_id=? AND p.supplier_id=? AND l.item_id=? AND p.status='approved'"
                            " AND trim(coalesce(l.raw_name,'')) NOT IN ('', 'x') ORDER BY p.approved_at DESC LIMIT 1",
                            (ctx.org_id, supplier_id, iid))
                name = ln["raw_name"] if ln else None
        out[iid] = (name or it["n"] or "").strip()
    return out


def remember_name(db: Database, ctx: Context, supplier_id: str, item_id: str, name: str) -> None:
    ctx.require("purchases.create")
    from ..catalog import service as cat
    if not db.one("SELECT 1 FROM suppliers WHERE id=? AND org_id=?", (str(supplier_id or ""), ctx.org_id)):
        raise NotFound("المورد غير موجود")
    if not db.one("SELECT 1 FROM items WHERE id=? AND org_id=?", (str(item_id or ""), ctx.org_id)):
        raise NotFound("الصنف غير موجود")
    name = str(name or "").strip()
    if not name or len(name) > 200:
        raise ValidationFailed("اكتب اسم الصنف عند المورد")
    with db.transaction():
        cat.add_alias(db, ctx, item_id, name, supplier_id=supplier_id, source="manual",
                      remap_needs_catalogue_right=True)
        # the newest remembered name is the one used: bump it when the same spelling is saved again
        from ..catalog.normalize import normalize_text
        db.execute("UPDATE item_aliases SET created_at=strftime('%Y-%m-%dT%H:%M:%fZ','now'), alias_raw=?, source='manual'"
                   " WHERE org_id=?"
                   " AND supplier_key=? AND alias_norm=?", (name, ctx.org_id, supplier_id, normalize_text(name)))
        audit.record(db, ctx, "purchase_order.supplier_name", "item", item_id,
                     after={"supplier_id": supplier_id, "name": name})


def _lines(db: Database, ctx: Context, supplier_id, lines) -> list[tuple[str, int, int]]:
    """[(supplier's name, packs, public price)] dearest first. A hidden item's name is «صنف مخفي» for who lacks
    items.hidden (re-review of #779, P2): the message and the Excel file are built here from the item ids, so the
    masking on the order screen did not reach them and staff got the real name back."""
    if not isinstance(lines, list) or not lines or len(lines) > MAX_LINES:
        raise ValidationFailed("الطلبية فاضية أو كبيرة")
    hidden = _hidden_of(db, ctx, [ln.get("item_id") for ln in lines if isinstance(ln, dict)])
    out = []
    for ln in lines:
        if not isinstance(ln, dict):
            raise ValidationFailed("بيانات الطلبية غير صحيحة")
        iid = str(ln.get("item_id") or "")
        packs = _packs(ln.get("packs"))
        it = db.one("SELECT public_price FROM items WHERE id=? AND org_id=?", (iid, ctx.org_id))
        if not it:
            raise NotFound("الصنف غير موجود")
        name = HIDDEN_LABEL if iid in hidden else supplier_names(db, ctx, supplier_id, [iid])[iid]
        out.append((name, packs, int(it["public_price"] or 0)))
    out.sort(key=lambda x: (-x[2], x[0]))
    return out


def _supplier(db: Database, ctx: Context, sid) -> str:
    if not sid:
        return "بدون مورد سابق"
    s = db.one("SELECT name FROM suppliers WHERE id=? AND org_id=?", (str(sid), ctx.org_id))
    if not s:
        raise NotFound("المورد غير موجود")
    return s["name"]


def order_xlsx(db: Database, ctx: Context, groups: list) -> bytes:
    """One sheet per supplier: the supplier's name for the item + boxes, dearest first. Nothing is saved."""
    ctx.require("purchases.read")
    if not isinstance(groups, list) or not groups or len(groups) > 50:
        raise ValidationFailed("الطلبية فاضية")
    from openpyxl import Workbook
    from ..core.xlsx_safe import as_text
    wb = Workbook()
    wb.remove(wb.active)
    titles, total = set(), 0
    for g in groups:
        if not isinstance(g, dict):
            raise ValidationFailed("بيانات الطلبية غير صحيحة")
        sid = g.get("supplier_id") or None
        name = _supplier(db, ctx, sid)
        lines = _lines(db, ctx, sid, g.get("lines"))
        total += len(lines)
        if total > 2000:
            raise ValidationFailed("الطلبية كبيرة")
        base = "".join(ch for ch in name if ch not in "[]:*?/\\")[:28] or "مورد"
        title, k = base, 1
        while title.lower() in titles:
            k += 1
            title = f"{base[:31 - len(str(k)) - 1]}_{k}"
        titles.add(title.lower())
        ws = wb.create_sheet(title)
        ws.sheet_view.rightToLeft = True
        ws.append(["المورد", name])
        ws.append(["الصنف", "الكمية (علبة)"])
        for n, q, _ in lines:
            ws.append([n, q])
        ws.column_dimensions["A"].width = 40
    as_text(wb)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def message_draft(db: Database, ctx: Context, supplier_id, lines) -> str:
    """A draft for the owner to copy and send himself. The program never sends it."""
    ctx.require("purchases.read")
    name = _supplier(db, ctx, supplier_id)
    org = db.one("SELECT name FROM organizations WHERE id=?", (ctx.org_id,))
    body = "\n".join(f"{i}) {n} × {q} علبة" for i, (n, q, _) in enumerate(_lines(db, ctx, supplier_id, lines), 1))
    return (f"السلام عليكم يا {name}،\nطلبية {org['name'] if org else 'الصيدلية'}:\n{body}\n\n"
            "لو فيه صنف ناقص أو له بديل، بلغونا قبل الطباعة من فضلكم، وابعتوا صورة الفاتورة قبل الطباعة.\nشكرًا.")


# ------------------------------------------------------------------ the decision (night 05/12, P1)
# The picked order was kept only in the browser's localStorage on one PC: the second PC never saw it, clearing the
# browser lost it, and nothing recorded that the owner looked at it and approved it. It now lives in org_settings
# (no database change, ships through «تحديث» like the order tracking) per pharmacy and branch, and the approval
# is a frozen copy with who and when, so a later edit is visible instead of silently changing the decision.
DRAFT_KEY = "purchase_draft"
APPROVALS_KEY = "purchase_approvals"
MAX_APPROVALS = 200          # per branch, the way order tracking caps


def _setting(db: Database, org_id: str, key: str, default):
    r = db.one("SELECT value FROM org_settings WHERE org_id=? AND key=?", (org_id, key))
    if not r:
        return default
    try:
        v = json.loads(r["value"])
    except (TypeError, ValueError):
        return default
    return v if isinstance(v, type(default)) else default


def _put_setting(db: Database, org_id: str, key: str, value) -> None:
    db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?,?,?) ON CONFLICT(org_id, key)"
               " DO UPDATE SET value=excluded.value", (org_id, key, json.dumps(value, ensure_ascii=False)))


def _full_name(db: Database, user_id) -> str | None:
    if not user_id:
        return None
    r = db.one("SELECT full_name FROM users WHERE id=?", (str(user_id),))
    return r["full_name"] if r else None


HIDDEN_LABEL = "صنف مخفي"


def _hidden_of(db: Database, ctx: Context, item_ids) -> set[str]:
    """Which of these items are hidden from this person (review M-040 on #779): none for who holds items.hidden."""
    ids = sorted({str(i) for i in item_ids if i})
    if not ids or ctx.can("items.hidden"):
        return set()
    out: set[str] = set()
    for k in range(0, len(ids), 500):
        part = ids[k:k + 500]
        out |= {r["id"] for r in db.all("SELECT id FROM items WHERE org_id=? AND coalesce(hidden,0)=1 AND id IN (%s)"
                                        % ",".join("?" * len(part)), (ctx.org_id, *part))}
    return out


def _masked(lines, hidden: set[str], key=None):
    """The same lines, a hidden item's name replaced by «صنف مخفي». The line itself stays (item, boxes, supplier):
    an order or a decision is a record, and a list saved back from this screen must not lose it."""
    if not hidden:
        return lines

    def mask(v: dict) -> dict:
        # the name the supplier knows the item by is a name of the item too (Codex P2 on #779)
        return {**v, "label": HIDDEN_LABEL, **({"supplier_name": None} if "supplier_name" in v else {})}
    if isinstance(lines, dict):
        return {k: (mask(v) if k in hidden and isinstance(v, dict) else v) for k, v in lines.items()}
    return [(mask(ln) if isinstance(ln, dict) and str(ln.get(key or "item_id")) in hidden else ln) for ln in lines]


def _draft_of(db: Database, org_id: str, branch_id: str) -> dict:
    doc = _setting(db, org_id, DRAFT_KEY, {})
    branches = doc.get("branches") if isinstance(doc, dict) else None
    br = (branches or {}).get(branch_id) if isinstance(branches, dict) else None
    return br if isinstance(br, dict) else {}


def _packs_total(lines: dict) -> int:
    return sum(int((ln or {}).get("packs") or 0) for ln in lines.values() if isinstance(ln, dict))


def _fingerprint(lines: dict) -> str:
    """What was decided: item, packs and supplier of every line. Order of keys never matters."""
    import hashlib
    want = sorted((str(k), int((v or {}).get("packs") or 0), (v or {}).get("supplier_id") or "")
                  for k, v in lines.items() if isinstance(v, dict))
    return hashlib.sha256(json.dumps(want, ensure_ascii=False).encode()).hexdigest()


def _clean_draft_lines(db: Database, ctx: Context, lines) -> dict:
    """Only items and suppliers of this pharmacy, whole boxes 1..MAX_PACKS, at most MAX_LINES lines."""
    if not isinstance(lines, dict):
        raise ValidationFailed("بيانات الطلبية غير صحيحة")
    if len(lines) > MAX_LINES:
        raise ValidationFailed("الطلبية كبيرة")
    clean = {}
    for key, ln in lines.items():
        if not isinstance(ln, dict):
            raise ValidationFailed("بيانات الطلبية غير صحيحة")
        iid = str(key or "")
        packs = _packs(ln.get("packs"))
        it = db.one("SELECT coalesce(name_en, name_ar) n FROM items WHERE id=? AND org_id=? AND status='active'",
                    (iid, ctx.org_id))
        if not it:
            raise NotFound("الصنف غير موجود")
        sid = str(ln.get("supplier_id") or "") or None
        if sid and not db.one("SELECT 1 FROM suppliers WHERE id=? AND org_id=?", (sid, ctx.org_id)):
            raise NotFound("المورد غير موجود")
        name = str(ln.get("supplier_name") or "").strip()[:120] or None
        clean[iid] = {"packs": packs, "supplier_id": sid, "label": it["n"], "supplier_name": name}
    return clean


def _latest_approval(db: Database, ctx: Context) -> dict | None:
    doc = _setting(db, ctx.org_id, APPROVALS_KEY, {})
    lst = doc.get("list") if isinstance(doc, dict) else None
    for rec in reversed(lst if isinstance(lst, list) else []):
        if isinstance(rec, dict) and rec.get("branch_id") == ctx.branch_id:
            return rec
    return None


def _draft_view(db: Database, ctx: Context) -> dict:
    br = _draft_of(db, ctx.org_id, ctx.branch_id)
    lines = br.get("lines") if isinstance(br.get("lines"), dict) else {}
    approved = _latest_approval(db, ctx)
    if approved is not None:
        approved = {**approved, "changed_since_approval": _fingerprint(lines) != approved.get("fingerprint")}
    hidden = _hidden_of(db, ctx, list(lines) + [ln.get("item_id") for ln in (approved or {}).get("lines") or []
                                                if isinstance(ln, dict)])
    if hidden:                           # the fingerprint above is of the real list; only the names are masked
        lines = _masked(lines, hidden)
        approved = {**approved, "lines": _masked(approved.get("lines") or [], hidden)} if approved else approved
    return {"lines": lines, "rev": int(br.get("rev") or 0), "updated_at": br.get("updated_at"), "updated_by": br.get("updated_by"),
            "updated_by_name": _full_name(db, br.get("updated_by")), "approved": approved,
            "changed_since_approval": bool(approved and approved["changed_since_approval"])}


def get_draft(db: Database, ctx: Context) -> dict:
    """The order list this branch is working on, and the last decision taken on it."""
    ctx.require("purchases.read")
    return _draft_view(db, ctx)


def save_draft(db: Database, ctx: Context, lines, based_on=None) -> dict:
    """Save the picked order for this branch. One list for every PC. The screen sends the `rev` of the copy it
    started from, and a save made from an older copy is refused instead of overwriting the newer one, so another
    PC's work is never lost without a word (owner, 05/12). A save with no `based_on` (an older screen) is taken as
    before, last save wins."""
    ctx.require("purchases.create")
    clean = _clean_draft_lines(db, ctx, lines)
    hidden = _hidden_of(db, ctx, clean)
    if hidden:
        # a hidden item stays on the list it was already on (the screen sends it back with its name masked), but
        # whoever may not see hidden items cannot put one on the list (review M-040 on #779)
        kept = _draft_of(db, ctx.org_id, ctx.branch_id).get("lines") or {}
        kept = kept if isinstance(kept, dict) else {}
        if hidden - set(kept):
            raise NotFound("الصنف غير موجود")
        for iid in hidden:              # the screen got the supplier's name for it masked: the saved one stays
            clean[iid]["supplier_name"] = (kept.get(iid) or {}).get("supplier_name")
    at = _now(None)
    with db.transaction():
        doc = _setting(db, ctx.org_id, DRAFT_KEY, {})
        if not isinstance(doc, dict):
            doc = {}
        branches = doc.get("branches") if isinstance(doc.get("branches"), dict) else {}
        cur = branches.get(ctx.branch_id) if isinstance(branches.get(ctx.branch_id), dict) else {}
        try:
            base = None if based_on is None else int(based_on)
        except (TypeError, ValueError):
            raise ValidationFailed("نسخة الطلبية غير صحيحة") from None
        if base is not None and base != int(cur.get("rev") or 0):
            raise Conflict("فيه نسخة أحدث من الطلبية على السيرفر (اتحفظت من جهاز تاني)؛ التعديلات اللي على الشاشة دي ما اتحفظتش",
                           code="stale_draft", details={"rev": int(cur.get("rev") or 0)})
        before = cur.get("lines") or {}
        branches[ctx.branch_id] = {"lines": clean, "updated_at": at, "updated_by": ctx.user_id,
                                   "rev": int(cur.get("rev") or 0) + 1}
        doc["branches"] = branches
        _put_setting(db, ctx.org_id, DRAFT_KEY, doc)
        audit.record(db, ctx, "purchase_draft.save", "purchase_draft", ctx.branch_id,
                     before={"lines": len(before), "packs": _packs_total(before)},
                     after={"lines": len(clean), "packs": _packs_total(clean)})
    return _draft_view(db, ctx)


def approve_draft(db: Database, ctx: Context) -> dict:
    """Freeze the current list as the decision that was taken: who, when, and every line. Approving the same
    list twice is one decision, not two. Any later change stays possible and shows as «اتغيرت بعد الاعتماد»."""
    ctx.require("purchases.approve")
    br = _draft_of(db, ctx.org_id, ctx.branch_id)
    lines = br.get("lines") if isinstance(br.get("lines"), dict) else {}
    if not lines:
        raise ValidationFailed("الطلبية فاضية؛ ضيف أصناف قبل الاعتماد")
    fp = _fingerprint(lines)
    with db.transaction():
        doc = _setting(db, ctx.org_id, APPROVALS_KEY, {})
        lst = doc.get("list") if isinstance(doc, dict) else None
        lst = list(lst) if isinstance(lst, list) else []
        last = _latest_approval(db, ctx)
        if last is not None and last.get("fingerprint") == fp:
            return {**_draft_view(db, ctx), "already_approved": True}
        rec = {"id": new_id(), "branch_id": ctx.branch_id, "at": _now(None), "by": ctx.user_id,
               "by_name": _full_name(db, ctx.user_id), "fingerprint": fp,
               "total_packs": _packs_total(lines),
               "suppliers": len({(v or {}).get("supplier_id") for v in lines.values() if isinstance(v, dict)}),
               "lines": [{"item_id": k, "label": v.get("label"), "packs": int(v.get("packs") or 0),
                          "supplier_id": v.get("supplier_id"), "supplier_name": v.get("supplier_name")}
                         for k, v in sorted(lines.items()) if isinstance(v, dict)]}
        lst.append(rec)
        # the cap is per branch: a busy branch must not push another branch's decision out
        keep = [x for x in lst if x.get("branch_id") == ctx.branch_id][-MAX_APPROVALS:]
        _put_setting(db, ctx.org_id, APPROVALS_KEY,
                     {"list": [x for x in lst if x.get("branch_id") != ctx.branch_id] + keep})
        audit.record(db, ctx, "purchase_draft.approve", "purchase_draft", rec["id"],
                     after={"lines": len(rec["lines"]), "packs": rec["total_packs"],
                            "suppliers": rec["suppliers"]})
    return _draft_view(db, ctx)
