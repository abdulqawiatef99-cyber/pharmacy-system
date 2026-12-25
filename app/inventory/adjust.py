"""Stock that goes up or down outside buying and selling: every change has a reason.

- Expired or damaged stock is destroyed (إعدام): movement 'damage'.
- Lost / not found, entry mistakes, surplus found, recall: movement 'adjustment'.
Each movement keeps the item's average cost at that moment, so the loss report can value it.
A hand increase meets the count's own ceilings (check_increase): above the hard maximum it is refused, above the
reason threshold it needs a written reason and the owner and the managers are told (review 15/12/2026 N8).
"""
from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from ..core import audit, notify
from ..core.expiry_rules import (EXPIRED_STOCK_REASON, LAST_DAY, TOO_FAR_MESSAGE, UNUSUAL_MESSAGE, expiry_reach, is_expired, last_day,
                                 month_stops_first)
from ..core.errors import Conflict, NotFound, ValidationFailed
from ..core.messages import day_read
from ..core.permissions import Context
from ..db import Database, new_id
from . import layers, service as inv

REASONS = {
    "expired": "منتهي الصلاحية",
    "damaged": "تالف / هالك",
    "lost": "مفقود / غير موجود",
    "entry_error": "خطأ في الإدخال",
    "found": "زيادة وُجدت",
    "recall": "سحب من هيئة الدواء",
    "other": "سبب آخر",
}
DESTROY = ("expired", "damaged")          # stock that is physically destroyed
UP_OK = ("found", "entry_error", "other")  # reasons that can add stock


def label(code: str | None) -> str:
    return REASONS.get(code or "", code or "")


def avg_cost(db: Database, org_id: str, branch_id: str, item_id: str) -> Decimal | None:
    r = db.one("SELECT avg_cost FROM item_costs WHERE org_id=? AND branch_id=? AND item_id=?", (org_id, branch_id, item_id))
    return Decimal(r["avg_cost"]) if r and r["avg_cost"] is not None else None


def check_reason(reason: str, note: str | None, up: bool) -> str | None:
    if reason not in REASONS:
        raise ValidationFailed("اختر السبب")
    if up and reason not in UP_OK:
        raise ValidationFailed("هذا السبب لنقص الرصيد فقط")
    if not up and reason == "found":
        raise ValidationFailed("هذا السبب لزيادة الرصيد فقط")
    if note is not None and not isinstance(note, str):
        raise ValidationFailed("اكتب الملاحظة كنص")
    note = (note or "").strip()[:200] or None
    if reason == "other" and not note:
        raise ValidationFailed("اكتب السبب")
    return note


def check_increase(qty: int, note: str | None) -> bool:
    """Review 15/12/2026 N8: a hand increase had no ceiling, so «+5,000,000,000 found» (a slipped key, a few extra
    zeros) became stock the sale screen sells from. It now meets the count's own numbers, read from the count at
    the call: one rule and one number for both (counting.COUNT_HARD_MAX, counting.COUNT_REASON_ABOVE).
    It is judged by what it adds (a typed new balance by the difference), so a «+3 found» on an item that already
    holds a lot asks nothing. Above the hard maximum: refused, with or without a reason. Above the reason
    threshold: passes only with a written reason in the note (5 letters at least, as the count asks). `note` is
    check_reason()'s answer. True when the increase is large: the owner and the managers are told."""
    from .counting import COUNT_HARD_MAX, COUNT_REASON_ABOVE
    if qty > COUNT_HARD_MAX:
        raise ValidationFailed(f"الزيادة {qty:,} وحدة أكثر من {COUNT_HARD_MAX:,} وحدة وغير مقبولة في تسوية الرصيد."
                               " راجع الرقم: ربما كُتب صفر زائد",
                               code="adjust_qty_over_ceiling", details={"qty": qty, "max": COUNT_HARD_MAX})
    if qty <= COUNT_REASON_ABOVE:
        return False
    if len(note or "") < 5:
        raise ValidationFailed(f"الزيادة {qty:,} وحدة كبيرة (أكثر من {COUNT_REASON_ABOVE:,}). راجع الرقم، وإن كان"
                               " صحيحًا فاكتب سببًا واضحًا لهذه الكمية في خانة الملاحظة (5 أحرف على الأقل)",
                               code="adjust_reason_required", details={"qty": qty, "above": COUNT_REASON_ABOVE})
    return True


