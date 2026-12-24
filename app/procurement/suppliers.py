"""Suppliers: company or warehouse (they differ for taxes), account balance, payments,
and the shortages list."""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction
from math import floor

from ..catalog import repack
from ..core import audit, notify
from ..core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from ..core.expiry_rules import LAST_DAY
from ..core.permissions import Context
from ..db import Database, new_id
from ..inventory.service import PHARMACY_OWNED
from ..sales import cash
from ..core.clock import STAMP, local_day_bounds, local_today, pharmacy_tz
from .service import OWN_LOT

TYPES = ("company", "warehouse", "distributor", "other")


def balance(db: Database, org_id: str, supplier_id: str) -> int:
    """What the pharmacy owes the supplier (piasters)."""
    return db.one("SELECT coalesce(sum(amount),0) b FROM supplier_ledger WHERE org_id=? AND supplier_id=?",
                  (org_id, supplier_id))["b"]


def listing(db: Database, ctx: Context) -> list[dict]:
    ctx.require("suppliers.read")
    rows = db.all("SELECT s.*, coalesce((SELECT sum(amount) FROM supplier_ledger l WHERE l.supplier_id=s.id),0) balance,"
                  " (SELECT max(invoice_date) FROM purchase_invoices p WHERE p.supplier_id=s.id AND p.status='approved') last_invoice"
                  " FROM suppliers s WHERE s.org_id=? ORDER BY s.is_active DESC, s.name", (ctx.org_id,))
    out = [dict(r) for r in rows]
    if not ctx.can("suppliers.pay") and not ctx.can("costs.read"):
        for r in out:
            r.pop("balance", None)
    return out


def update(db: Database, ctx: Context, sid: str, data: dict) -> dict:
    ctx.require("suppliers.write")
    row = db.one("SELECT * FROM suppliers WHERE id=? AND org_id=?", (sid, ctx.org_id))
    if not row:
        raise NotFound("المورد غير موجود")
    changes = {}
    if "supplier_type" in data:
        if data["supplier_type"] not in TYPES:
            raise ValidationFailed("النوع غير صحيح")
        changes["supplier_type"] = data["supplier_type"]
    for k in ("phone", "payment_terms"):
        if k in data:
            changes[k] = (str(data[k] or "").strip() or None)
    if "name" in data and not str(data["name"] or "").strip():
        raise ValidationFailed("اكتب اسم المورد")          # was ignored silently (review c-purchasing 16)
    if "name" in data:
        from ..catalog.normalize import normalize_text
        changes["name"] = str(data["name"]).strip()
        changes["name_norm"] = normalize_text(changes["name"])
    if "is_active" in data:
        changes["is_active"] = int(bool(data["is_active"]))
    if changes:
        with db.transaction():
            try:
                db.execute(f"UPDATE suppliers SET {', '.join(f'{k}=?' for k in changes)} WHERE id=?", (*changes.values(), sid))
            except Exception as e:
                if "UNIQUE" in str(e):                   # renamed onto another supplier's name
                    raise Conflict("يوجد مورد بالاسم نفسه") from e
                raise
            audit.record(db, ctx, "supplier.update", "supplier", sid, before={k: row[k] for k in changes}, after=changes)
    return account(db, ctx, sid)


def account(db: Database, ctx: Context, sid: str) -> dict:
    ctx.require("suppliers.read")
    s = db.one("SELECT * FROM suppliers WHERE id=? AND org_id=?", (sid, ctx.org_id))
    if not s:
        raise NotFound("المورد غير موجود")
    out = dict(s)
    out["invoices"] = [dict(r) for r in db.all(
        "SELECT id, invoice_no, invoice_date, status, computed_total, declared_total FROM purchase_invoices"
        " WHERE org_id=? AND supplier_id=? ORDER BY coalesce(invoice_date, created_at) DESC LIMIT 100", (ctx.org_id, sid))]
    money = ctx.can("suppliers.pay") or ctx.can("costs.read")
    if not money:
        # the invoice's cost is the supplier's price, the same thing the balance is hidden for (review M-039)
        for inv in out["invoices"]:
            inv.pop("computed_total", None)
            inv.pop("declared_total", None)
    if money:
        out["balance"] = balance(db, ctx.org_id, sid)
        out["ledger"] = [dict(r) for r in db.all(
            "SELECT l.amount, l.kind, l.note, l.created_at, l.ref_id, u.full_name by_name FROM supplier_ledger l"
            " LEFT JOIN users u ON u.id=l.created_by WHERE l.org_id=? AND l.supplier_id=? ORDER BY l.created_at DESC LIMIT 200",
            (ctx.org_id, sid))]
    return out


