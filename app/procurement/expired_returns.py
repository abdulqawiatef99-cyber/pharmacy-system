"""Expired medicines go back to the supplier (request 112; decision 715 of 2026 of the Egyptian Drug Authority).

What the decision asks of a pharmacy: the day a medicine expires it is put apart and written in a register (name, batch number,
expiry, quantity, supplier); within 15 days of its expiry the supplier it came from is asked to take it, with a copy of the
invoice, and the Authority's branch is told; the supplier takes it within 15 days of the request. Here, step by step:
1. `board`: every expired lot with a balance, its units split by the receipts they came from: the supplier, the invoice and the
   days left of the 15. For stock that came with the move, the old program's purchases of the same expiry are offered.
2. `set_aside` writes the register. No stock moves: the boxes are the pharmacy's until the supplier takes them.
3. `ask` makes one numbered request to one supplier, printed with the notice to the Authority. The program sends nothing.
4. `received` is the only step that moves stock and money, through the supplier's return and all its rules (returns.create).
Closed until the owner opens it, as every new stock work; the list is read with it closed too. The decision's own numbers stand
once, in RULES: the Authority's way of working is still to come and may change them."""
from __future__ import annotations

import json
from contextlib import closing
from datetime import date, timedelta

from ..catalog import repack
from ..core import audit
from ..core.clock import local_today, paper_day_sql
from ..core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from ..core.expiry_rules import LAST_DAY
from ..core.permissions import Context
from ..db import Database, new_id

KEY = "expired_returns"
RULES = {"decision": "715 لسنة 2026", "starts": "2027-01-07", "request_days": 15, "take_days": 15, "share_bp": 300, "early_months": 6}
MAX_ROWS = 300
OFFERED = 4                 # of the old program's purchases, for one lot


# ------------------------------------------------------------------------------------------------------------ the switch
def enabled(db: Database, org_id: str) -> bool:
    r = db.one("SELECT value FROM org_settings WHERE org_id=? AND key=?", (org_id, KEY))
    try:
        return bool(r and json.loads(r["value"]).get("enabled") is True)
    except (ValueError, AttributeError):
        return False


def set_enabled(db: Database, ctx: Context, on) -> dict:
    ctx.require("settings.manage")
    if not ctx.is_owner:
        raise Forbidden("فتح وإغلاق «رجوع المنتهي للشركات» للمالك فقط", code="owner_only")
    if not isinstance(on, bool):
        raise ValidationFailed("اختر فتح الميزة أو إغلاقها", code="switch_invalid")
    with db.transaction():
        before = enabled(db, ctx.org_id)
        db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?,?,?) ON CONFLICT(org_id, key)"
                   " DO UPDATE SET value=excluded.value", (ctx.org_id, KEY, json.dumps({"enabled": on})))
        audit.record(db, ctx, "settings.expired_returns", "organization", ctx.org_id, before={"enabled": before}, after={"enabled": on})
    return {"enabled": on}


def _open_for(db: Database, ctx: Context, right: str) -> None:
    ctx.require(right)
    if not enabled(db, ctx.org_id):
        raise Conflict("«رجوع المنتهي للشركات» مغلق: يفتحه المالك من نفس الشاشة أولًا", code="expired_returns_off")


# --------------------------------------------------------------------------------------------- where the units came from
def held(db: Database, ctx: Context) -> dict[str, dict[str, int]]:
    """{lot: {the purchase line they came from, or '': units}} in the register and not taken yet."""
    out: dict[str, dict[str, int]] = {}
    for r in db.all("SELECT r.batch_id, coalesce(r.purchase_line_id,'') line, sum(r.qty_base) n FROM expired_register r"
                    " LEFT JOIN expired_requests q ON q.id=r.request_id AND q.org_id=r.org_id"
                    " WHERE r.org_id=? AND r.branch_id=? AND r.undone_at IS NULL AND q.closed_at IS NULL GROUP BY 1, 2",
                    (ctx.org_id, ctx.branch_id)):
        out.setdefault(r["batch_id"], {})[r["line"]] = r["n"]
    return out


def _traced(r: dict) -> bool:
    """Did an approved invoice of this program bring the units of this receipt?"""
    return bool(r["line_id"] and r["supplier_id"] and r["invoice_status"] == "approved")


def _stuck(name: str, then: str) -> str:
    """Said wherever such a lot is met, in the same words: it cannot go back by this road, and what to do instead."""
    return f"«{name}»: عُدّل عدد وحدات العبوة بعد استلام هذه التشغيلة، فلا ترجع للمورد من هنا. {then}"


WRITE_OFF = "صفّرها من «تصفير المنتهي جماعي»"