def _pounds(piasters: int) -> str:
    """Whole piasters as pounds for a notice, with no float on the way (1234567 -> 12,345.67)."""
    sign, p = ("-" if piasters < 0 else ""), abs(piasters)
    return f"{sign}{p // 100:,}.{p % 100:02d}"


def plan_take(db: Database, ctx: Context, item_id: str, qty: int, *, batch_id: str | None, reason: str,
              branch_id: str | None = None, pharmacy_only: bool = False) -> list[tuple[str | None, int]]:
    """The lots a removal of `qty` would come from, and the refusal when it cannot be done. Reads only, no
    transaction of its own: take() posts exactly this plan, and the count's pre-approval check asks the same
    question before the approval, so the two can never disagree (independent review 08/12/2026)."""
    branch_id = branch_id or ctx.branch_id
    if batch_id:
        return [(batch_id, qty)]
    plan, left = [], qty
    # "expired" with no lot takes only lots that really are expired: it used to take the earliest lots and
    # write healthy stock off as expired once the expired ones ran out (review b-stock 2)
    expired_only, params = "", [ctx.org_id, branch_id, item_id]
    if reason == "expired":
        from ..sales.service import local_today
        expired_only = f" AND {LAST_DAY} < ?"
        params.append(local_today().isoformat())
    if pharmacy_only:
        expired_only += " AND coalesce(b.owner,'pharmacy')='pharmacy'"
    for r in db.all("SELECT sb.batch_key, sb.qty FROM stock_balances sb LEFT JOIN batches b ON b.id = nullif(sb.batch_key,'')"
                    " WHERE sb.org_id=? AND sb.branch_id=? AND sb.item_id=? AND sb.qty > 0" + expired_only +
                    " ORDER BY b.expiry_date IS NULL, b.expiry_date", params):
        n = min(left, r["qty"])
        plan.append((r["batch_key"] or None, n))
        left -= n
        if not left:
            break
    if left and reason == "expired":
        raise Conflict(f"المنتهي فعلًا {qty - left} وحدة فقط؛ اختر التشغيلة أو سجّل الباقي بسببه",
                       code="expired_exceeds_expired_stock")
    if left:
        raise Conflict("الكمية أكبر من الرصيد المسجل", code="insufficient_stock")
    return plan


def take(db: Database, ctx: Context, item_id: str, qty: int, *, batch_id: str | None, reason: str, note: str | None,
         ref_type: str, ref_id: str | None, branch_id: str | None = None, pharmacy_only: bool = False) -> int:
    """Removes `qty` base units (from one batch, or the earliest-expiring first). Returns the value in piasters.
    Must run inside the caller's transaction. pharmacy_only: with no batch, never take a hospital-owned lot
    (an item-level stocktake, review b7)."""
    branch_id = branch_id or ctx.branch_id
    cost = avg_cost(db, ctx.org_id, branch_id, item_id)
    mtype = "damage" if reason in DESTROY else "adjustment"
    event = new_id()      # one removal, however many lots it takes: the loss report values it as one (ref_line_id)
    plan = plan_take(db, ctx, item_id, qty, batch_id=batch_id, reason=reason, branch_id=branch_id,
                     pharmacy_only=pharmacy_only)
    per_lot, left_at = layers.on(db, ctx.org_id), []
    for b, n in plan:
        mid = inv.post_movement(db, ctx, item_id=item_id, qty_delta=-n, batch_id=b, movement_type=mtype, unit_cost=cost,
                                ref_type=ref_type, ref_id=ref_id, ref_line_id=event, note=note or label(reason), reason=reason,
                                branch_id=branch_id)
        if per_lot:                        # each box at its own invoice's cost (ADR-032)
            left_at += layers.left_at(db, ctx.org_id, mid) or [(n, cost)]
    if per_lot:
        value = sum((Decimal(c) * q for q, c in left_at if c is not None), Decimal(0))
        return int((value * 100).to_integral_value(ROUND_HALF_UP))
    return int((cost * qty * 100).to_integral_value(ROUND_HALF_UP)) if cost is not None else 0