PAY_METHODS = {"drawer": "نقدًا من الخزينة", "cash": "نقدًا من خارج الخزينة", "bank": "تحويل بنكي",
               "cheque": "شيك", "wallet": "إنستاباي / محفظة"}


TWICE_WITHIN = timedelta(hours=24)


def _paid_already(db: Database, org_id: str, sid: str, amount: int, ref: str | None) -> dict | None:
    """The last payment of this very sum to this supplier within a day, and what is known of it. Two cheques, or two transfers, with
    two numbers are two payments."""
    r = db.one("SELECT l.id, l.created_at, l.pay_method, u.full_name by_name, a.name place FROM supplier_ledger l LEFT JOIN users u ON u.id=l.created_by"
               " LEFT JOIN money_movements m ON m.org_id=l.org_id AND m.ref_type='supplier_ledger' AND m.ref_id=l.id AND m.kind='supplier_payment'"
               " LEFT JOIN money_accounts a ON a.id=m.account_id AND a.org_id=l.org_id"
               " WHERE l.org_id=? AND l.supplier_id=? AND l.kind='payment' AND l.amount=? AND l.created_at>=? AND (l.pay_ref IS NULL OR ? IS NULL OR l.pay_ref=?)"
               " ORDER BY l.created_at DESC, l.rowid DESC LIMIT 1", (org_id, sid, -amount, (datetime.now(timezone.utc) - TWICE_WITHIN).strftime(STAMP), ref, ref))
    return dict(r) if r else None


def _paid_how(method: str, place: str | None) -> str:
    """How it was paid, as he reads it: cash out of the main treasury is not «outside the drawer» with no name."""
    return f"نقدًا من {place}" if place and method == "cash" else PAY_METHODS.get(method, "")


def pay_from(db: Database, ctx: Context, sid: str, amount: int, source: str | None, *, method: str = "",
             note: str | None = None, ref: str | None = None, ref_id: str | None = None, second_of: str | None = None,
             second_why: str | None = None) -> str:
    """A payment out of a money place (the drawer, the treasury, another account, or outside the program for the
    owner), inside the caller's transaction: the supplier's ledger and the money place move together. Returns the
    ledger row id. Used by the payments screen and by a purchase invoice paid at approval."""
    from ..finance import money
    ctx.require("suppliers.pay")
    src, place = money.check_source(db, ctx, source or money.OUTSIDE), None
    if src == money.DRAWER:
        method = "drawer"
    elif src == money.OUTSIDE:
        method = method if method in ("cash", "cheque") else "cash"
    else:
        kind = money.get_account(db, ctx, src)["kind"] if ctx.can("cash.see_expected") else "other"
        method = method if method == "cheque" else {"bank": "bank", "wallet": "wallet"}.get(kind, "cash")
        place = db.one("SELECT name FROM money_accounts WHERE id=? AND org_id=?", (src, ctx.org_id))["name"]       # the one he chose by this name
    with db.transaction():
        pay(db, ctx, sid, amount, method, note, ref, ref_id=ref_id, second_of=second_of, second_why=second_why, place=place)
        lid = db.one("SELECT id FROM supplier_ledger WHERE org_id=? AND supplier_id=? AND kind='payment'"
                     " ORDER BY rowid DESC LIMIT 1", (ctx.org_id, sid))["id"]
        if src not in (money.DRAWER, money.OUTSIDE):
            name = db.one("SELECT name FROM suppliers WHERE id=? AND org_id=?", (sid, ctx.org_id))["name"]
            money.pay_out(db, ctx, src, amount, "supplier_payment", ref_type="supplier_ledger", ref_id=lid,
                          note=f"دفع للمورد {name}")
    return lid


