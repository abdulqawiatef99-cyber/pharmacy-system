"""Zero expired stock in one go (owner 10/12 and 15/12/2026: about 150 expired lots with a balance, zeroed one by one
from the item card).

One screen lists every expired lot that still has a balance, exactly the «expired» list of the expiry report
(`app/reports/expiry.py`: this branch, the pharmacy's own lots, hidden items only for a person who may see them).
The person ticks the lots, writes a reason, sees a preview (lots, items, units and the value at cost) and confirms.
The confirmation is ONE adjustment: every lot leaves stock through the ordinary path (`adjust.take`, movement
'damage', reason 'expired', ref_type 'manual_adjust' so every reader of a hand adjustment sees it as one), all in
one transaction with one audit row in the name of whoever ran it and one notice to the owner and managers.

Rules:
- a permission of its own (`inventory.expired_bulk_zero`), owner and manager by default, open/closed per person;
- a switch of its own, OFF by default, that only the owner opens (new stock work enters closed until the owner has
  tried it);
- nothing is ever deleted from the stock ledger or the audit log: it only adds movements;
- what was previewed is what is posted: each lot carries the quantity the screen showed, and a lot whose balance
  changed since (a sale, another adjustment, a double press after it was zeroed) refuses the whole adjustment;
- quantities are whole units, money whole piasters; every impossible entry is refused in clear Arabic.
"""
from __future__ import annotations

import json
from decimal import ROUND_HALF_UP, Decimal

from ..core import audit, notify
from ..core.errors import Conflict, Forbidden, ValidationFailed
from ..core.expiry_rules import LAST_DAY
from ..core.permissions import Context
from ..db import Database, new_id
from . import adjust, layers
from .service import no_cost

KEY = "expired_bulk_zero"
PERMISSION = "inventory.expired_bulk_zero"
MAX_LOTS = 2000           # far above a pharmacy's expired shelf; a list longer than this is not a real selection
REASON_MIN, REASON_MAX = 5, 200
EVENT = "stock.expired_bulk_zero"


# ------------------------------------------------------------------ the switch (owner only)
def enabled(db: Database, org_id: str) -> bool:
    r = db.one("SELECT value FROM org_settings WHERE org_id=? AND key=?", (org_id, KEY))
    try:
        return bool(r and json.loads(r["value"]).get("enabled") is True)
    except (ValueError, AttributeError):
        return False


def set_enabled(db: Database, ctx: Context, on) -> dict:
    ctx.require("settings.manage")
    if not ctx.is_owner:
        raise Forbidden("فتح وإغلاق «تصفير المنتهي جماعي» للمالك فقط", code="owner_only")
    if not isinstance(on, bool):
        raise ValidationFailed("اختر فتح الميزة أو إغلاقها", code="switch_invalid")
    with db.transaction():
        before = enabled(db, ctx.org_id)
        db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?,?,?) ON CONFLICT(org_id, key)"
                   " DO UPDATE SET value=excluded.value", (ctx.org_id, KEY, json.dumps({"enabled": on})))
        audit.record(db, ctx, "settings.expired_bulk_zero", "organization", ctx.org_id,
                     before={"enabled": before}, after={"enabled": on})
    return {"enabled": on}


def _require(db: Database, ctx: Context) -> None:
    ctx.require(PERMISSION)
    if not enabled(db, ctx.org_id):
        raise Conflict("«تصفير المنتهي جماعي» مغلق. يفتحه المالك من نفس الشاشة أولًا", code="expired_bulk_off")


# ------------------------------------------------------------------ what can be zeroed
def _today():
    from ..sales.service import local_today
    return local_today()


def _expired_rows(db: Database, ctx: Context, today, batch_ids: list[str] | None = None) -> list[dict]:
    """The expiry report's «expired» list (same FROM and WHERE), optionally only the given lots."""
    from ..reports import expiry as exp
    cond, args = exp._where("expired", today, today, None)
    sql = exp._COLS + exp._FROM + cond
    params: list = [*exp._base(ctx), *args]
    if batch_ids is not None:
        sql += f" AND sb.batch_key IN ({','.join('?' * len(batch_ids))})"
        params += batch_ids
    return [dict(r) for r in db.all(sql + exp._ORDER["expired"], params)]


def _lot_cost(costs, item_id: str, batch_id: str, qty: int) -> int | None:
    """The value of the lot's `qty` units, in whole piasters, half up: exactly what `adjust.take` returns for the same
    removal, so the preview and the posted adjustment always agree. At the item's average cost, or at the lot's own
    layers once the cost is each box's own (ADR-032). None: no cost on record."""
    if isinstance(costs, layers.Shelf):
        worth = costs.worth(item_id, batch_id, qty)
    else:
        c = costs.get(item_id)
        worth = c * qty if c is not None else None
    return None if no_cost(worth) else int((worth * 100).to_integral_value(ROUND_HALF_UP))