def _typed_lot(new_batch) -> tuple[str | None, str | None, str | None] | None:
    """A lot typed at the adjustment: (batch_no, iso expiry, precision), or None when nothing was typed."""
    if not new_batch:
        return None
    from ..purchasing.model import parse_expiry
    batch_no = str(new_batch.get("batch_no") or "").strip() or None
    raw = str(new_batch.get("expiry") or "").strip()
    if not batch_no and not raw:
        return None
    iso, prec = parse_expiry(raw, compact=True)
    if raw and not iso:
        raise ValidationFailed("تاريخ صلاحية غير مفهوم (مثال: 05/2027)", code="expiry_invalid")
    return batch_no, iso, prec


def adjust(db: Database, ctx: Context, item_id: str, *, qty_delta: int | None = None, set_to: int | None = None,
           batch_id: str | None = None, reason: str, note: str | None = None, new_batch: dict | None = None) -> dict:
    """Change one item's stock by hand, with a reason. set_to=0 means "zero it".
    new_batch {batch_no, expiry}: units found on the shelf go on a lot of their own with their date, instead of
    becoming stock with no expiry that no expiry list will ever name (review 14/12/2026 F6). Increase only."""
    ctx.require("inventory.adjust")
    item = db.one("SELECT id, name_en, name_ar, is_drug, coalesce(is_service,0) is_service FROM items"
                  " WHERE id=? AND org_id=?", (item_id, ctx.org_id))
    if not item:
        raise NotFound("الصنف غير موجود")
    typed = _typed_lot(new_batch)
    if typed and batch_id:
        raise ValidationFailed("اختر تشغيلة موجودة أو اكتب تشغيلة جديدة، مش الاتنين", code="two_lots")
    if set_to is not None and (not isinstance(set_to, int) or isinstance(set_to, bool) or set_to < 0):
        raise ValidationFailed("الرصيد الجديد غير صحيح")
    name = item["name_en"] or item["name_ar"]
    with db.transaction():
        lot = None
        if batch_id:
            lot = db.one("SELECT expiry_date, expiry_precision, coalesce(owner,'pharmacy') o FROM batches"
                         " WHERE id=? AND org_id=? AND item_id=?", (batch_id, ctx.org_id, item_id))
            if not lot:
                raise NotFound("التشغيلة لا تخص هذا الصنف")
            if lot["o"] != "pharmacy":
                # The hand adjustment never touches the hospital's own stock (independent review 03/12).
                raise Conflict("التشغيلة دي ملك المستشفى؛ التسوية اليدوية على بضاعة الصيدلية بس", code="hospital_batch")
        # read under the write lock: two "set to 12" read before it both added 2 and ended at 14 (#324 S16)
        # the pharmacy's shelf only (independent review 03/12 item 4): a hospital-owned lot is not counted,
        # so «zero the item» zeroes our stock and a typed figure compares with ours, never with the hospital's
        current = inv.batch_qty(db, ctx.org_id, ctx.branch_id, item_id, batch_id) if batch_id else \
            db.one("SELECT coalesce(sum(sb.qty),0) q FROM stock_balances sb LEFT JOIN batches b ON b.id=nullif(sb.batch_key,'')"
                   " WHERE sb.org_id=? AND sb.branch_id=? AND sb.item_id=?" + inv.PHARMACY_OWNED,
                   (ctx.org_id, ctx.branch_id, item_id))["q"]
        if set_to is not None:
            qty_delta = set_to - current
        if not isinstance(qty_delta, int) or isinstance(qty_delta, bool) or qty_delta == 0:
            raise ValidationFailed("لا يوجد تغيير في الرصيد")
        note = check_reason(reason, note, qty_delta > 0)
        # the count's ceilings, before any lot is made or any stock moves (review 15/12/2026 N8). A decrease meets
        # none: it never goes below the recorded stock, and every hand decrease already tells the owner (stock_loss)
        large = qty_delta > 0 and check_increase(qty_delta, note)
        if typed and qty_delta < 0:
            raise ValidationFailed("التشغيلة الجديدة للزيادة فقط؛ النقص يتسجل على تشغيلة موجودة", code="new_lot_increase_only")
        expired = False
        if qty_delta > 0 and (typed or batch_id):
            from ..sales.service import local_today
            today = local_today()
            held = {"expiry_date": typed[1], "expiry_precision": typed[2]} if typed else lot
            expired = is_expired(last_day(held, month_stops_first(db, ctx.org_id)), today)
            if expired and len(note or "") < 5:
                raise ValidationFailed(EXPIRED_STOCK_REASON + " في خانة الملاحظة", code="expired_stock_reason_required")
        if typed and qty_delta > 0:
            reach = expiry_reach(typed[1], today)
            if reach == "too_far":
                raise ValidationFailed(TOO_FAR_MESSAGE, code="expiry_too_far")
            if reach == "unusual" and not note:
                # the unusual passes only with a written reason (OWNER_RULES section 7): the note is that reason
                raise ValidationFailed(UNUSUAL_MESSAGE + " في الملاحظة", code="unusual_expiry")
            batch_id = inv.get_or_create_batch(db, ctx, item_id, typed[0], typed[1], typed[2])
            if reach == "unusual":
                notify.emit(db, ctx, "unusual_expiry_accepted", "warning",
                            f"تسوية بتاريخ صلاحية بعيد: {name} — {typed[1]}", note, "item", item_id)
        if qty_delta > 0 and item["is_drug"] != 0 and not item["is_service"]:
            from ..purchasing import entry_settings
            dated = batch_id and db.one("SELECT 1 FROM batches WHERE id=? AND org_id=? AND expiry_date IS NOT NULL",
                                        (batch_id, ctx.org_id))
            if not dated and entry_settings.require_expiry(db, ctx.org_id):
                # F6 behind the pharmacy's switch (off by default): a drug never enters with no expiry
                raise ValidationFailed(f"«{name}»: زيادة رصيد دواء لازم تتسجل على تشغيلة لها تاريخ صلاحية."
                                       " اختر التشغيلة، أو اكتب تاريخ الصلاحية من على العلبة",
                                       code="expiry_required")
        if qty_delta > 0 and not batch_id:
            from ..sales.service import local_today
            # #461 P0 through the adjust screen (review of #472): a surplus with no lot while the item has an expired
            # or recalled lot would become sellable untracked stock. Same rule as the stocktake: add it by lot.
            # a hospital-owned expired/recalled lot is not sellable stock of ours and must not force the lot
            if db.one("SELECT 1 FROM batches b WHERE b.org_id=? AND b.item_id=?" + inv.PHARMACY_OWNED +
                      f" AND ({LAST_DAY}<? OR EXISTS (SELECT 1 FROM recall_matches m"
                      " WHERE m.org_id=b.org_id AND m.batch_id=b.id AND m.status IN ('confirmed','handled')))"
                      " LIMIT 1", (ctx.org_id, item_id, local_today().isoformat())):
                raise Conflict(f"«{name}»: فيه تشغيلة منتهية أو مسحوبة؛ الزيادة لازم تتسجل على التشغيلة الفعلية",
                               code="surplus_requires_batch")
        if qty_delta > 0:
            cost = avg_cost(db, ctx.org_id, ctx.branch_id, item_id)
            mid = inv.post_movement(db, ctx, item_id=item_id, qty_delta=qty_delta, batch_id=batch_id, movement_type="adjustment",
                                    unit_cost=cost, ref_type="manual_adjust", note=note or label(reason), reason=reason)
            if layers.on(db, ctx.org_id):              # found on a lot: at that lot's own cost, as its layer is written
                written = db.one("SELECT unit_cost FROM stock_movements WHERE id=? AND org_id=?", (mid, ctx.org_id))["unit_cost"]
                cost = Decimal(written) if written is not None else None
            value = int((cost * qty_delta * 100).to_integral_value(ROUND_HALF_UP)) if cost is not None else 0
            known_cost = cost
        else:
            if -qty_delta > current:
                raise Conflict("الكمية أكبر من الرصيد المسجل", code="insufficient_stock")
            # an item with no recorded cost still loses stock: the value is 0, and that is exactly why the
            # write-off must reach the owner instead of passing silently (review full-2026-12-04, M-050)
            known_cost = avg_cost(db, ctx.org_id, ctx.branch_id, item_id)
            value = -take(db, ctx, item_id, -qty_delta, batch_id=batch_id, reason=reason, note=note,
                          ref_type="manual_adjust", ref_id=None,
                          pharmacy_only=True)      # independent review 03/12 item 4: never a hospital-owned lot
        audit.record(db, ctx, "stock.adjust", "item", item_id, before={"qty": current},
                     after={"qty": current + qty_delta, "reason": reason, "note": note, "batch": batch_id, "value": value})
        if expired:
            notify.emit(db, ctx, "expired_stock_accepted", "warning",
                        f"زيادة رصيد على تشغيلة منتهية: {name} ({day_read(held["expiry_date"])})", note, "batch", batch_id)
        if inv.no_cost(known_cost) or not value and layers.on(db, ctx.org_id):       # 0.00, the item's or these very boxes' (ADR-032), is no cost
            known_cost = None
        if value < 0 or known_cost is None:
            worth = f"{-value / 100:,.2f} ج بالتكلفة" if known_cost is not None else "بدون تكلفة مسجلة"
            # a surplus on an item with no recorded cost adds stock worth nothing on the books, and it used to
            # pass in silence while the matching write-off was reported (track 10, money 3)
            if qty_delta > 0:
                notify.emit(db, ctx, "stock_surplus", "warning", f"{label(reason)}: {name} — +{qty_delta} وحدة ({worth})",
                            note, "item", item_id)
            else:
                notify.emit(db, ctx, "stock_loss", "warning", f"{label(reason)}: {name} — {-qty_delta} وحدة ({worth})",
                            note, "item", item_id)
        if large:
            # OWNER_RULES section 7: a large quantity that passes with a written reason tells the owner and the
            # managers, as the count does (count_large_accepted); with what it added at cost, and the reason
            worth = f"{_pounds(value)} ج بالتكلفة" if known_cost is not None else "بدون تكلفة مسجلة"
            notify.emit(db, ctx, "adjust_large_accepted", "warning",
                        f"تسوية رصيد: قُبلت كمية كبيرة بسبب مكتوب — {name}: +{qty_delta:,} وحدة",
                        f"{label(reason)} ({worth}). السبب: {note}", "item", item_id)
    if typed:
        # Codex on #798 (P1): a lot made here can be one a recall notice already names. The purchase approval runs
        # the matching for its new lots; this door did not, so the found units had no recall alert at all.
        try:
            from ..recalls.service import Recalls
            Recalls(db).match_new_batches(ctx)
        except Exception:   # alerting must never undo a recorded adjustment
            import logging
            logging.getLogger("pharm.recalls").exception("recall matching failed")
    return {"item_id": item_id, "before": current, "after": current + qty_delta, "value": value}