def pay(db: Database, ctx: Context, sid: str, amount: int, method: str, note: str | None = None,
        ref: str | None = None, *, ref_id: str | None = None, second_of: str | None = None, second_why: str | None = None,
        place: str | None = None) -> dict:
    """A payment to the supplier. 'drawer' takes it out of today's cash drawer (needs an open shift);
    the others are paid from outside the drawer (bank, cheque number in ref, owner's pocket).
    `second_of`: the payment of the same sum within a day that the person was shown, and this is another one; `second_why`: why.
    `place`: the money place it leaves, by its name."""
    ctx.require("suppliers.pay")
    if method == "outside":                      # older screens
        method = "cash"
    if not isinstance(amount, int) or isinstance(amount, bool) or amount <= 0:      # true is not 1 piastre
        raise ValidationFailed("المبلغ غير صحيح")
    if method not in PAY_METHODS:
        raise ValidationFailed("اختر طريقة الدفع")
    ref = (str(ref or "").strip()[:60]) or None
    if method == "cheque" and not ref:
        raise ValidationFailed("اكتب رقم الشيك")
    s = db.one("SELECT name FROM suppliers WHERE id=? AND org_id=?", (sid, ctx.org_id))
    if not s:
        raise NotFound("المورد غير موجود")
    with db.transaction():
        # U2-0: paying more than the pharmacy owes is refused; an advance payment is a rare real exception
        # (owner / manager, with the reason written in the note). Read under the write lock.
        due = balance(db, ctx.org_id, sid)
        advance = amount > due
        # the unusual passes only with a confirmation and a written reason (OWNER_RULES section 7): the same sum again within a day, from this
        # screen or from another device, is most often the same payment. One made with an invoice's approval belongs to its invoice.
        first = None if ref_id else _paid_already(db, ctx.org_id, sid, amount, ref)
        why = second_why.strip()[:200] if first and isinstance(second_why, str) else ""
        if first and (second_of != first["id"] or len(why) < 3):
            from ..printing.settings import fmt_when
            at = datetime.strptime(first["created_at"], STAMP).replace(tzinfo=timezone.utc).astimezone(pharmacy_tz())
            known = (f"يوم {fmt_when(at)}", _paid_how(first["pay_method"], first["place"]), f"سجّلها {first['by_name']}" if first["by_name"] else "")
            raise Conflict(f"سُجّلت لهذا المورد دفعة بالمبلغ نفسه ({amount / 100:,.2f} ج): {'، '.join(x for x in known if x)}. لو هذه دفعة أخرى اكتب السبب",
                           code="payment_twice", details={"payment_id": first["id"], "amount": amount})
        if advance:
            if not ctx.allowed("suppliers.pay_advance"):      # the owner or a manager can approve it on the screen
                raise Forbidden(f"المبلغ ({amount / 100:,.2f} ج) أكبر من المستحق للمورد ({max(due, 0) / 100:,.2f} ج)",
                                code="approval_required", details={"permission": "suppliers.pay_advance",
                                                                   "label": "دفعة مقدمة للمورد", "balance": due, "amount": amount})
            if len((note or "").strip()) < 3:
                raise ValidationFailed("الدفع أكبر من المستحق: اكتب السبب في الملاحظة", code="reason_required")
        lid = new_id()
        db.execute("INSERT INTO supplier_ledger (id, org_id, supplier_id, amount, kind, ref_id, note, created_by, pay_method, pay_ref)"
                   " VALUES (?,?,?,?,'payment',?,?,?,?,?)", (lid, ctx.org_id, sid, -amount, ref_id,
                                                            " — ".join(x for x in ((note or "").strip(), why) if x)[:200] or _paid_how(method, place),
                                                            ctx.user_id, method, ref))
        if method == "drawer":
            cash.record(db, ctx, -amount, "payout", lid, f"دفع للمورد {s['name']}")
        audit.record(db, ctx, "supplier.payment", "supplier", sid, after={"amount": amount, "method": method, "ref": ref,
                                                                    "advance": advance, "balance_before": due,
                                                                    "approved_by": ctx.approver_id, **({"second_of": first["id"], "why": why} if first else {})})
        how = _paid_how(method, place) + (f" {ref}" if ref else "")
        if first:
            notify.emit(db, ctx, "supplier_payment_twice", "warning", f"دفعة ثانية بالمبلغ نفسه خلال يوم: {amount / 100:,.2f} ج إلى {s['name']}",
                        f"{how}. السبب: {why}", "supplier", sid)
        else:
            notify.emit(db, ctx, "supplier_payment", "info", f"دفع {amount / 100:,.2f} ج إلى {s['name']}", how, "supplier", sid)
    if not ctx.can("suppliers.read"):
        # the payment is saved: answer with what this person may see, never a 403 after the commit,
        # which freed the retry key and let the same click pay a second time (#324 S6)
        return {"ok": True, "supplier_id": sid, "payment_id": lid, "amount": amount, "method": method}
    return account(db, ctx, sid)