def _costs(db: Database, ctx: Context):
    if layers.on(db, ctx.org_id):
        return layers.Shelf(db, ctx.org_id, ctx.branch_id)
    return {r["item_id"]: Decimal(r["avg_cost"]) for r in db.all(
        "SELECT item_id, avg_cost FROM item_costs WHERE org_id=? AND branch_id=? AND avg_cost IS NOT NULL",
        (ctx.org_id, ctx.branch_id))}


def candidates(db: Database, ctx: Context) -> dict:
    """Every expired lot with a balance, for the screen. Works with the switch closed too (the owner sees what the
    feature would do before opening it); only zeroing needs it open."""
    ctx.require(PERMISSION)
    ctx.require("inventory.read")
    today = _today()
    with_cost = ctx.can("costs.read")
    costs = _costs(db, ctx) if with_cost else {}
    lots, kept = [], _kept(db, ctx)
    for r in _expired_rows(db, ctx, today):
        if r["batch_id"] in kept:
            continue
        lot = {"batch_id": r["batch_id"], "item_id": r["item_id"], "name_en": r["name_en"], "name_ar": r["name_ar"],
               "pack_size": r["pack_size"], "base_unit_name": r["base_unit_name"], "batch_no": r["batch_no"],
               "expiry_date": r["expiry_date"], "qty": r["qty"]}
        if with_cost:
            lot["value_cost"] = _lot_cost(costs, r["item_id"], r["batch_id"], r["qty"])
        lots.append(lot)
    return {"enabled": enabled(db, ctx.org_id), "today": today.isoformat(), "with_cost": with_cost,
            "lots": lots, "max_lots": MAX_LOTS, "kept": len(kept)}


def _kept(db: Database, ctx: Context) -> dict:
    """The lots put apart for their supplier and not taken yet (request 112): zeroed here, the register would hold boxes that the
    stock says are gone, and the return could not be made."""
    from ..procurement import expired_returns
    return expired_returns.held(db, ctx)


# ------------------------------------------------------------------ checking a selection
def _reason(text) -> str:
    if not isinstance(text, str):
        raise ValidationFailed("اكتب سبب التصفير", code="reason_required")
    text = " ".join(text.split())
    if len(text) < REASON_MIN:
        raise ValidationFailed(f"اكتب سببًا واضحًا للتصفير ({REASON_MIN} أحرف على الأقل)", code="reason_required")
    if len(text) > REASON_MAX:
        raise ValidationFailed(f"السبب طويل؛ الحد {REASON_MAX} حرف", code="reason_too_long")
    return text


def _lines(lines) -> list[tuple[str, int]]:
    """[{batch_id, qty}] -> [(batch_id, qty)]: whole positive units, each lot once."""
    if not isinstance(lines, list) or not lines:
        raise ValidationFailed("اختر تشغيلة واحدة على الأقل", code="nothing_selected")
    if len(lines) > MAX_LOTS:
        raise ValidationFailed(f"عدد التشغيلات أكبر من الحد ({MAX_LOTS}). قسّمها على أكثر من مرة", code="too_many_lots")
    out, seen = [], set()
    for ln in lines:
        if not isinstance(ln, dict):
            raise ValidationFailed("بيانات التشغيلات غير صحيحة", code="lines_invalid")
        bid, qty = ln.get("batch_id"), ln.get("qty")
        if not isinstance(bid, str) or not bid.strip() or len(bid) > 64:
            raise ValidationFailed("تشغيلة غير معروفة في الاختيار", code="lot_invalid")
        if isinstance(qty, bool) or not isinstance(qty, int) or qty <= 0:
            raise ValidationFailed("يجب أن تكون الكمية عددًا صحيحًا أكبر من صفر", code="qty_invalid")
        if bid in seen:
            raise ValidationFailed("نفس التشغيلة مكررة في الاختيار", code="lot_twice")
        seen.add(bid)
        out.append((bid, qty))
    return out


def _check(db: Database, ctx: Context, lines: list[tuple[str, int]]) -> list[dict]:
    """Each chosen lot must be on the expired list now, with exactly the balance the screen showed."""
    today = _today()
    found = {r["batch_id"]: r for r in _expired_rows(db, ctx, today, [b for b, _ in lines])}
    out, kept = [], _kept(db, ctx)
    for bid, qty in lines:
        r = found.get(bid)
        if r and bid in kept:
            raise Conflict(f"«{r['name_en'] or r['name_ar']}» تشغيلة {r['batch_no'] or 'بدون رقم'} معزولة لمرتجع الشركة. "
                           "سجّل استلام الشركة، أو أخرجها من سجل المنتهي أولًا", code="lot_kept_for_supplier")
        if r is None:
            why = db.one(f"SELECT {LAST_DAY} last_day, coalesce(b.owner,'pharmacy') o, coalesce(i.name_en, i.name_ar) name,"
                         " b.batch_no, i.hidden FROM batches b JOIN items i ON i.id=b.item_id AND i.org_id=b.org_id"
                         " WHERE b.id=? AND b.org_id=?", (bid, ctx.org_id))
            if why is None or (why["hidden"] and not ctx.can("items.hidden")):
                raise ValidationFailed("تشغيلة غير معروفة في الاختيار", code="lot_invalid")
            lot = f"«{why['name']}» تشغيلة {why['batch_no'] or 'بدون رقم'}"
            if why["o"] != "pharmacy":
                raise Conflict(f"{lot} ملك المستشفى؛ التصفير لبضاعة الصيدلية فقط", code="hospital_batch")
            if not why["last_day"] or why["last_day"] >= today.isoformat():
                raise Conflict(f"{lot} غير منتهية الصلاحية؛ لا تُصفَّر من هنا", code="not_expired")
            raise Conflict(f"{lot} لا يوجد لها رصيد الآن (ربما صُفِّرت بالفعل). حدّث القائمة",
                           code="lot_empty")
        if r["qty"] != qty:
            name = r["name_en"] or r["name_ar"]
            raise Conflict(f"رصيد «{name}» تشغيلة {r['batch_no'] or 'بدون رقم'} تغيّر من وقت المعاينة"
                           f" (كان {qty} وأصبح {r['qty']}). حدّث القائمة واعرض المعاينة من جديد",
                           code="balance_changed")
        out.append(r)
    return out