def correct_expiry(db: Database, ctx: Context, item_id: str, batch_id: str, *, expiry, reason: str) -> dict:
    """Review 14/12/2026 F7: put right a wrong expiry date on a lot that exists. Nothing could change
    `batches.expiry_date`, so a typing slip was fixed by counting the lot as 0 and counting a new one: a loss and
    a surplus for what is one correction. Here the lot keeps its id, its quantity and every movement; only the
    date changes, with a written reason, an audit row (old and new date) and a notice to the owner and managers.
    No stock movement is written and none is touched."""
    ctx.require("inventory.adjust")
    from ..purchasing.model import parse_expiry
    from ..sales.service import local_today
    reason = (reason or "").strip()[:200]
    if len(reason) < 5:
        raise ValidationFailed("اكتب سبب واضح لتصحيح تاريخ الصلاحية", code="reason_required")
    iso, prec = parse_expiry(str(expiry or "").strip(), compact=True)
    if not iso:
        raise ValidationFailed("تاريخ صلاحية غير مفهوم (مثال: 05/2027)", code="expiry_invalid")
    if expiry_reach(iso, local_today()) == "too_far":
        raise ValidationFailed(TOO_FAR_MESSAGE, code="expiry_too_far")
    with db.transaction():
        lot = db.one("SELECT b.*, coalesce(b.owner,'pharmacy') o, coalesce(i.name_en, i.name_ar) name FROM batches b"
                     " JOIN items i ON i.id=b.item_id AND i.org_id=b.org_id"
                     " WHERE b.id=? AND b.org_id=? AND b.item_id=?", (batch_id, ctx.org_id, item_id))
        if not lot:
            raise NotFound("التشغيلة لا تخص هذا الصنف")
        if lot["o"] != "pharmacy":
            raise Conflict("التشغيلة دي ملك المستشفى؛ التصحيح على بضاعة الصيدلية بس", code="hospital_batch")
        if lot["expiry_date"] == iso:
            raise ValidationFailed("ده نفس تاريخ الصلاحية المسجل", code="same_expiry")
        # Codex on #798: one lot can stand at two prices (0045: same number and date, another price_variant), and
        # both rows need the same correction. Only a row with the same variant is the same lot twice.
        same_variant = " AND price_variant=?" if inv._variant_column(db) else ""
        if db.one("SELECT 1 FROM batches WHERE org_id=? AND item_id=? AND batch_no=? AND expiry_date=? AND id<>?"
                  + same_variant,
                  (ctx.org_id, item_id, lot["batch_no"], iso, batch_id,
                   *((lot["price_variant"],) if same_variant else ()))):
            # two lots would become one number and one date: which units are which could not be told apart
            raise Conflict("فيه تشغيلة تانية للصنف بنفس الرقم ونفس التاريخ ده. صحّح بالجرد على التشغيلة الموجودة",
                           code="lot_exists")
        db.execute("UPDATE batches SET expiry_date=?, expiry_precision=? WHERE id=? AND org_id=?",
                   (iso, prec, batch_id, ctx.org_id))
        audit.record(db, ctx, "batch.expiry_correct", "batch", batch_id,
                     before={"expiry_date": lot["expiry_date"], "expiry_precision": lot["expiry_precision"],
                             "item_id": item_id, "batch_no": lot["batch_no"]},
                     after={"expiry_date": iso, "expiry_precision": prec, "reason": reason})
        notify.emit(db, ctx, "expiry_corrected", "warning",
                    f"تصحيح تاريخ صلاحية: {lot['name']} — تشغيلة {lot['batch_no'] or 'بدون رقم'}",
                    f"{day_read(lot['expiry_date']) or 'بدون تاريخ'} ← {day_read(iso)}. السبب: {reason}", "item", item_id)
    return {"item_id": item_id, "batch_id": batch_id, "before": lot["expiry_date"], "after": iso,
            "expiry_precision": prec}