def _parts(db: Database, ctx: Context, lot: dict, kept: dict[str, int]) -> list[dict]:
    """The free units of one expired lot by where they came from: {"qty", "line_id", "invoice_id", "supplier_id"}; the last part
    has no line: units no purchase invoice of this program brought (the move, a count). A lot received before its item's pack was
    corrected is one part, whole, under the invoice that brought it, and `blocked`: its receipts count in units of the old size, so
    they cannot say which of today's units an invoice brought (3 boxes of «1» read as 6 units were shown as 3 of the invoice and 3 that
    no invoice brought), and no return of it is accepted at the ledger."""
    from ..purchasing.service import lot_receipts
    free, out = lot["qty"] - sum(kept.values()), []
    receipts = lot_receipts(db, ctx, ctx.branch_id, lot["item_id"], lot["batch_id"]) if free > 0 else []
    if free > 0 and repack.lot_before_correction(db, ctx.org_id, lot["item_id"], lot["batch_id"]):
        first = next((r for r in receipts if _traced(r)), None) or {}
        return [{"qty": free, "line_id": first.get("line_id"), "invoice_id": first.get("ref_id"), "supplier_id": first.get("supplier_id"), "blocked": True}]
    for r in receipts:
        if free <= 0:
            break
        if _traced(r):
            n = min(free, r["on_shelf"] - kept.get(r["line_id"], 0))
            if n > 0:
                out.append({"qty": n, "line_id": r["line_id"], "invoice_id": r["ref_id"], "supplier_id": r["supplier_id"]})
                free -= n
    if free > 0:
        out.append({"qty": free, "line_id": None, "invoice_id": None, "supplier_id": None})
    return out


def _archive(db: Database, ctx: Context, wanted: dict[str, set[str]]) -> dict[tuple[str, str], list[dict]]:
    """{(item, expiry month): the old program's purchases of the item, the same expiry first, then the newest}, for {item: months}.
    `only` on the first of them: the item was bought with this expiry from that supplier and from nobody else."""
    from ..dataimport import estock_history as eh
    from ..dataimport.estock_units import ident
    if not wanted or not eh.available(db):
        return {}
    try:
        con = eh._con(db, ctx)
    except NotFound:
        return {}                              # another pharmacy's archive
    found: dict[str, list[dict]] = {}
    with closing(con):
        a = eh._Arch(con)
        head, lines = "Purchase_header", "Purchase_details"
        if not (a.has(head) and a.has(lines)):
            return {}
        items = {e: i for e, i in a.map("items").items() if i in wanted}
        suppliers = {ident(e): s for e, s in a.map("suppliers").items()}
        day = f'substr(coalesce(nullif(trim({a.col(head, "bill_date", "h")}), \'\'), {a.col(head, "insert_date", "h")}),1,10)'
        pid = f'trim({a.col(lines, "product_id", "l")})'
        for r in a.rows(f'SELECT {pid} pid, {day} day, {a.col(head, "bill_number", "h")} bill, {a.col(head, "vendor_id", "h")} vendor,'
                        f' {a.col(lines, "exp_date", "l")} exp FROM "e_{lines}" l JOIN "e_{head}" h'
                        f' ON {a.col(lines, "purchase_id", "l")}={a.col(head, "purchase_id", "h")}'
                        f' WHERE {pid} IN (SELECT value FROM json_each(?)) ORDER BY day DESC, l.rowid DESC',
                        (json.dumps([x for e in items for x in (e, e + ".0")]),)):
            item, supplier = items.get(ident(r["pid"])), suppliers.get(ident(r["vendor"]))
            if item and supplier:
                found.setdefault(item, []).append({"supplier_id": supplier, "invoice_no": eh._txt(r["bill"]), "invoice_date": r["day"] or None,
                                                   "month": str(r["exp"] or "")[:7]})
    out = {}
    for item, months in wanted.items():
        for m in months:
            rows, seen = [], set()
            for x in sorted(found.get(item, ()), key=lambda x: x["month"] != m):       # stable: the newest first inside each
                k = (x["supplier_id"], x["invoice_no"])
                if k not in seen:
                    seen.add(k)
                    rows.append({**{f: x[f] for f in ("supplier_id", "invoice_no", "invoice_date")}, "same_expiry": x["month"] == m})
            if rows:
                rows[0]["only"] = len({x["supplier_id"] for x in rows if x["same_expiry"]}) == 1
            out[item, m] = rows[:OFFERED]
    return out


# ------------------------------------------------------------------------------------------------------------ the screen
def _day_state(expiry: str, today: date) -> dict:
    """The last day to ask the supplier. A lot whose day passes before the decision starts has none: it says nothing of those."""
    due = date.fromisoformat(expiry) + timedelta(days=RULES["request_days"])
    return {"due": due.isoformat(), "days_left": (due - today).days, "before_decision": due.isoformat() < RULES["starts"]}