def _entries(db: Database, org_id: str, sid: str | None = None) -> list[dict]:
    """Ledger rows with the date that counts for the account: a purchase on its invoice date,
    everything else on the local day it was recorded."""
    from ..sales.service import _local_date
    rows = db.all(
        "SELECT l.*, p.invoice_no, p.invoice_date, u.full_name by_name, s.name supplier, s.supplier_type FROM supplier_ledger l"
        " JOIN suppliers s ON s.id=l.supplier_id LEFT JOIN purchase_invoices p ON p.id=l.ref_id AND l.kind IN ('purchase','adjustment')"
        " LEFT JOIN users u ON u.id=l.created_by WHERE l.org_id=?" + (" AND l.supplier_id=?" if sid else ""),
        (org_id, sid) if sid else (org_id,))
    out = []
    for r in rows:
        d = dict(r)
        d["day"] = (d["invoice_date"] if d["kind"] == "purchase" and d["invoice_date"] else _local_date(d["created_at"]).isoformat())
        out.append(d)
    out.sort(key=lambda d: (d["day"], d["created_at"]))
    return out


def _period(date_from: str, date_to: str) -> tuple[str, str]:
    try:
        d1, d2 = date.fromisoformat(date_from), date.fromisoformat(date_to)
    except (TypeError, ValueError):
        raise ValidationFailed("اختر الفترة (من / إلى)")
    if d2 < d1:
        raise ValidationFailed("تاريخ النهاية قبل البداية")
    return d1.isoformat(), d2.isoformat()


def _need_money(ctx: Context) -> None:
    if not (ctx.allowed("suppliers.pay") or ctx.allowed("costs.read")):
        ctx.require("suppliers.pay")


def statement(db: Database, ctx: Context, sid: str, date_from: str, date_to: str) -> dict:
    """Account statement for closing the month with the supplier: balance at the start, every
    invoice / return / payment (with how it was paid) in the period, totals, balance at the end."""
    _need_money(ctx)
    lo, hi = _period(date_from, date_to)
    s = db.one("SELECT id, name, supplier_type, phone, payment_terms FROM suppliers WHERE id=? AND org_id=?", (sid, ctx.org_id))
    if not s:
        raise NotFound("المورد غير موجود")
    rows = _entries(db, ctx.org_id, sid)
    opening = sum(r["amount"] for r in rows if r["day"] < lo)
    period = [r for r in rows if lo <= r["day"] <= hi]
    run, lines = opening, []
    for r in period:
        run += r["amount"]
        lines.append({"day": r["day"], "kind": r["kind"], "amount": r["amount"], "balance": run, "invoice_no": r["invoice_no"],
                      "ref_id": r["ref_id"], "note": r["note"], "pay_method": r["pay_method"], "pay_ref": r["pay_ref"], "by": r["by_name"]})
    tot = {k: sum(r["amount"] for r in period if r["kind"] == k) for k in ("purchase", "return", "payment")}
    # everything else is an adjustment on the account: an opening balance ('opening'), a recorded difference
    # ('adjustment') and an early-payment discount ('discount'). The closing balance already counted all of
    # them, so the adjustments line has to as well, or the statement does not add up (review 04/12, M-038).
    adjustments = sum(r["amount"] for r in period if r["kind"] not in tot)
    by_method: dict[str, int] = {}
    for r in period:
        if r["kind"] == "payment":
            k = r["pay_method"] or "unknown"
            by_method[k] = by_method.get(k, 0) - r["amount"]
    return {"supplier": dict(s), "from": lo, "to": hi, "opening": opening, "closing": run, "lines": lines,
            "purchases": tot["purchase"], "returns": -tot["return"], "payments": -tot["payment"],
            "adjustments": adjustments, "invoices": sum(1 for r in period if r["kind"] == "purchase"),
            "by_method": [{"method": k, "label": PAY_METHODS.get(k, "غير مسجلة"), "amount": v} for k, v in by_method.items()]}