def _summary(rows: list[dict], costs: dict, with_cost: bool) -> dict:
    s = {"lots": len(rows), "items": len({r["item_id"] for r in rows}), "units": sum(r["qty"] for r in rows)}
    if with_cost:
        values = [_lot_cost(costs, r["item_id"], r["batch_id"], r["qty"]) for r in rows]
        s["value_cost"] = sum(v for v in values if v is not None)
        s["no_cost_lots"] = sum(1 for v in values if v is None)
    return s


def preview(db: Database, ctx: Context, lines, reason) -> dict:
    """What the confirmation will post, without writing anything."""
    _require(db, ctx)
    reason = _reason(reason)
    rows = _check(db, ctx, _lines(lines))
    with_cost = ctx.can("costs.read")
    return {"reason": reason, "with_cost": with_cost,
            **_summary(rows, _costs(db, ctx) if with_cost else {}, with_cost)}


def execute(db: Database, ctx: Context, lines, reason, value_cost=None) -> dict:
    """The adjustment itself: every chosen lot out of stock, one transaction, one audit row, one notice.
    value_cost: the value at cost the preview showed (piasters). When given, a different value now (the average
    cost moved with a purchase or a return in between) refuses the adjustment instead of posting another figure."""
    _require(db, ctx)
    reason = _reason(reason)
    parsed = _lines(lines)
    if not ctx.can("costs.read"):
        value_cost = None           # the comparison would tell the cost to someone who may not see it
    if value_cost is not None and (isinstance(value_cost, bool) or not isinstance(value_cost, int) or value_cost < 0):
        raise ValidationFailed("قيمة المعاينة غير صحيحة. اعرض المعاينة من جديد", code="value_invalid")
    run = new_id()
    with db.transaction():
        # checked again under the write lock: a sale between the preview and here refuses, never posts a guess
        rows, costs = _check(db, ctx, parsed), _costs(db, ctx)
        if value_cost is not None:
            now = _summary(rows, costs, True)["value_cost"]
            if now != value_cost:
                raise Conflict(f"القيمة بالتكلفة تغيّرت من وقت المعاينة (كانت {value_cost / 100:,.2f} ج وأصبحت"
                               f" {now / 100:,.2f} ج). اعرض المعاينة من جديد", code="value_changed")
        posted, total, no_cost = [], 0, 0
        for r in rows:
            value = adjust.take(db, ctx, r["item_id"], r["qty"], batch_id=r["batch_id"], reason="expired",
                                note=reason, ref_type="manual_adjust", ref_id=run, pharmacy_only=True)
            known = _lot_cost(costs, r["item_id"], r["batch_id"], r["qty"]) is not None        # as the preview said it
            if known:
                total += value
            else:
                no_cost += 1
            posted.append({"batch_id": r["batch_id"], "item_id": r["item_id"], "batch_no": r["batch_no"],
                           "expiry_date": r["expiry_date"], "qty": r["qty"], "value": value if known else None})
        result = {"id": run, "lots": len(posted), "items": len({p["item_id"] for p in posted}),
                  "units": sum(p["qty"] for p in posted), "value_cost": total, "no_cost_lots": no_cost}
        audit.record(db, ctx, EVENT, "stock_adjustment", run, before=None,
                     after={**result, "reason": reason, "lines": posted})
        worth = f"{total / 100:,.2f} ج بالتكلفة" + (f"، و{no_cost} تشغيلة بدون تكلفة مسجلة" if no_cost else "")
        notify.emit(db, ctx, "stock_loss", "warning",
                    f"تصفير المنتهي جماعي: {result['lots']} تشغيلة — {result['units']} وحدة ({worth})",
                    reason, "stock_adjustment", run)
    if not ctx.can("costs.read"):
        result = {k: v for k, v in result.items() if k not in ("value_cost", "no_cost_lots")}
    return result