def _papers_of(db: Database, ctx: Context, parts: list[dict], names: dict[str, str]) -> None:
    """Writes on each part its supplier's name and its invoice; and on what no invoice of this program brought, the old program's
    purchases that may be the one."""
    invoices = {r["id"]: {"invoice_no": r["invoice_no"], "invoice_date": r["day"]} for r in db.all(
        f"SELECT id, invoice_no, {paper_day_sql('invoice_date', 'approved_at')} day FROM purchase_invoices"
        " WHERE org_id=? AND id IN (SELECT value FROM json_each(?))", (ctx.org_id, json.dumps(sorted({w["invoice_id"] for w in parts if w["invoice_id"]}))))}
    wanted: dict[str, set[str]] = {}
    for w in parts:
        if not w["line_id"]:
            wanted.setdefault(w["item_id"], set()).add(w["expiry_date"][:7])
    old = _archive(db, ctx, wanted)
    for w in parts:
        w.update({"invoice_no": None, "invoice_date": None, **invoices.get(w["invoice_id"], {})})
        w["supplier"] = names.get(w["supplier_id"])
        w["offers"] = [{**o, "supplier": names.get(o["supplier_id"])} for o in old.get((w["item_id"], w["expiry_date"][:7]), ())] if not w["line_id"] else []