def statements(db: Database, ctx: Context, date_from: str, date_to: str, supplier_type: str | None = None) -> dict:
    """All suppliers for one period (the monthly claims of companies and warehouses)."""
    _need_money(ctx)
    lo, hi = _period(date_from, date_to)
    if supplier_type and supplier_type not in TYPES:
        raise ValidationFailed("النوع غير صحيح")
    acc: dict[str, dict] = {}
    for r in _entries(db, ctx.org_id):
        if supplier_type and r["supplier_type"] != supplier_type:
            continue
        a = acc.setdefault(r["supplier_id"], {"supplier_id": r["supplier_id"], "name": r["supplier"], "type": r["supplier_type"],
                                              "opening": 0, "purchases": 0, "returns": 0, "payments": 0, "adjustments": 0, "invoices": 0})
        if r["day"] < lo:
            a["opening"] += r["amount"]
        elif r["day"] <= hi:
            k = {"purchase": "purchases", "return": "returns", "payment": "payments"}.get(r["kind"], "adjustments")
            a[k] += -r["amount"] if k in ("returns", "payments") else r["amount"]
            a["invoices"] += r["kind"] == "purchase"
    rows = []
    for a in acc.values():
        a["closing"] = a["opening"] + a["purchases"] - a["returns"] - a["payments"] + a["adjustments"]
        if a["opening"] or a["purchases"] or a["returns"] or a["payments"] or a["adjustments"]:
            rows.append(a)
    rows.sort(key=lambda a: -a["closing"])
    keys = ("opening", "purchases", "returns", "payments", "adjustments", "closing", "invoices")
    return {"from": lo, "to": hi, "rows": rows, "totals": {k: sum(a[k] for a in rows) for k in keys}}


# -------------------------------------------------------------------------- shortages
# ------------------------------------------------------------------ the shortage book's own note (night 05/12, P3)
# A shortage entry was a flag, a date and who pressed it: no note, no "how many", so the note lived in a WhatsApp
# group and the quantity in somebody's head. Both now sit with the shortage, in org_settings (no database change,
# ships through «تحديث»), and are printed with the list.
SHORTAGE_NOTES_KEY = "shortage_notes"
NOTE_MAX = 200
QTY_MAX = 100000


def _notes(db: Database, org_id: str) -> dict:
    r = db.one("SELECT value FROM org_settings WHERE org_id=? AND key=?", (org_id, SHORTAGE_NOTES_KEY))
    try:
        v = json.loads(r["value"]) if r else {}
    except (TypeError, ValueError):
        v = {}
    return v if isinstance(v, dict) else {}


def set_shortage_note(db: Database, ctx: Context, item_id: str, note, qty=None) -> dict | None:
    """What is written next to the shortage: a note and/or the quantity asked for. Empty note + no quantity
    clears it. items.write, the same permission that marks an item short."""
    ctx.require("items.write")
    return save_shortage_note(db, ctx, item_id, note, qty)