def loss_report(db: Database, ctx: Context, date_from: str, date_to: str) -> dict:
    """Stock that left without a sale in a period, by reason, valued at cost (owner / costs.read)."""
    from ..sales.service import local_day_bounds
    ctx.require("costs.read")
    try:
        d1, d2 = date.fromisoformat(date_from), date.fromisoformat(date_to)
    except (TypeError, ValueError):
        raise ValidationFailed("اختر الفترة")
    rows = db.all(
        "SELECT m.id, m.ref_line_id, m.created_at, m.movement_type, m.reason, m.qty_delta, m.unit_cost, m.note, m.ref_type, m.ref_id,"
        " i.id item_id, i.name_en, i.name_ar, i.pack_size, i.base_unit_name, b.batch_no, b.expiry_date, u.full_name by_name,"
        " sp.name supplier FROM stock_movements m JOIN items i ON i.id=m.item_id LEFT JOIN batches b ON b.id=m.batch_id"
        " LEFT JOIN users u ON u.id=m.created_by LEFT JOIN supplier_returns r ON r.id=m.ref_id AND m.movement_type='supplier_return'"
        " LEFT JOIN suppliers sp ON sp.id=r.supplier_id"
        " WHERE m.org_id=? AND m.movement_type IN ('adjustment','damage','supplier_return') AND m.created_at>=? AND m.created_at<?"
        " AND coalesce(m.ref_type,'')<>'pack_fix'"          # a pack-size correction keeps the value (U3-1 review P1)
        " ORDER BY m.created_at", (ctx.org_id, local_day_bounds(d1)[0], local_day_bounds(d2)[1]))
    out, by, exact = [], {}, {}
    several = layers.several(db, ctx.org_id, [r["id"] for r in rows if r["qty_delta"] < 0])
    for r in rows:
        d = dict(r)
        event = d.pop("ref_line_id") or d["id"]      # the removal this movement belongs to (take()), or itself
        del d["id"]
        cost = None if inv.no_cost(r["unit_cost"]) else Decimal(r["unit_cost"]) * r["qty_delta"] * 100
        if cost is not None and (r["id"] in several):    # it took from several layers: their sum, not the rounded mean
            cost = -several[r["id"]] * 100
        d["value"] = int(cost.to_integral_value(ROUND_HALF_UP)) if cost is not None else None
        key = "supplier_return" if r["movement_type"] == "supplier_return" else (r["reason"] or "count")
        d["reason_label"] = "مرتجع للمورد" if key == "supplier_return" else ("تسوية جرد" if key == "count" else label(key))
        g = by.setdefault(key, {"reason": key, "label": d["reason_label"], "qty_out": 0, "qty_in": 0, "value": 0, "unknown_cost": 0})
        if r["qty_delta"] < 0:
            g["qty_out"] += -r["qty_delta"]
        else:
            g["qty_in"] += r["qty_delta"]
        if cost is None:
            g["unknown_cost"] += 1
        else:
            exact[(key, event)] = exact.get((key, event), Decimal(0)) + cost
        out.append(d)
    # one removal is valued once, as its adjustment recorded it: three units taken from three lots at a third
    # of a pound each are 1.00, not three movements rounded to 0.33 (#324 S32). Separate removals keep their
    # own rounding and are then added as whole piasters, so the report equals the sum of their audit records
    for (key, _), v in exact.items():
        by[key]["value"] += int(v.to_integral_value(ROUND_HALF_UP))
    groups = sorted(by.values(), key=lambda g: g["value"])
    return {"from": d1.isoformat(), "to": d2.isoformat(), "rows": out, "groups": groups,
            "total": sum(g["value"] for g in groups if g["reason"] != "supplier_return"),
            "returned_to_suppliers": sum(g["value"] for g in groups if g["reason"] == "supplier_return")}