def early(db: Database, ctx: Context) -> list[dict]:
    """With six months or less left the pharmacy may ask and the supplier may agree. Of every lot that ends by then, the whole boxes
    our own sales will not empty in time (the clearance offer's own count, and its right), under the supplier and the invoice that
    brought them: what is left of a lot at its end is what came last. Read only; the dearest first."""
    ctx.require("purchases.read")
    from .clearance import offer
    out, names = [], _names(db, ctx)
    for x in offer(db, ctx, months=RULES["early_months"])["near"]["rows"]:
        lot = db.one("SELECT sb.qty, i.name_en, i.name_ar, i.pack_size, i.base_unit_name FROM stock_balances sb JOIN items i ON i.id=sb.item_id AND i.org_id=sb.org_id"
                     " WHERE sb.org_id=? AND sb.branch_id=? AND sb.item_id=? AND sb.batch_key=?", (ctx.org_id, ctx.branch_id, x["item_id"], x["batch"]))
        need, pack = x["packs"], max(int(lot["pack_size"] or 1), 1)
        for p in reversed(_parts(db, ctx, {"item_id": x["item_id"], "batch_id": x["batch"], "qty": lot["qty"]}, {})):
            n = 0 if p.get("blocked") else min(need, p["qty"] // pack)            # a return of it would be refused: not offered to a supplier
            if n > 0:
                need -= n
                out.append({**{k: x[k] for k in ("item_id", "expiry_date", "days_left")}, **{k: lot[k] for k in ("name_en", "name_ar", "pack_size", "base_unit_name")}, "batch_id": x["batch"],
                            "box_batch": x["batch_no"] if p["line_id"] else "", **p, "qty": n * pack, "packs": n, "value": n * x["price"]})
    _papers_of(db, ctx, out, names)
    for r in out:                              # stock of the move: under the one supplier the old program bought it from with this expiry
        r["from_archive"] = bool(r["offers"] and r["offers"][0].get("only"))
        if r["from_archive"]:
            r.update({k: r["offers"][0][k] for k in ("supplier_id", "supplier", "invoice_no", "invoice_date")})
    return out


def early_of(db: Database, ctx: Context, supplier_id: str) -> list[dict]:
    rows = [r for r in early(db, ctx) if r["supplier_id"] and r["supplier_id"] == supplier_id]
    if not rows:
        raise NotFound("لا يوجد من هذا المورد ما تنتهي صلاحيته قبل أن يُباع")
    return rows


def _turn(w: dict) -> tuple:
    """Those that can still be asked for in time first, the nearest day on top; then the late; then what is older than the
    decision. In the last two the newest is on top."""
    old, late = w["before_decision"], w["days_left"] < 0
    return old, late, -w["days_left"] if old or late else w["days_left"], w["name_en"] or w["name_ar"] or "", w["batch_id"]


def _names(db: Database, ctx: Context) -> dict[str, str]:
    return {r["id"]: r["name"] for r in db.all("SELECT id, name FROM suppliers WHERE org_id=?", (ctx.org_id,))}


_REGISTER = ("SELECT r.*, i.name_en, i.name_ar, i.pack_size, i.base_unit_name, coalesce(i.hidden,0) hidden, s.name supplier, u.full_name by_name,"
             " coalesce(sb.qty,0) balance FROM expired_register r JOIN items i ON i.id=r.item_id AND i.org_id=r.org_id"
             " LEFT JOIN suppliers s ON s.id=r.supplier_id AND s.org_id=r.org_id LEFT JOIN users u ON u.id=r.set_aside_by"
             " LEFT JOIN stock_balances sb ON sb.org_id=r.org_id AND sb.branch_id=r.branch_id AND sb.item_id=r.item_id AND sb.batch_key=r.batch_id"
             " WHERE r.org_id=? AND r.branch_id=? AND r.undone_at IS NULL")


def _rows(db: Database, ctx: Context, more: str = "", args: tuple = (), *, on_paper: bool = False) -> list[dict]:
    """Rows of the register as the screens read them. An item hidden from this person has no name, but on paper."""
    out = []
    for r in db.all(_REGISTER + more + " ORDER BY r.set_aside_at, r.rowid", (ctx.org_id, ctx.branch_id, *args)):
        d = dict(r)
        if d.pop("hidden") and not on_paper and not ctx.can("items.hidden"):
            d.update(name_en="صنف مخفي", name_ar="صنف مخفي")
        out.append(d)
    return out


def board(db: Database, ctx: Context) -> dict:
    """The whole screen: what has expired and is not in the register yet, what is in it and nobody was asked for, the requests that
    wait, what ends this month and the next, and each supplier's share of the month."""
    ctx.require("inventory.read")
    ctx.require("purchases.read")
    from ..inventory.expired_bulk import _expired_rows
    from ..purchasing.service import lot_receipts
    from ..reports import expiry as exp
    from .returns import MAX_LINES
    today, names = local_today(), _names(db, ctx)
    kept, waiting = held(db, ctx), []
    for lot in _expired_rows(db, ctx, today):
        for p in _parts(db, ctx, lot, kept.get(lot["batch_id"], {})):
            waiting.append({**{k: lot[k] for k in ("item_id", "batch_id", "name_en", "name_ar", "pack_size", "base_unit_name", "expiry_date")}, **p,
                            # the maker's number is known when this program bought the lot; the move brought the old program's own counter
                            "box_batch": lot["batch_no"] if p["line_id"] else "", **_day_state(lot["expiry_date"], today)})
    _papers_of(db, ctx, waiting, names)
    waiting.sort(key=_turn)
    end = exp.horizon_end(today, 1)
    cond, args = exp._where("near", today, end, None)
    coming = [dict(r) for r in db.all(exp._COLS + exp._FROM + cond + exp._ORDER["near"], (*exp._base(ctx), *args))]
    rows = _rows(db, ctx, " AND r.request_id IS NULL")
    asked = _requests(db, ctx, today)
    of_line: dict[str, dict[str, int]] = {}                                             # lot: what stands of each invoice's units
    stuck: dict[str, bool] = {}
    for r in (*rows, *(x for q in asked if not q["closed"] for x in q["rows"])):      # somebody wrote them off, or counted fewer, since
        mine, line = kept.get(r["batch_id"], {}), r["purchase_line_id"] or ""
        if r["batch_id"] not in of_line:
            of_line[r["batch_id"]] = got = {x["line_id"]: x["on_shelf"] for x in lot_receipts(db, ctx, ctx.branch_id, r["item_id"], r["batch_id"]) if _traced(x)}
            got[""] = r["balance"] - sum(got.values())                                   # what no invoice of this program brought
        r["short"] = r["balance"] < sum(mine.values()) or of_line[r["batch_id"]].get(line, 0) < mine.get(line, 0)
        if r["batch_id"] not in stuck:                                                   # the pack was corrected after the row was written
            stuck[r["batch_id"]] = repack.lot_before_correction(db, ctx.org_id, r["item_id"], r["batch_id"])
        r["blocked"] = stuck[r["batch_id"]]
    return {"enabled": enabled(db, ctx.org_id), "today": today.isoformat(), "rules": RULES, "longest": MAX_LINES, "waiting": waiting, "register": rows, "requests": asked,
            "coming": [{k: r[k] for k in ("item_id", "name_en", "name_ar", "pack_size", "base_unit_name", "expiry_date", "qty")} for r in coming],
            "share": _share(db, ctx, today, {x["supplier_id"] for x in (*waiting, *rows, *asked) if x["supplier_id"]}, names),
            "suppliers": sorted(({"id": i, "name": n} for i, n in names.items()), key=lambda s: s["name"] or "")}


# For a balance `sb`: more units than the register holds of its lot. What was put apart for the supplier keeps its balance until he takes it, and
# nobody is told to take it off the shelf again (24/12/2026).
STILL_ON_THE_SHELF = (" AND sb.qty>(SELECT coalesce(sum(r.qty_base),0) FROM expired_register r LEFT JOIN expired_requests q ON q.id=r.request_id AND q.org_id=r.org_id"
                      "  WHERE r.org_id=sb.org_id AND r.branch_id=sb.branch_id AND r.item_id=sb.item_id AND r.batch_id=sb.batch_key AND r.undone_at IS NULL"
                      "  AND q.closed_at IS NULL)")


def to_ask(db: Database, org_id: str, today: date) -> tuple[int, str | None]:
    """For the bell: how many expired lots can still be asked for in time and have units that are not in the register, and the last day of
    the nearest."""
    last = f"date(b.expiry_date,'+{RULES['request_days']} days')"
    r = db.one(f"SELECT count(*) n, min({last}) first FROM stock_balances sb JOIN batches b ON b.id=sb.batch_key AND b.org_id=sb.org_id WHERE sb.org_id=? AND sb.qty>0"
               f" AND coalesce(b.owner,'pharmacy')='pharmacy' AND {LAST_DAY}<? AND {last}>=?"
               + STILL_ON_THE_SHELF,
               (org_id, today.isoformat(), max(today.isoformat(), RULES["starts"])))
    return r["n"], r["first"]


def _requests(db: Database, ctx: Context, today: date, request_id: str | None = None, *, on_paper: bool = False) -> list[dict]:
    """The requests that wait, the oldest first, and the last twenty that ended; or the one named."""
    sql = ("SELECT q.*, s.name supplier, t.return_no FROM expired_requests q JOIN suppliers s ON s.id=q.supplier_id AND s.org_id=q.org_id"
           " LEFT JOIN supplier_returns t ON t.id=q.return_id AND t.org_id=q.org_id WHERE q.org_id=? AND q.branch_id=? AND q.cancelled_at IS NULL")
    if request_id:
        found = db.all(sql + " AND q.id=?", (ctx.org_id, ctx.branch_id, request_id))
    else:
        found = [*db.all(sql + " AND q.closed_at IS NULL ORDER BY q.requested_on, q.request_no", (ctx.org_id, ctx.branch_id)),
                 *db.all(sql + " AND q.closed_at IS NOT NULL ORDER BY q.closed_at DESC LIMIT 20", (ctx.org_id, ctx.branch_id))]
    out = []
    for q in map(dict, found):
        due = date.fromisoformat(q["requested_on"]) + timedelta(days=RULES["take_days"])
        out.append({**{k: q[k] for k in ("id", "request_no", "supplier_id", "supplier", "requested_on", "received_on", "receipt_no", "return_id", "return_no")},
                    "closed": q["closed_at"] is not None, "due": due.isoformat(), "days_left": (due - today).days,
                    "rows": _rows(db, ctx, " AND r.request_id=?", (q["id"],), on_paper=on_paper)})
    return out


def _share(db: Database, ctx: Context, today: date, suppliers: set[str], names: dict[str, str]) -> list[dict]:
    """Article 7: up to 3% of the month's purchases by the supplier's invoices. What was bought from each this month, its 3%, and
    what of it the month's expired returns have used. Money, so only for whoever sees the suppliers' values."""
    if not suppliers or not (ctx.can("costs.read") or ctx.can("suppliers.pay")):
        return []
    from ..core.clock import local_day_bounds
    month, first = today.strftime("%Y-%m"), local_day_bounds(today.replace(day=1))[0]
    ids = json.dumps(sorted(suppliers))
    day = paper_day_sql("invoice_date", "approved_at")
    bought = {r["supplier_id"]: r["n"] for r in db.all(
        f"SELECT supplier_id, sum(coalesce(computed_total, declared_total, 0)) n FROM purchase_invoices WHERE org_id=? AND status='approved'"
        f" AND supplier_id IN (SELECT value FROM json_each(?)) AND substr({day},1,7)=? GROUP BY 1", (ctx.org_id, ids, month))}
    used = {r["supplier_id"]: r["n"] for r in db.all(
        "SELECT t.supplier_id, sum(l.qty_base*l.unit_value+coalesce(l.tax_value,0)) n FROM supplier_returns t JOIN supplier_return_lines l ON l.return_id=t.id"
        " WHERE t.org_id=? AND t.created_at>=? AND l.reason='expired' AND t.supplier_id IN (SELECT value FROM json_each(?)) GROUP BY 1",
        (ctx.org_id, first, ids))}
    return [{"supplier_id": s, "supplier": names.get(s), "month": month, "bought": bought.get(s, 0), "share": bought.get(s, 0) * RULES["share_bp"] // 10000,
             "used": used.get(s, 0)} for s in sorted(suppliers, key=lambda s: -bought.get(s, 0))]


# ------------------------------------------------------------------------------------------------------- 1. put it apart
def _day(v, what: str) -> str:
    try:
        return date.fromisoformat(str(v)).isoformat()
    except ValueError:
        raise ValidationFailed(f"{what} غير صحيح") from None


def set_aside(db: Database, ctx: Context, lines) -> dict:
    """Writes what was put apart in the register: [{batch_id, qty_base, line_id | supplier_id, invoice_no, invoice_date, box_batch}].
    What each lot still has is counted again here, so a second press writes nothing twice."""
    _open_for(db, ctx, "inventory.count")
    if not isinstance(lines, list) or not lines or len(lines) > MAX_ROWS or not all(isinstance(x, dict) for x in lines):
        raise ValidationFailed("اختر ما عزلته أولًا")
    from ..inventory.expired_bulk import _expired_rows
    today, made = local_today(), []
    with db.transaction():
        for ln in lines:
            batch_id, qty, line_id = str(ln.get("batch_id") or ""), ln.get("qty_base"), ln.get("line_id") or None
            lot = next(iter(_expired_rows(db, ctx, today, [batch_id])), None)
            if not lot:
                raise Conflict("تشغيلة من المختار لم يعد لها رصيد منتهٍ. حدّث الشاشة", code="expired_lot_changed")
            name = lot["name_en"] or lot["name_ar"]
            box = str(ln.get("box_batch") or "").strip()[:40]
            if not box:
                raise ValidationFailed(f"«{name}»: اكتب رقم التشغيلة المطبوع على العلبة", code="box_batch_required", details={"batch_id": batch_id})
            if not isinstance(qty, int) or isinstance(qty, bool) or qty <= 0:
                raise ValidationFailed(f"«{name}»: الكمية غير صحيحة")
            if repack.lot_before_correction(db, ctx.org_id, lot["item_id"], batch_id):
                raise Conflict(_stuck(name, WRITE_OFF), code="pack_corrected_after", details={"batch_id": batch_id})
            parts = _parts(db, ctx, lot, held(db, ctx).get(batch_id, {}))
            part = next((p for p in parts if p["line_id"] == line_id), None)
            if not part or qty > part["qty"]:
                raise Conflict(f"«{name}»: الكمية تغيّرت أو سُجّلت من قبل. حدّث الشاشة", code="expired_lot_changed", details={"batch_id": batch_id})
            if line_id:
                inv = db.one(f"SELECT invoice_no, {paper_day_sql('invoice_date', 'approved_at')} day FROM purchase_invoices WHERE id=? AND org_id=?",
                             (part["invoice_id"], ctx.org_id))
                supplier, no, day, source = part["supplier_id"], inv["invoice_no"], inv["day"], "program"
            else:
                supplier, no = ln.get("supplier_id") or None, str(ln.get("invoice_no") or "").strip()[:40] or None
                day = _day(ln["invoice_date"], "تاريخ الفاتورة") if ln.get("invoice_date") else None
                source = "archive" if ln.get("source") == "archive" else "typed"
                if supplier and not db.one("SELECT 1 FROM suppliers WHERE id=? AND org_id=?", (str(supplier), ctx.org_id)):
                    raise NotFound("المورد غير موجود")
            rid = new_id()
            db.execute("INSERT INTO expired_register (id, org_id, branch_id, item_id, batch_id, qty_base, expiry_date, box_batch, supplier_id,"
                       " purchase_line_id, invoice_no, invoice_date, source, set_aside_by) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (rid, ctx.org_id, ctx.branch_id, lot["item_id"], batch_id, qty, lot["expiry_date"], box, supplier, line_id, no, day, source, ctx.user_id))
            made.append(rid)
        audit.record(db, ctx, "expired.set_aside", "branch", ctx.branch_id, after={"rows": made, "count": len(made)})
    return {"rows": made}


def undo(db: Database, ctx: Context, row_id: str) -> dict:
    """A row written by mistake goes out of the register: the one who wrote it, or who may make a return; never after it was asked for."""
    _open_for(db, ctx, "inventory.count")
    with db.transaction():
        r = db.one("SELECT * FROM expired_register WHERE id=? AND org_id=? AND branch_id=? AND undone_at IS NULL", (row_id, ctx.org_id, ctx.branch_id))
        if not r:
            raise NotFound("السطر غير موجود في السجل")
        if r["request_id"]:
            raise Conflict("السطر داخل طلب: ألغِ الطلب أولًا", code="expired_row_asked")
        if r["set_aside_by"] != ctx.user_id:
            ctx.require("purchases.approve")
        db.execute("UPDATE expired_register SET undone_by=?, undone_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=? AND org_id=?", (ctx.user_id, row_id, ctx.org_id))
        audit.record(db, ctx, "expired.undo", "expired_register", row_id, before={"batch_id": r["batch_id"], "qty": r["qty_base"], "box_batch": r["box_batch"]})
    return {"ok": True}


# --------------------------------------------------------------------------------------------------- 2. ask the supplier
def ask(db: Database, ctx: Context, supplier_id, rows, requested_on=None) -> dict:
    """One numbered request to one supplier, of rows of the register nobody was asked for."""
    _open_for(db, ctx, "purchases.approve")
    today = local_today()
    day = _day(requested_on, "تاريخ الطلب") if requested_on else today.isoformat()
    if day > today.isoformat():
        raise ValidationFailed("تاريخ الطلب بعد النهارده")
    from .returns import MAX_LINES                 # his receipt is one return: a longer request could never be received
    if not isinstance(rows, list) or not rows or not all(isinstance(x, str) for x in rows):
        raise ValidationFailed("اختر أصناف الطلب أولًا")
    if len(rows) > MAX_LINES:
        raise ValidationFailed(f"الطلب الواحد حتى {MAX_LINES} سطر: اعمل أكثر من طلب", code="request_too_long")
    with db.transaction():
        if not db.one("SELECT 1 FROM suppliers WHERE id=? AND org_id=?", (str(supplier_id or ""), ctx.org_id)):
            raise NotFound("المورد غير موجود")
        found = _rows(db, ctx, " AND r.request_id IS NULL AND r.supplier_id=? AND r.id IN (SELECT value FROM json_each(?))", (supplier_id, json.dumps(rows)))
        if len(found) != len(set(rows)):
            raise Conflict("سطر من المختار دخل طلبًا آخر أو تغيّر مورده. حدّث الشاشة", code="expired_row_asked")
        ended = db.one(f"SELECT max({LAST_DAY}) d FROM expired_register r JOIN batches b ON b.id=r.batch_id AND b.org_id=r.org_id WHERE r.org_id=?"
                       " AND r.id IN (SELECT value FROM json_each(?))", (ctx.org_id, json.dumps(rows)))["d"]
        if ended and day < ended:                      # the days of the request are counted from it, and the papers carry it
            raise ValidationFailed(f"تاريخ الطلب قبل انتهاء صلاحية صنف منه ({ended[8:10]}/{ended[5:7]}/{ended[:4]})", code="asked_before_expiry")
        for r in found:                                # the pack was corrected after the row was written: its receipt would be refused
            if repack.lot_before_correction(db, ctx.org_id, r["item_id"], r["batch_id"]):
                raise Conflict(_stuck(r["name_en"] or r["name_ar"], f"أخرجها من السجل، ثم {WRITE_OFF}"), code="pack_corrected_after", details={"row": r["id"]})
        key = (ctx.org_id, ctx.branch_id)
        db.execute("INSERT INTO branch_counters (org_id, branch_id, kind, next_no) VALUES (?,?,'expired_request',1) ON CONFLICT(org_id, branch_id, kind) DO NOTHING", key)
        no = db.one("SELECT next_no FROM branch_counters WHERE org_id=? AND branch_id=? AND kind='expired_request'", key)["next_no"]
        db.execute("UPDATE branch_counters SET next_no=next_no+1 WHERE org_id=? AND branch_id=? AND kind='expired_request'", key)
        qid = new_id()
        db.execute("INSERT INTO expired_requests (id, org_id, branch_id, request_no, supplier_id, requested_on, created_by) VALUES (?,?,?,?,?,?,?)",
                   (qid, *key, no, supplier_id, day, ctx.user_id))
        db.execute("UPDATE expired_register SET request_id=? WHERE org_id=? AND id IN (SELECT value FROM json_each(?))", (qid, ctx.org_id, json.dumps(rows)))
        audit.record(db, ctx, "expired.request", "expired_request", qid, after={"no": no, "supplier": supplier_id, "rows": len(found), "day": day})
    return {"id": qid, "request_no": no}


def _waiting_request(db: Database, ctx: Context, request_id: str) -> dict:
    q = db.one("SELECT * FROM expired_requests WHERE id=? AND org_id=? AND branch_id=? AND cancelled_at IS NULL", (request_id, ctx.org_id, ctx.branch_id))
    if not q:
        raise NotFound("الطلب غير موجود")
    if q["closed_at"]:
        raise Conflict("الطلب ده اتقفل قبل كده", code="expired_request_closed")
    return dict(q)


def cancel(db: Database, ctx: Context, request_id: str) -> dict:
    """The request is dropped and its rows wait in the register again. Its number is not used again."""
    _open_for(db, ctx, "purchases.approve")
    with db.transaction():
        q = _waiting_request(db, ctx, request_id)
        db.execute("UPDATE expired_register SET request_id=NULL WHERE org_id=? AND request_id=?", (ctx.org_id, request_id))
        db.execute("UPDATE expired_requests SET cancelled_by=?, cancelled_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=? AND org_id=?",
                   (ctx.user_id, request_id, ctx.org_id))
        audit.record(db, ctx, "expired.request_cancel", "expired_request", request_id, before={"no": q["request_no"], "supplier": q["supplier_id"]})
    return {"ok": True}


# ------------------------------------------------------------------------------------------------------- 3. he took them
def received(db: Database, ctx: Context, request_id: str, received_on, receipt_no, lines) -> dict:
    """What the supplier took, by his receipt: [{id, taken, box_value}]. What he took leaves the stock and his account by the
    supplier's return; what he left goes back to the list of the expired. `box_value` None: at the price of his own invoice; zero:
    he took it and paid nothing for it."""
    _open_for(db, ctx, "purchases.approve")
    from . import returns
    day, no = _day(received_on, "تاريخ الإيصال"), str(receipt_no or "").strip()[:40]
    if not isinstance(lines, list) or not all(isinstance(x, dict) and isinstance(x.get("id"), str) for x in lines):
        raise ValidationFailed("اكتب ما استلمته الشركة من كل صنف")
    with db.transaction():
        q = _waiting_request(db, ctx, request_id)
        if not q["requested_on"] <= day <= local_today().isoformat():
            raise ValidationFailed("تاريخ الإيصال لازم يكون من يوم الطلب لحد النهارده")
        rows, said = {r["id"]: r for r in _rows(db, ctx, " AND r.request_id=?", (request_id,))}, {x["id"]: x for x in lines}
        if set(said) != set(rows):
            raise ValidationFailed("اكتب ما استلمته الشركة من كل صنف في الطلب، وصفر لما لم تستلمه")
        back = []
        for i, r in rows.items():
            taken, value = said[i].get("taken"), said[i].get("box_value")
            if not isinstance(taken, int) or isinstance(taken, bool) or not 0 <= taken <= r["qty_base"]:
                raise ValidationFailed(f"«{r['name_en'] or r['name_ar']}»: الكمية المستلمة غير صحيحة")
            db.execute("UPDATE expired_register SET taken_base=? WHERE id=? AND org_id=?", (taken, i, ctx.org_id))
            if taken:
                back.append({"item_id": r["item_id"], "batch_id": r["batch_id"], "qty_base": taken, "reason": "expired", "purchase_line_id": r["purchase_line_id"],
                             # a zero is what his receipt says of a box he took and did not pay for: that is the reason of it
                             **({"box_value": value, "zero_reason": f"لم يحسبها المورد في إيصاله رقم {no}"} if value is not None else {})})
        if back and not no:
            raise ValidationFailed("اكتب رقم إيصال الشركة")
        made = returns.create(db, ctx, q["supplier_id"], back, note=f"طلب مرتجع منتهي رقم {q['request_no']}، إيصال {no}", leftovers=True) if back else None
        db.execute("UPDATE expired_requests SET received_on=?, receipt_no=?, return_id=?, closed_by=?, closed_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')"
                   " WHERE id=? AND org_id=?", (day, no or None, made["id"] if made else None, ctx.user_id, request_id, ctx.org_id))
        audit.record(db, ctx, "expired.received", "expired_request", request_id,
                     after={"no": q["request_no"], "receipt": no, "day": day, "taken": {i: said[i]["taken"] for i in rows}, "return_id": made["id"] if made else None})
    return {"ok": True, "return_id": made["id"] if made else None, "return_no": made.get("return_no") if made else None}


# ------------------------------------------------------------------------------------------------------------- on paper
def paper(db: Database, ctx: Context, request_id: str) -> dict:
    ctx.require("purchases.read")
    found = _requests(db, ctx, local_today(), request_id, on_paper=True)
    if not found:
        raise NotFound("الطلب غير موجود")
    return found[0]


def register(db: Database, ctx: Context, date_from, date_to) -> list[dict]:
    """The register as the inspector reads it: what was put apart between two days, and what became of it."""
    from ..core.clock import local_day_bounds
    ctx.require("inventory.read")
    ctx.require("purchases.read")
    a, b = date.fromisoformat(_day(date_from, "التاريخ")), date.fromisoformat(_day(date_to, "التاريخ"))
    if b < a:
        raise ValidationFailed("اختر الفترة")
    rows = _rows(db, ctx, " AND r.set_aside_at>=? AND r.set_aside_at<?", (local_day_bounds(a)[0], local_day_bounds(b)[1]), on_paper=True)
    asked = {r["id"]: r for r in db.all("SELECT id, request_no, requested_on, received_on, receipt_no FROM expired_requests WHERE org_id=? AND branch_id=?",
                                        (ctx.org_id, ctx.branch_id))}
    day = {r["id"]: r["day"] for r in db.all("SELECT id, pharmacy_day(set_aside_at) day FROM expired_register WHERE org_id=? AND id IN"
                                            " (SELECT value FROM json_each(?))", (ctx.org_id, json.dumps([r["id"] for r in rows])))}
    return [{**r, "day": day[r["id"]], **{k: asked[r["request_id"]][k] if r["request_id"] else None for k in ("request_no", "requested_on", "received_on", "receipt_no")}}
            for r in rows]