def save_shortage_note(db: Database, ctx: Context, item_id: str, note, qty=None,
                       *, book_parts: list | None = None) -> dict | None:
    """Save the visible note. Only the book passes its part boundaries; a manual edit resets them."""
    if note is not None and not isinstance(note, str):
        raise ValidationFailed("الملاحظة لازم تكون نص")      # a list or a flag is a mistake, not a note
    text = (note or "").strip()
    if len(text) > NOTE_MAX:
        raise ValidationFailed(f"الملاحظة أطول من {NOTE_MAX} حرف")
    q = None
    if isinstance(qty, str):
        qty = qty.strip()                                   # «   » is an empty box, and clears like one
    if qty not in (None, ""):
        from ..core.numbers import whole_number
        try:
            q = whole_number(qty)
        except (TypeError, ValueError):
            raise ValidationFailed("الكمية لازم رقم صحيح")
        if not 1 <= q <= QTY_MAX:
            raise ValidationFailed("الكمية لازم من 1 لـ 100000")
    it = db.one("SELECT hidden FROM items WHERE id=? AND org_id=?", (item_id, ctx.org_id))
    if not it or (it["hidden"] and not ctx.can("items.hidden")):         # review M-040: as the shortage list
        raise NotFound("الصنف غير موجود")
    with db.transaction():
        notes = _notes(db, ctx.org_id)
        before = notes.get(item_id)
        if isinstance(before, dict):
            before = {k: v for k, v in before.items() if k != "_book_parts"}
        saved = None
        if not text and q is None:
            notes.pop(item_id, None)
        else:
            saved = {"note": text or None, "qty": q, "at": local_today().isoformat(), "by": ctx.user_id}
            notes[item_id] = {**saved, "_book_parts": book_parts} if text and book_parts else saved
        db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?,?,?) ON CONFLICT(org_id, key)"
                   " DO UPDATE SET value=excluded.value",
                   (ctx.org_id, SHORTAGE_NOTES_KEY, json.dumps(notes, ensure_ascii=False)))
        audit.record(db, ctx, "item.shortage_note", "item", item_id, before=before, after=saved)
    return saved


def shortages(db: Database, ctx: Context, today: date | None = None) -> list[dict]:
    """Items to order: marked short by someone, at/below their reorder level, or sold out while
    they sold in the last 60 days."""
    ctx.require("inventory.read")
    day = today or local_today()
    since = local_day_bounds(day - timedelta(days=60))[0]
    # what was sold before an item's pack was corrected, in the units of today's pack: whole units to add to the ledger's own
    before = [(item_id, floor(more + Fraction(1, 2))) for (item_id, _), more in
              repack.sold_before(db, ctx, since, own_lots=PHARMACY_OWNED).items()]
    # stock: what can still be sold (expired lots are not on the shelf, as in the order plan); sold: this
    # branch's sales net of their returns and voids, read from the stock ledger like the order plan does. Both the pharmacy's own,
    # as in the plan (N5): the hospital's boxes hid that the pharmacy had none of its own left
    rows = db.all(
        "WITH st AS (SELECT sb.item_id, sum(sb.qty) - coalesce(sum(CASE WHEN b.expiry_date IS NOT NULL AND"
        f"  {LAST_DAY}<? THEN sb.qty ELSE 0 END),0) q, coalesce(sum(CASE WHEN b.expiry_date IS NOT NULL AND"
        f"  {LAST_DAY}<? THEN sb.qty ELSE 0 END),0) x FROM stock_balances sb LEFT JOIN batches b"
        "  ON b.id=nullif(sb.batch_key,'') WHERE sb.org_id=? AND sb.branch_id=?" + PHARMACY_OWNED + " AND sb.batch_key NOT IN"
        "  (SELECT batch_id FROM recall_matches WHERE org_id=? AND status='confirmed' AND batch_id IS NOT NULL) GROUP BY sb.item_id),"
        " w AS MATERIALIZED (SELECT m.item_id, m.qty_delta FROM stock_movements m" + OWN_LOT + " WHERE m.org_id=? AND +m.branch_id=?"
        "  AND m.movement_type IN ('sale','sale_return') AND m.created_at>=?" + PHARMACY_OWNED + "),"
        " sold AS (SELECT item_id, -sum(qty_delta) q FROM (SELECT item_id, qty_delta FROM w UNION ALL"
        "  SELECT json_extract(value,'$[0]'), -json_extract(value,'$[1]') FROM json_each(?)) GROUP BY item_id)"
        " SELECT i.id, i.name_en, i.name_ar, i.pack_size, i.base_unit_name, i.pack_unit_name, i.min_stock, i.max_stock,"
        "  i.shortage_at, i.location, i.public_price, coalesce(st.q,0) stock, coalesce(st.x,0) expired,"
        "  max(coalesce(sold.q,0),0) sold_60d"
        " FROM items i LEFT JOIN st ON st.item_id=i.id LEFT JOIN sold ON sold.item_id=i.id"
        " WHERE i.org_id=? AND i.status='active' AND i.is_service=0"
        + ("" if ctx.can("items.hidden") else " AND coalesce(i.hidden,0)=0") +       # review M-040, as search
        " AND (i.shortage_at IS NOT NULL OR (i.min_stock>0 AND coalesce(st.q,0)<=i.min_stock)"
        "  OR (coalesce(st.q,0)<=0 AND coalesce(sold.q,0)>0))"
        " ORDER BY i.shortage_at IS NULL, coalesce(sold.q,0) DESC LIMIT 500",
        (day.isoformat(), day.isoformat(), ctx.org_id, ctx.branch_id, ctx.org_id, ctx.org_id, ctx.branch_id, since, json.dumps(before), ctx.org_id))
    # one pass over the invoices for every item together: asked item by item inside the list's own query, it read all
    # the invoices once per item (3 seconds after four months of purchases, and more every month)
    last = {r["item_id"]: r["name"] for r in db.all(
        "SELECT pl.item_id, sp.name FROM purchase_invoices p JOIN purchase_invoice_lines pl ON pl.invoice_id=p.id"
        " JOIN suppliers sp ON sp.id=p.supplier_id WHERE p.org_id=? AND p.branch_id=? AND p.status='approved'"
        " AND pl.item_id IN (SELECT value FROM json_each(?)) ORDER BY p.approved_at, p.rowid",
        (ctx.org_id, ctx.branch_id, json.dumps([r["id"] for r in rows])))}
    out = []
    for r in rows:
        d = dict(r)
        d["reasons"] = [x for x, ok in (("marked", d["shortage_at"]), ("below_min", d["min_stock"] and d["stock"] <= d["min_stock"]),
                                        ("sold_out", d["stock"] <= 0 and d["sold_60d"] > 0)) if ok]
        target = d["max_stock"] or (d["min_stock"] * 2 if d["min_stock"] else d["sold_60d"] // 2)
        d["suggest_base"], d["last_supplier"] = max(0, (target or 0) - max(0, d["stock"])), last.get(d["id"])
        out.append(d)
    _last_purchase(db, ctx, out, today)
    notes, names = _notes(db, ctx.org_id), {}
    for d in out:                                   # what was written on the shortage, next to it
        n = notes.get(d["id"]) if isinstance(notes.get(d["id"]), dict) else {}
        d["note"], d["asked_qty"], d["note_at"] = n.get("note"), n.get("qty"), n.get("at")
        who = n.get("by")
        if who and who not in names:
            r = db.one("SELECT full_name FROM users WHERE id=?", (who,))
            names[who] = r["full_name"] if r else None
        d["note_by_name"] = names.get(who) if who else None
    return out


def _last_purchase(db: Database, ctx: Context, out: list[dict], today: date | None) -> None:
    """Owner 28/11: next to the last supplier, what the item came at last time (discount and pharmacist price),
    from the program's invoices and the moved E-Stock history alike. Costs only for who may read them."""
    if not out:
        return
    from .purchase_plan import _purchases
    sups = {r["id"]: dict(r) for r in db.all(
        "SELECT id, name, supplier_type, is_active FROM suppliers WHERE org_id=?", (ctx.org_id,))}
    try:
        last, _ = _purchases(db, ctx, today or local_today(), sups, {d["id"] for d in out})
    except Exception:                                   # never lose the shortages list over the history read
        last = {}
    see = ctx.can("costs.read")
    for d in out:
        rec = last.get(d["id"])
        if rec:
            d["last_supplier"] = rec.get("supplier")
        d["last_date"] = rec["date"] if rec else None
        d["last_discount_bp"] = rec.get("discount_bp") if rec and see else None
        d["last_net_price"] = rec.get("unit_net_price") if rec and see else None
