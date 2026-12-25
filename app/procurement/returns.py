"""Returns to a supplier (مرتجع مشتريات): the stock leaves, the supplier's account goes down by
the agreed value, and a numbered slip is printed for the supplier's representative to sign."""
from __future__ import annotations

import json
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from ..core import audit, notify
from ..core.clock import paper_day_sql
from ..core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from ..core.messages import msg
from ..core.permissions import Context
from ..db import Database, new_id
from ..inventory import service as inv
from ..inventory.adjust import avg_cost
from ..purchasing.validation import effective_amount

REASONS = {"expired": "منتهي الصلاحية", "near_expiry": "قارب على الانتهاء", "damaged": "تالف / مكسور",
           "wrong_item": "صنف خاطئ / غير مطلوب", "overstock": "زيادة / راكد", "recall": "سحب من هيئة الدواء", "other": "سبب آخر"}
MAX_LINES = 200


def suggest_value(db: Database, ctx: Context, item_id: str, batch_id: str | None, supplier_id: str | None = None) -> int:
    """The value the return screen proposes. It is a purchase cost, so it is shown only to who may
    record a return and see its values (the same rights create() asks for a typed value)."""
    ctx.require("purchases.approve")
    if not (ctx.can("costs.read") or ctx.can("suppliers.pay")):
        ctx.require("suppliers.pay")
    return _unit_value(db, ctx, item_id, batch_id, supplier_id)


def _half_up(v: Decimal) -> int:
    return int(v.to_integral_value(ROUND_HALF_UP))


def _pack_size(db: Database, ctx: Context, item_id: str) -> int:
    """Units in the supplier's box (owner 05/12/2026 7:53 PM: the return is counted in the box that was bought)."""
    r = db.one("SELECT pack_size FROM items WHERE id=? AND org_id=?", (item_id, ctx.org_id))
    return max(1, int((r["pack_size"] if r else None) or 1))


def _unit_cost(db: Database, ctx: Context, item_id: str, batch_id: str | None, supplier_id: str | None, *, no_invoice: bool = False) -> Decimal | None:
    """Piasters per base unit, exact (not rounded): what THIS supplier was paid for the lot on its last standing
    invoice. A lot can come from two suppliers at two prices, and the latest price of the lot from anyone
    credited supplier A with supplier B's price (#324 S30). When this supplier never invoiced the lot (opening
    stock, another supplier's lot, no supplier chosen yet): the lowest price paid for the lot, so the proposal
    never credits more than someone was paid. Untracked stock without such an invoice: the average cost.
    `no_invoice`: of the units of the lot that no invoice of this program brought, their own price alone."""
    if supplier_id and not no_invoice:
        r = db.one("SELECT m.unit_cost FROM stock_movements m JOIN purchase_invoices pi ON pi.id=m.ref_id AND pi.org_id=m.org_id"
                   " WHERE m.org_id=? AND m.branch_id=? AND m.item_id=? AND m.batch_id IS ? AND m.movement_type='purchase'"
                   " AND m.ref_type='purchase_invoice' AND m.unit_cost IS NOT NULL AND pi.supplier_id=? AND pi.status='approved'"
                   " ORDER BY m.rowid DESC LIMIT 1", (ctx.org_id, ctx.branch_id, item_id, batch_id, supplier_id))
        if r:
            return Decimal(r["unit_cost"]) * 100
    if batch_id:
        paid = [Decimal(r["unit_cost"]) for r in db.all(
            "SELECT m.unit_cost FROM stock_movements m LEFT JOIN purchase_invoices pi ON m.ref_type='purchase_invoice'"
            " AND pi.id=m.ref_id AND pi.org_id=m.org_id WHERE m.org_id=? AND m.branch_id=? AND m.item_id=? AND m.batch_id=?"
            " AND m.movement_type IN ('purchase','opening') AND m.unit_cost IS NOT NULL"
            " AND coalesce(pi.status,'approved')<>'cancelled'" + (" AND pi.id IS NULL" if no_invoice else ""), (ctx.org_id, ctx.branch_id, item_id, batch_id))]
        if paid:
            return min(paid) * 100
    c = avg_cost(db, ctx.org_id, ctx.branch_id, item_id)
    return c * 100 if c is not None else None


def _unit_value(db: Database, ctx: Context, item_id: str, batch_id: str | None, supplier_id: str | None = None) -> int:
    """Whole piasters per base unit, for the screen. No permission check: create() values a return with it
    for a user who never sees the figure."""
    c = _unit_cost(db, ctx, item_id, batch_id, supplier_id)
    return _half_up(c) if c is not None else 0


def _value_cap(db: Database, ctx: Context, item_id: str, batch_id: str | None,
               cost: Decimal | None) -> tuple[int, Decimal | tuple[int, int]]:
    """What a return with no purchase invoice may credit without approval (review c12): the item's average cost per
    unit (or the lot cost the screen proposes, when higher); with no cost at all, its public price per unit.

    Answers the whole-piaster figure to show and the exact bound it was read off, and the caller compares with the
    bound, never with the figure: rounding a bound up hands out an allowance that is not there. A cost of 333.5
    piasters a unit is not a cap of 334 — two units would credit 668 where the two cost 667 — and a 1,001-piaster box
    of 3 is not 334 a unit, because three of those credit 1,002 for a box that sells at 1,001 (Codex P1 on #690)."""
    avg = avg_cost(db, ctx.org_id, ctx.branch_id, item_id)
    costs = [c for c in (cost, avg * 100 if avg is not None else None) if c is not None]     # piasters per unit
    if costs:
        exact = max(costs)                      # a Decimal: half a piaster a unit is a real bound, not a rounding
        return int(exact), exact                # floor for the message, the exact figure for the comparison
    # the sale's shelf price: the lot's own price, or the untracked stock's, else the item's (sales _pack_price)
    r = db.one("SELECT i.pack_size, coalesce(CASE WHEN ? IS NULL THEN i.untracked_public_price ELSE b.public_price END,"
               " i.public_price) price FROM items i LEFT JOIN batches b ON b.id=? AND b.org_id=i.org_id"
               " WHERE i.id=? AND i.org_id=?", (batch_id, batch_id, item_id, ctx.org_id))
    if not r or r["price"] is None:
        return 0, (0, 1)
    ps = r["pack_size"] or 1
    return int(r["price"]) // ps, (int(r["price"]), ps)


def _pieces(qty: int, value: int) -> list[tuple[int, int]]:
    """`qty` units worth `value` piasters together, as lines of whole piasters per unit that add up to it
    exactly: three units worth 100 are two at 33 and one at 34 (never 3 x 33 = 99)."""
    base, extra = divmod(value, qty)
    return [(qty, base)] if not extra else [(qty - extra, base), (extra, base + 1)]


def _plan(receipts: list[dict], lines: dict[str, dict], qty: int, *, leftovers: bool = False) -> list[tuple[str, int, int]]:
    """Which receipt units a return of `qty` takes, oldest receipt first: (line id, paid units, bonus units).
    create() values a return from this plan and cap_for prices a box from it, so the figure the screen shows
    before saving is the figure the return deducts. `leftovers`: what is left after the sales has expired, so a line
    that came with a bonus cannot go back whole."""
    plan: list[tuple[str, int, int]] = []
    remaining = qty
    for receipt in receipts:
        take = min(remaining, receipt["on_shelf"])       # only units still on the shelf can go back (Codex P1)
        if not take:
            continue
        line = lines[receipt["line_id"]]
        paid_left = line["paid_units"] - line["paid_returned"]
        bonus_left = line["bonus_units"] - line["bonus_returned"]
        if line["bonus_units"] and take != paid_left + bonus_left and not leftovers:
            raise Conflict(f"«{line['name']}»: السطر عليه بونص؛ رجّع كل المتبقي ({paid_left + bonus_left} وحدة)"
                           " أو اعمل المرتجع الجزئي من الفاتورة بالصلاحية والسبب", code="bonus_line_whole")
        paid = min(take, paid_left)
        plan.append((line["id"], paid, take - paid))
        remaining -= take
    return plan


def cap_for(db: Database, ctx: Context, supplier_id: str, item_id: str, batch_id: str | None) -> dict:
    """What the supplier's own approved invoices still allow to go back of this lot, counted in boxes (owner
    05/12/2026 7:53 PM: the return is the supplier's box, from their purchase invoice, at the same discount, and
    never more boxes than were bought from them). `box_value` is the next box at the invoice's net price after
    its discount (and its share of an invoice-level discount or tax), the same figure create() credits: it is
    read off the same receipt-order plan the return draws from, so a lot that came in on two lines at two prices
    shows the price of the box that actually goes back, not the first line's (review 06/12). It is a purchase cost,
    so it is left out of the answer for a person who may not see values (Codex P2 on #675); the quantity cap is
    theirs either way. Every person who may record a return asks it (owner 15/12/2026: an item whose box holds more
    than one unit goes back to the supplier in whole boxes only, for everyone), no longer the owner alone."""
    ctx.require("purchases.approve")
    ps = _pack_size(db, ctx, item_id)
    receipts, lines, traced, credit_remaining = _lot_invoice_lines(db, ctx, supplier_id, item_id, batch_id)
    bought = sum(l["paid_units"] + l["bonus_units"] for l in lines.values())
    returned = sum(l["paid_returned"] + l["bonus_returned"] for l in lines.values())
    left = sum(r["left"] for r in receipts)
    box_value = 0
    if left >= ps:                      # less than a box left: there is no box to price
        try:
            plan = _plan(receipts, lines, ps)
        except Conflict:                # a bonus line that has to go back whole: no single box to price
            plan = []
        credited = 0
        for line_id, paid, _ in plan:
            if paid:
                credited += sum(line_value(lines[line_id], paid))
        box_value = min(credit_remaining, credited) if plan else 0
    out = {"pack_size": ps, "bought_units": bought, "returned_units": returned, "left_units": left,
           "bought_boxes": bought // ps, "returned_boxes": returned // ps, "left_boxes": left // ps,
           "left_extra_units": left % ps,
           "supplier_mismatch": bool(traced) and not receipts,
           "on_hand": inv.batch_qty(db, ctx.org_id, ctx.branch_id, item_id, batch_id)}
    if ctx.can("costs.read") or ctx.can("suppliers.pay"):     # the same right get() and suggest_value() ask for
        out["box_value"] = box_value
    return out


def _leave_what_is_put_apart(db: Database, ctx: Context, taken: list[tuple[str, str | None, int]]) -> None:
    """Boxes in the register of the expired go by their supplier's receipt, or leave the register first: an ordinary return that took them
    left a request for boxes that are not there. `taken`: (item, lot, units) of this return; more than the lot holds is said elsewhere."""
    from .expired_returns import held
    aside, units = held(db, ctx), {}
    for item_id, batch_id, qty in taken:
        if batch_id in aside:
            units[item_id, batch_id] = units.get((item_id, batch_id), 0) + qty
    for (item_id, batch_id), qty in units.items():
        there = inv.batch_qty(db, ctx.org_id, ctx.branch_id, item_id, batch_id)
        if there >= qty > there - sum(aside[batch_id].values()):
            b = db.one("SELECT b.batch_no, coalesce(i.name_en, i.name_ar) name FROM batches b JOIN items i ON i.id=b.item_id WHERE b.id=? AND b.org_id=?",
                       (batch_id, ctx.org_id))
            raise Conflict(msg("returns.lot_kept_for_supplier", name=b["name"], lot=b["batch_no"] or "—"), code="lot_kept_for_supplier")


def create(db: Database, ctx: Context, supplier_id: str, lines: list[dict], note: str | None = None, *,
           explicit_unit_values: bool = False, leftovers: bool = False) -> dict:
    """`leftovers`: the lines come from the register of the expired. What is left of a line may go back in part, and each line says
    where its units came from: `purchase_line_id`, or none for units that no invoice of this program brought."""
    ctx.require("purchases.approve")
    sup = db.one("SELECT id, name FROM suppliers WHERE id=? AND org_id=?", (supplier_id, ctx.org_id))
    if not sup:
        raise NotFound(msg("purchase.supplier_missing"))
    if not isinstance(lines, list) or not lines or len(lines) > MAX_LINES:
        raise ValidationFailed("أضف الأصناف المرتجعة")
    clean = []
    for ln in lines:
        if not isinstance(ln, dict):
            raise ValidationFailed("بيانات الصنف المرتجع غير صحيحة")
        item_id, batch_id = str(ln.get("item_id") or ""), (ln.get("batch_id") or None)
        qty, reason, packs = ln.get("qty_base"), ln.get("reason"), ln.get("qty_packs")
        if not db.one("SELECT 1 FROM items WHERE id=? AND org_id=?", (item_id, ctx.org_id)):
            raise NotFound("صنف غير موجود")
        if batch_id and not db.one("SELECT 1 FROM batches WHERE id=? AND org_id=? AND item_id=?",
                                   (batch_id, ctx.org_id, item_id)):
            raise NotFound("التشغيلة لا تخص الصنف")
        if batch_id and db.one("SELECT 1 FROM batches WHERE id=? AND org_id=? AND coalesce(owner,'pharmacy')<>'pharmacy'",
                               (batch_id, ctx.org_id)):
            # the Hikma hospital's own lot (0039) is not the pharmacy's stock: returning it took the hospital's
            # units off its store and credited the pharmacy's account at the supplier with their value
            raise Conflict(msg("returns.hospital_lot"), code="hospital_lot")
        ps = _pack_size(db, ctx, item_id)
        if packs is not None:
            # owner 05/12/2026 7:53 PM: the quantity is the supplier's box, not the strip
            if not isinstance(packs, int) or isinstance(packs, bool) or packs <= 0:
                raise ValidationFailed("عدد العلب غير صحيح")
            if qty is not None and qty != packs * ps:
                raise ValidationFailed(msg("returns.box_units_mismatch"))
            qty = packs * ps
        if not isinstance(qty, int) or isinstance(qty, bool) or qty <= 0:     # true is not 1 unit
            raise ValidationFailed(msg("inventory.qty_invalid"))
        if ps > 1 and qty % ps:
            # owner 05/12 and 15/12/2026: no strip goes back to a supplier, we buy by the box; for every user, not
            # only the owner (purchases.return_by_box no longer decides it). What is left short of a box stays.
            name = db.one("SELECT coalesce(name_en, name_ar) n FROM items WHERE id=? AND org_id=?",
                          (item_id, ctx.org_id))["n"]
            raise ValidationFailed(msg("returns.whole_box_needed", name=name, pack=ps, qty=qty),
                                   code="return_whole_box", details={"pack_size": ps, "qty_base": qty})
        if reason not in REASONS:
            raise ValidationFailed("اختر سبب المرتجع لكل صنف")
        zero_why = ln.get("zero_reason")          # why this line goes back for nothing, asked when the supplier was paid for it
        if zero_why is not None and not isinstance(zero_why, str):
            raise ValidationFailed(msg("api.body_invalid"))
        value = ln.get("unit_value")
        if value is not None:
            if not (ctx.can("costs.read") or ctx.allowed("suppliers.pay")):
                # a typed value credits the supplier's account with that amount: only who may see the values
                ctx.require("suppliers.pay")
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise ValidationFailed("قيمة الوحدة غير صحيحة")
        box_value, line_total = ln.get("box_value"), None
        if box_value is not None:
            # the screen's figure is the box (owner 15/12/2026): what the person typed for one box, times the boxes
            if value is not None:
                raise ValidationFailed("اكتب قيمة العلبة بس، من غير قيمة الوحدة")
            if not (ctx.can("costs.read") or ctx.allowed("suppliers.pay")):
                ctx.require("suppliers.pay")
            if not isinstance(box_value, int) or isinstance(box_value, bool) or box_value < 0:
                raise ValidationFailed("قيمة العلبة غير صحيحة")
            line_total = (qty // ps) * box_value
        clean.append((item_id, batch_id, qty, value, line_total, reason, packs is not None or ps > 1, (zero_why or "").strip()[:200],
                      str(ln.get("purchase_line_id") or "") if leftovers else None))
    rid, over_cost, for_nothing = new_id(), [], []
    with db.transaction():
        if not leftovers:
            _leave_what_is_put_apart(db, ctx, [(item_id, batch_id, qty) for item_id, batch_id, qty, *_ in clean])
        db.execute("INSERT INTO branch_counters (org_id, branch_id, kind, next_no) VALUES (?,?,'supplier_return',1)"
                   " ON CONFLICT(org_id, branch_id, kind) DO NOTHING", (ctx.org_id, ctx.branch_id))
        no = db.one("SELECT next_no FROM branch_counters WHERE org_id=? AND branch_id=? AND kind='supplier_return'",
                    (ctx.org_id, ctx.branch_id))["next_no"]
        db.execute("UPDATE branch_counters SET next_no=next_no+1 WHERE org_id=? AND branch_id=? AND kind='supplier_return'",
                   (ctx.org_id, ctx.branch_id))
        db.execute("INSERT INTO supplier_returns (id, org_id, branch_id, supplier_id, return_no, total, note, created_by)"
                   " VALUES (?,?,?,?,?,0,?,?)", (rid, ctx.org_id, ctx.branch_id, supplier_id, no,
                                                 (note or "").strip()[:200] or None, ctx.user_id))
        total = tax_total = 0
        for at, (item_id, batch_id, qty, value, line_total, reason, by_box, zero_why, bought_on) in enumerate(clean):
            if by_box and bought_on != "":
                # owner 05/12/2026 7:53 PM: the box must be one this supplier delivered, and never more boxes
                # than were bought from them — said before the shelf, because it is the rule the screen shows.
                # Stock no purchase invoice traces (opening balance) has nothing to count boxes against: it keeps
                # the no-invoice rules below (value capped at its cost), as it had for everyone but the owner.
                cap = cap_for(db, ctx, supplier_id, item_id, batch_id)
                if cap["supplier_mismatch"]:
                    raise Conflict(msg("returns.supplier_mismatch"),
                                   code="return_supplier_mismatch", details=cap)
                if cap["bought_units"] and qty > cap["left_units"]:
                    raise Conflict(msg("returns.exceeds_bought", left_boxes=cap['left_boxes'], left_units=cap['left_units']), code="return_exceeds_bought", details=cap)
            available = inv.batch_qty(db, ctx.org_id, ctx.branch_id, item_id, batch_id)
            if qty > available and leftovers:                   # the same words whichever way they went: what he corrects is the register
                name = db.one("SELECT coalesce(name_en, name_ar) n FROM items WHERE id=? AND org_id=?", (item_id, ctx.org_id))["n"]
                raise Conflict(msg("returns.named_line_short", name=name, left=available, qty=qty), code="return_line_short",
                               details={"item_id": item_id, "batch_id": batch_id, "left": available, "qty": qty})
            if qty > available:
                lot = "التشغيلة" if batch_id else "الرصيد بدون تشغيلة"
                raise Conflict(f"الكمية المطلوبة أكبر من {lot}؛ المتاح {available} وحدة", code="insufficient_stock")
            try:
                rows = _lot_return_rows(db, ctx, supplier_id, item_id, batch_id, qty, value, line_total=line_total,
                                        explicit_unit_values=explicit_unit_values, note=note, over_cost=over_cost,
                                        zero_why=zero_why, for_nothing=for_nothing, leftovers=leftovers, bought_on=bought_on)
            except ValidationFailed as e:
                e.details = {**(e.details or {}), "line": at}      # which line of the screen: one item may stand on two
                raise
            for qty, value, tax, purchase_line_id, bonus in rows:
                lid = new_id()
                db.execute("INSERT INTO supplier_return_lines (id, return_id, item_id, batch_id, qty_base, unit_value,"
                           " reason, purchase_line_id, is_bonus, tax_value, no_invoice) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                           (lid, rid, item_id, batch_id, qty, value, reason, purchase_line_id, bonus, tax, int(bought_on == "")))
                inv.post_movement(db, ctx, item_id=item_id, qty_delta=-qty, batch_id=batch_id,
                                  movement_type="supplier_return",
                                  unit_cost=avg_cost(db, ctx.org_id, ctx.branch_id, item_id), ref_type="supplier_return",
                                  ref_id=rid, ref_line_id=lid, note=f"مرتجع للمورد {sup['name']}", reason=reason)
                total += qty * value + tax
                tax_total += tax
        db.execute("UPDATE supplier_returns SET total=?, tax_total=? WHERE id=? AND org_id=?",
                   (total, tax_total, rid, ctx.org_id))
        if total:
            db.execute("INSERT INTO supplier_ledger (id, org_id, supplier_id, amount, kind, ref_id, note, created_by)"
                       " VALUES (?,?,?,?,'return',?,?,?)", (new_id(), ctx.org_id, supplier_id, -total, rid,
                                                          f"مرتجع رقم {no}", ctx.user_id))
        audit.record(db, ctx, "supplier.return", "supplier_return", rid,
                     after={"supplier": supplier_id, "no": no, "total": total, "lines": len(clean),
                            "over_cost": over_cost or None, "approved_by": ctx.approver_id if over_cost else None,
                            "for_nothing": for_nothing or None})
        notify.emit(db, ctx, "supplier_return", "warning" if over_cost or for_nothing else "info",
                    f"مرتجع رقم {no} إلى {sup['name']} — {total / 100:,.2f} ج",
                    f"{len(clean)} صنف" + (f" · بقيمة أعلى من التكلفة: {(note or '').strip()[:200]}" if over_cost else "")
                    + "".join(f" · بلا قيمة: {z['why'] or 'الصنف ليس له تكلفة مسجلة'}" for z in for_nothing[:3]),
                    "supplier_return", rid)
    if not ctx.can("purchases.read"):
        # saved: answer without the slip this person may not read, never a 403 after the commit (#324 S6)
        return {"ok": True, "id": rid, "return_no": no}
    return get(db, ctx, rid)


def _lot_invoice_lines(db: Database, ctx: Context, supplier_id: str, item_id: str,
                       batch_id: str | None) -> tuple[list[dict], dict[str, dict], list[dict], int]:
    from ..purchasing.service import lot_receipts

    unmatched_credit: dict[str, int] = {}
    history_rows = lot_receipts(db, ctx, ctx.branch_id, item_id, batch_id, unmatched_credit=unmatched_credit)
    traced = [r for r in history_rows
              if r["supplier_id"] and r["invoice_status"] == "approved" and r["line_id"]]
    receipts = [r for r in traced if r["supplier_id"] == supplier_id]
    line_ids_by_invoice = {}
    for receipt in receipts:
        line_ids_by_invoice.setdefault(receipt["ref_id"], set()).add(receipt["line_id"])
    history = {(ctx.branch_id, item_id, batch_id): {r["id"]: r for r in receipts}}
    lines = {line["id"]: line for invoice_id, line_ids in line_ids_by_invoice.items()
             for line in _invoice_lines(db, ctx, invoice_id, line_ids=line_ids, receipt_history=history)}
    balance = sum(max(0, line["amount"]) - line["credited"] for line in lines.values())
    credit_remaining = max(0, balance - unmatched_credit.get(supplier_id, 0))
    return receipts, lines, traced, credit_remaining


def _zero_needs_a_reason(db: Database, ctx: Context, item_id: str, batch_id: str | None, worth: int, why: str,
                         for_nothing: list | None) -> None:
    """A typed zero where the supplier was paid: the goods left the shelf, his account did not move, and nothing was
    asked (full review, area 1, finding 3). It passes with a reason of its own, kept in the audit and in the owner's
    notice: the note of the return is usually the representative's name (independent review of 922)."""
    if worth <= 0:
        return
    if len(why) < 3:
        name = db.one("SELECT coalesce(name_en, name_ar) n FROM items WHERE id=? AND org_id=?", (item_id, ctx.org_id))["n"]
        raise ValidationFailed(msg("returns.zero_value_reason", name=name, amount=f"{worth / 100:,.2f}"),
                               code="zero_reason_required", details={"item_id": item_id, "batch_id": batch_id, "worth": worth})
    if for_nothing is not None:
        for_nothing.append({"item_id": item_id, "worth": worth, "why": why})


def _lot_return_rows(db: Database, ctx: Context, supplier_id: str, item_id: str,
                     batch_id: str | None, qty: int, value: int | None, *, line_total: int | None = None,
                     explicit_unit_values: bool, note: str | None = None, over_cost: list | None = None,
                     zero_why: str = "", for_nothing: list | None = None, leftovers: bool = False, bought_on: str | None = None) -> list[tuple]:
    """`value` is a typed figure per unit; `line_total` a typed figure for the whole line (boxes x the box value the
    screen shows, owner 15/12/2026). Neither: the line is credited at this supplier's own cost. `bought_on`: the purchase
    line the boxes came on, when the paper names it: its units alone, at its price, and refused when it has fewer left; empty: the
    units of the lot that no invoice of this program brought, alone, at their own cost."""
    cost = _unit_cost(db, ctx, item_id, batch_id, supplier_id, no_invoice=bought_on == "")
    # Some clients echo an unchanged unit suggestion. An explicit zero is a zero-credit return.
    proposed = {_half_up(cost) if cost is not None else 0, _unit_value(db, ctx, item_id, batch_id)}
    at_cost = (value is None and line_total is None) or (
        value is not None and not explicit_unit_values and cost is not None and value > 0 and value in proposed)
    want = qty * value if value is not None else line_total       # the typed credit for the line, whole piasters
    receipts, lines, traced, credit_remaining = _lot_invoice_lines(db, ctx, supplier_id, item_id, batch_id)
    if bought_on is not None:
        receipts = [r for r in receipts if r["line_id"] == bought_on]
        left = sum(r["on_shelf"] for r in receipts) if bought_on else inv.batch_qty(db, ctx.org_id, ctx.branch_id, item_id, batch_id) - sum(r["on_shelf"] for r in traced)
        traced = traced if bought_on else []
        if qty > left:                    # a count or a write-off took them since: never another invoice's in silence
            name = db.one("SELECT coalesce(name_en, name_ar) n FROM items WHERE id=? AND org_id=?", (item_id, ctx.org_id))["n"]
            raise Conflict(msg("returns.named_line_short", name=name, left=left, qty=qty), code="return_line_short",
                           details={"item_id": item_id, "batch_id": batch_id, "left": left, "qty": qty})
    # what this supplier may take back now: the units of his receipts still ON THE SHELF (Codex audit 10/12/2026
    # P1). A receipt whose units were all sold still had «left» and the return took another supplier's units.
    available = sum(r["on_shelf"] for r in receipts)
    if traced and not available and want == 0:
        on_hand = inv.batch_qty(db, ctx.org_id, ctx.branch_id, item_id, batch_id)
        if qty <= on_hand - sum(r["on_shelf"] for r in traced):
            # The selected supplier has no receipt units left, so ledger replay cannot assign this return to one.
            _zero_needs_a_reason(db, ctx, item_id, batch_id, _half_up((cost or 0) * qty), zero_why, for_nothing)
            return [(qty, 0, 0, None, 0)]
    if not receipts:
        if traced:
            raise Conflict(msg("returns.supplier_mismatch"),
                           code="return_supplier_mismatch")
        if not at_cost:
            if want == 0 and cost is not None:
                _zero_needs_a_reason(db, ctx, item_id, batch_id, _half_up(cost * qty), zero_why, for_nothing)
            elif want == 0 and for_nothing is not None:
                for_nothing.append({"item_id": item_id, "worth": None, "why": zero_why or None})
            cap, bound = _value_cap(db, ctx, item_id, batch_id, cost)
            # the bound is held exactly: whole piasters against a box, the cost per unit as it is (never rounded up)
            if (want * bound[1] > bound[0] * qty) if isinstance(bound, tuple) else (Decimal(want) > bound * qty):
                # review c12: no invoice to cap the credit, so above the item's cost is a rare exception
                # (owner / manager on the screen, with the reason written in the note), like an advance payment
                name = db.one("SELECT coalesce(name_en, name_ar) n FROM items WHERE id=? AND org_id=?",
                              (item_id, ctx.org_id))["n"]
                if value is not None:
                    what = f"«{name}»: قيمة الوحدة ({value / 100:,.2f} ج) أعلى من تكلفته ({cap / 100:,.2f} ج)"
                else:                       # a typed box value: the line's figure against the line's cost
                    what = f"«{name}»: قيمة المرتجع ({want / 100:,.2f} ج) أعلى من تكلفة الكمية ({cap * qty / 100:,.2f} ج)"
                if len((note or "").strip()) < 3:
                    raise ValidationFailed(msg("returns.reason_required", what=what),
                                           code="reason_required", details={"cap": cap, "value": value, "line_total": want})
                if not ctx.allowed("purchases.return_over_cost"):
                    raise Forbidden(what, code="approval_required",
                                    details={"permission": "purchases.return_over_cost",
                                             "label": "مرتجع للمورد بقيمة أعلى من التكلفة", "cap": cap, "value": value,
                                             "line_total": want})
                if over_cost is not None:
                    over_cost.append({"item_id": item_id, "unit_value": value, "line_total": want, "cap": cap})
        elif cost is None:
            # nothing typed and nothing known: it went out at 0.00 with no word. Who sees the values writes one (a zero
            # too); for another the return is kept, and the owner's notice says it carries no value
            if ctx.can("costs.read") or ctx.can("suppliers.pay"):
                name = db.one("SELECT coalesce(name_en, name_ar) n FROM items WHERE id=? AND org_id=?", (item_id, ctx.org_id))["n"]
                raise ValidationFailed(msg("returns.value_needed", name=name), code="value_required", details={"item_id": item_id})
            if for_nothing is not None:
                for_nothing.append({"item_id": item_id, "worth": None, "why": None})
        total = (_half_up(cost * qty) if cost is not None else 0) if at_cost else want
        return [(q, unit, 0, None, 0) for q, unit in _pieces(qty, total)]

    if qty > available:
        raise Conflict(f"الكمية أكبر من المتبقي في فواتير المورد لهذه التشغيلة؛ المتاح {available} وحدة",
                       code="return_exceeds")

    plan = [(line_id, paid, bonus, *line_value(lines[line_id], paid)) if paid else (line_id, paid, bonus, 0, 0)
            for line_id, paid, bonus in _plan(receipts, lines, qty, leftovers=leftovers)]
    if leftovers and at_cost and any(lines[i]["bonus_units"] and paid + bonus != lines[i]["paid_units"] + lines[i]["bonus_units"] for i, paid, bonus, _, _ in plan):
        # nobody here knows which of the boxes left were the paid ones: the supplier's paper says what each is worth. A line that goes back
        # whole asks nothing: it is worth what was paid for it, as in any return
        raise ValidationFailed(msg("returns.bonus_value_needed", name=lines[plan[0][0]]["name"]), code="value_required", details={"item_id": item_id})

    limit = min(credit_remaining, sum(net + tax for _, _, _, net, tax in plan))
    if not at_cost and want == 0:
        _zero_needs_a_reason(db, ctx, item_id, batch_id, limit, zero_why, for_nothing)
    if not at_cost and want > limit:
        raise Conflict(f"قيمة المرتجع أكبر من قيمة الكمية في فواتير المورد؛ الحد الأقصى {limit} قرش",
                       code="return_value_exceeds")
    remaining_credit = limit if at_cost else want
    rows = []
    for line_id, paid, bonus, net, tax in plan:
        if paid:
            credit = min(remaining_credit, net + tax)
            tax = min(tax, credit) if at_cost else 0
            rows.extend((q, unit, 0, line_id, 0) for q, unit in _pieces(paid, credit - tax))
            if tax:
                q, unit, _, _, _ = rows[-1]
                rows[-1] = (q, unit, tax, line_id, 0)
            remaining_credit -= credit
        if bonus:
            rows.append((bonus, 0, 0, line_id, 1))
    return rows


def get(db: Database, ctx: Context, rid: str, *, on_paper: bool = False) -> dict:
    """`on_paper`: the slip the supplier's representative signs. It names what he takes, whoever prints it: «صنف مخفي»
    on it is a signature on nothing, and the person has just returned that item by its name."""
    ctx.require("purchases.read")
    r = db.one("SELECT r.*, s.name supplier, s.supplier_type, u.full_name by_name FROM supplier_returns r"
               " JOIN suppliers s ON s.id=r.supplier_id LEFT JOIN users u ON u.id=r.created_by WHERE r.id=? AND r.org_id=?",
               (rid, ctx.org_id))
    if not r:
        raise NotFound("المرتجع غير موجود")
    out = dict(r)
    out["lines"] = [dict(x) | {"reason_label": REASONS.get(x["reason"], x["reason"])} for x in db.all(
        "SELECT l.*, i.name_en, i.name_ar, i.pack_size, i.base_unit_name, b.batch_no, b.expiry_date FROM supplier_return_lines l"
        " JOIN items i ON i.id=l.item_id LEFT JOIN batches b ON b.id=l.batch_id WHERE l.return_id=?"
        " ORDER BY i.name_en, l.rowid", (rid,))]
    from .purchase_plan import HIDDEN_LABEL, _hidden_of
    hidden = set() if on_paper else _hidden_of(db, ctx, [x["item_id"] for x in out["lines"]])
    for x in out["lines"]:
        if x["item_id"] in hidden:
            x.update(name_en=HIDDEN_LABEL, name_ar=HIDDEN_LABEL)
    if not (ctx.can("suppliers.pay") or ctx.can("costs.read")):
        out.pop("total", None)
        out.pop("tax_total", None)
        for x in out["lines"]:
            x.pop("unit_value", None)
            x.pop("tax_value", None)
    return out


def slip_lines(lines: list[dict]) -> list[dict]:
    """The return's lines as the printed slip shows them, in the supplier's boxes (owner 15/12/2026). A box line is
    stored as pieces of whole piasters a unit (two boxes of 154.33 are 4 units at 51.44 and 2 at 51.45, `_pieces`),
    so the pieces of one line are put back together: the quantity is told in boxes and the value is their exact sum.
    The box price shown is that sum over the boxes, half up, for reading only; the total is never rebuilt from it."""
    out: list[dict] = []
    for l in lines:
        # not by purchase line: a box drawn from two receipts of the same lot is still one box on the slip
        key = (l["item_id"], l.get("batch_id"), l.get("reason"), bool(l.get("is_bonus")))
        net = (l["unit_value"] * l["qty_base"]) if "unit_value" in l else None
        g = next((x for x in out if x["key"] == key), None)
        if g is not None:
            g["qty_base"] += l["qty_base"]
            if net is not None:
                g["net"] += net
                g["tax"] += l.get("tax_value") or 0
            continue
        out.append({"key": key, "name": l.get("name_en") or l.get("name_ar") or "", "batch_no": l.get("batch_no"),
                    "expiry_date": l.get("expiry_date"), "reason_label": l.get("reason_label") or "",
                    "is_bonus": bool(l.get("is_bonus")), "pack_size": max(1, int(l.get("pack_size") or 1)),
                    "qty_base": l["qty_base"], "net": net, "tax": (l.get("tax_value") or 0) if net is not None else None})
    for g in out:
        ps, q = g.pop("pack_size"), g["qty_base"]
        boxes, extra = divmod(q, ps)
        g["boxes"] = boxes
        g["qty_text"] = (f"{boxes} علبة" if boxes else "") + (" + " if boxes and extra else "") + \
                        (f"{extra} وحدة" if extra else "")
        if g["net"] is not None:
            g["value"] = g["net"] + g["tax"]
            per = boxes if boxes and not extra else q            # a legacy line in strips: per unit
            g["box_price"] = (2 * g["net"] + per) // (2 * per)   # half up, integers only, display
            g["price_per"] = "علبة" if boxes and not extra else "وحدة"
        del g["key"]
    return out


def listing(db: Database, ctx: Context, date_from: str, date_to: str, supplier_id: str | None = None) -> dict:
    from ..sales.service import local_day_bounds
    ctx.require("purchases.read")
    try:
        d1, d2 = date.fromisoformat(date_from), date.fromisoformat(date_to)
    except (TypeError, ValueError):
        raise ValidationFailed("اختر الفترة")
    q = ("SELECT r.id, r.return_no, r.total, r.created_at, r.note, s.name supplier, u.full_name by_name,"
         " (SELECT count(*) FROM supplier_return_lines l WHERE l.return_id=r.id) lines FROM supplier_returns r"
         " JOIN suppliers s ON s.id=r.supplier_id LEFT JOIN users u ON u.id=r.created_by"
         " WHERE r.org_id=? AND r.created_at>=? AND r.created_at<?")
    p: list = [ctx.org_id, local_day_bounds(d1)[0], local_day_bounds(d2)[1]]
    if supplier_id:
        q += " AND r.supplier_id=?"
        p.append(supplier_id)
    rows = [dict(x) for x in db.all(q + " ORDER BY r.created_at DESC", tuple(p))]
    show = ctx.can("suppliers.pay") or ctx.can("costs.read")
    if not show:
        for x in rows:
            x.pop("total", None)
    return {"from": d1.isoformat(), "to": d2.isoformat(), "rows": rows,
            "total": sum(x.get("total", 0) for x in rows) if show else None}


# -------------------------------------------------------------------------- part 3 item 6b: return from the invoice
def _invoice(db: Database, ctx: Context, supplier_id: str, invoice_no: str | None = None, invoice_id: str | None = None):
    q = ("SELECT * FROM purchase_invoices WHERE org_id=? AND supplier_id=? AND status='approved' AND "
         + ("id=?" if invoice_id else "invoice_no=?") + " ORDER BY approved_at DESC LIMIT 1")
    r = db.one(q, (ctx.org_id, supplier_id, invoice_id or str(invoice_no or "").strip()))
    if not r:
        raise NotFound(msg("returns.invoice_not_found"))
    return r


def _invoice_lines(db: Database, ctx: Context, inv_id: str, *, line_ids: set[str] | None = None,
                   receipt_history: dict | None = None) -> list[dict]:
    """Each line of an approved invoice with what is still returnable of it. Two rules from the Codex reviews of
    part 3 (#396, #397): the line's amount is what approval charged for it, the invoice-level discount and tax
    spread over the lines by amount (`_spread`: floor shares, the leftover to the largest remainders, so the
    lines add up to the supplier's charge); and a return made earlier by item and lot that took this receipt's units counts as
    returned from this line (paid units first), so the same units are never returned twice."""
    from ..purchasing.service import lot_receipts
    head = db.one("SELECT extra_discount, extra_tax FROM purchase_invoices WHERE id=? AND org_id=?", (inv_id, ctx.org_id))
    rows = [dict(l) for l in db.all(
        "SELECT l.*, i.name_en, i.name_ar, i.pack_size FROM purchase_invoice_lines l JOIN items i ON i.id=l.item_id"
        " WHERE l.invoice_id=? AND l.org_id=? ORDER BY l.line_no", (inv_id, ctx.org_id))]
    amounts = [effective_amount(l) or 0 for l in rows]
    shares = _spread((head["extra_tax"] or 0) - (head["extra_discount"] or 0), amounts)
    out = []
    receipt_history = receipt_history if receipt_history is not None else {}
    for l, amount, share in zip(rows, amounts, shares):
        if line_ids is not None and l["id"] not in line_ids:
            continue
        mv = db.one("SELECT id, batch_id, branch_id FROM stock_movements WHERE org_id=? AND ref_type='purchase_invoice'"
                    " AND ref_id=? AND ref_line_id=? AND movement_type='purchase' ORDER BY rowid LIMIT 1",
                    (ctx.org_id, inv_id, l["id"]))
        back = {r["is_bonus"]: r["q"] for r in db.all(
            "SELECT r.is_bonus, coalesce(sum(r.qty_base),0) q FROM supplier_return_lines r JOIN supplier_returns h"
            " ON h.id=r.return_id AND h.org_id=? WHERE r.purchase_line_id=? GROUP BY r.is_bonus", (ctx.org_id, l["id"]))}
        ps = l["pack_size"] or 1
        paid_units, bonus_units = (l["qty"] or 0) * ps, (l["bonus_qty"] or 0) * ps
        paid_back, bonus_back, left = back.get(0, 0), back.get(1, 0), paid_units + bonus_units
        credited = 0
        if mv:
            lot = (mv["branch_id"], l["item_id"], mv["batch_id"])
            if lot not in receipt_history:
                receipt_history[lot] = {p["id"]: p for p in lot_receipts(db, ctx, *lot)}
            me = receipt_history[lot].get(mv["id"])
            if me:
                by_lot = sum(t[0] for t in me["took"] if not t[2])        # earlier returns by item and lot
                take = min(by_lot, paid_units - paid_back)
                paid_back, bonus_back = paid_back + take, bonus_back + (by_lot - take)
                left = me["on_shelf"]          # what of this line is still on the shelf to return (Codex P1)
                credited = sum(t[1] for t in me["took"])
        out.append({"id": l["id"], "line_no": l["line_no"], "item_id": l["item_id"], "name": l["name_en"] or l["name_ar"],
                    "pack_size": ps, "batch_id": mv["batch_id"] if mv else None, "batch_no": l["batch_no"],
                    "expiry_date": l["expiry_date"], "paid_units": paid_units, "bonus_units": bonus_units,
                    "paid_returned": paid_back, "bonus_returned": min(bonus_back, bonus_units), "receipt_left": left,
                    "credited": credited, "qty_packs": l["qty"] or 0, "unit_net_price": None if l["unit_net_price"] is None
                    else l["unit_net_price"] + (l["distributor_margin"] or 0),     # the pack's cost (B3)
                    "tax_amount": l["tax_amount"] or 0,
                    "amount": amount + share, "invoice_adjustment": share,
                    "line_total": l["line_total"], "on_hand": inv.batch_qty(db, ctx.org_id, mv["branch_id"], l["item_id"],
                                                                            mv["batch_id"]) if mv else 0})
    return out


def boxes_left(db: Database, org_id: str, asked) -> dict[tuple[str, str], int]:
    """{(invoice, item): the boxes left of that purchase}, for their labels: the boxes bought and the bonus, less what went back
    to the supplier on it, never below zero. An opened box counts, and nothing is left of a cancelled purchase.
    asked: pairs (invoice, item), or (invoice, None) for all its items; in the order of the days they are read together."""
    out: dict[tuple[str, str], int] = {}
    for r in db.all(
            "WITH k AS MATERIALIZED (SELECT value->>0 inv, value->>1 item FROM json_each(?))"
            " SELECT l.invoice_id, l.item_id, (l.qty + l.bonus_qty) * coalesce(i.pack_size, 1) units, coalesce(i.pack_size, 1) pack,"
            " (SELECT coalesce(sum(b.qty_base), 0) FROM supplier_return_lines b JOIN supplier_returns h ON h.id=b.return_id"
            "   AND h.org_id=l.org_id WHERE b.purchase_line_id=l.id) back"
            " FROM k CROSS JOIN purchase_invoices p ON p.id=k.inv AND p.org_id=? AND p.status='approved'"
            " CROSS JOIN purchase_invoice_lines l ON l.invoice_id=p.id AND +l.org_id=p.org_id AND (k.item IS NULL OR l.item_id=k.item)"
            " JOIN items i ON i.id=l.item_id", (json.dumps([list(a) for a in dict.fromkeys(asked)]), org_id)):
        k = (r["invoice_id"], r["item_id"])
        out[k] = out.get(k, 0) + max(0, -(-(r["units"] - r["back"]) // r["pack"]))
    return out


INVOICE_PICK_CAP = 50


def invoices_for(db: Database, ctx: Context, supplier_id: str, item_id: str | None = None) -> list[dict]:
    """The supplier's approved purchase invoices to pick one to return from (review h7: the person has the item,
    not the invoice number), newest first. With an item: whether it is on each invoice, and the invoices that
    carry it are always among those sent, however old. The total only for who may see purchase values."""
    ctx.require("purchases.approve")
    if not supplier_id:
        return []
    item_id = item_id or None
    rows = [dict(r) for r in db.all(
        "SELECT pi.id, pi.invoice_no, pi.serial_no, pi.invoice_date, pi.approved_at,"
        f" {paper_day_sql('pi.invoice_date', 'pi.approved_at')} day, coalesce(pi.computed_total, pi.declared_total) total,"
        " EXISTS(SELECT 1 FROM purchase_invoice_lines l WHERE l.invoice_id=pi.id AND l.org_id=pi.org_id"
        "        AND l.item_id=?) has_item"
        " FROM purchase_invoices pi WHERE pi.org_id=? AND pi.supplier_id=? AND pi.status='approved'"
        " ORDER BY has_item DESC, day DESC, pi.approved_at DESC"
        " LIMIT ?", (item_id, ctx.org_id, supplier_id, INVOICE_PICK_CAP))]
    rows.sort(key=lambda r: (r["day"], r["approved_at"] or ""), reverse=True)
    show = ctx.can("suppliers.pay") or ctx.can("costs.read")
    for r in rows:
        r["has_item"] = bool(r["has_item"]) if item_id else None
        if not show:
            r.pop("total")
    return rows


def from_invoice(db: Database, ctx: Context, supplier_id: str, invoice_no: str, invoice_id: str | None = None) -> dict:
    """The approved purchase invoice of this supplier with this number (or picked from the list by its id), with
    each line's paid and bonus units, what was already returned of each, the net price and the tax: the start of
    a return from the invoice."""
    ctx.require("purchases.approve")
    inv_row = _invoice(db, ctx, supplier_id, invoice_no=invoice_no, invoice_id=invoice_id or None)
    lines = _invoice_lines(db, ctx, inv_row["id"])              # named to whoever returns them: two hidden items that read the same
                                                                # would send the wrong one back (independent review of 922)
    for line in lines:
        line.pop("credited")
    show = ctx.can("suppliers.pay") or ctx.can("costs.read")
    if not show:
        for l in lines:
            for k in ("unit_net_price", "tax_amount", "line_total", "amount", "invoice_adjustment"):
                l.pop(k, None)
    return {"invoice_id": inv_row["id"], "invoice_no": inv_row["invoice_no"], "invoice_date": inv_row["invoice_date"],
            "lines": lines}


def _spread(adj: int, amounts: list[int]) -> list[int]:
    """The invoice-level tax (+) or discount (-) over the lines by amount, integers that add up to adj exactly:
    each line its floor share, the leftover piasters one by one to the largest remainders, and a discount never
    takes a line below zero while another line can carry it (Codex P1 round 6: [1000 x4, 1] with a 2-piaster
    discount gave the last line -1)."""
    n, whole = len(amounts), sum(max(0, a) for a in amounts)
    if not n or not adj:
        return [0] * n
    if whole <= 0:
        return [adj] + [0] * (n - 1)
    size, sign = abs(adj), (1 if adj > 0 else -1)
    base = [size * max(0, a) // whole for a in amounts]
    rest = size - sum(base)
    order = sorted(range(n), key=lambda i: (-(size * max(0, amounts[i]) % whole), i))
    while rest:
        moved = False
        for i in order:
            if rest and (sign > 0 or amounts[i] - base[i] - 1 >= 0):
                base[i] += 1
                rest -= 1
                moved = True
        if not moved:                      # a discount bigger than the lines: the rest on the first line
            base[0] += rest
            rest = 0
    return [sign * b for b in base]


def _share(amount: int, part: int, whole: int) -> int:
    """part/whole of a whole-piaster amount, half up, integers only."""
    return (amount * part * 2 + whole) // (2 * whole) if whole else 0


def line_value(l: dict, paid_units: int) -> tuple[int, int]:
    """(net, tax) credited for `paid_units` of an invoice line: the net invoice price of those units (owner
    #310: the box at the invoice's net price) and their share of the line's tax. Returning everything still
    left of a line credits exactly what is left of it, never a piaster more or less."""
    # what approval charged the supplier for this line (validation.effective_amount, tax included, plus its share
    # of the invoice discount/tax), never a total rebuilt from a rounded unit price (Codex P1 on #396). The tax is
    # never more than that amount: an invoice discount can leave less than the line's tax (Codex P1, round 5)
    charged = max(0, l["amount"] or 0)
    tax = min(l["tax_amount"] or 0, charged)
    total_net = charged - tax
    done = l["paid_returned"]
    whole = l["paid_units"]
    end = min(done + paid_units, whole)
    net_share = _share(total_net, end, whole) - _share(total_net, done, whole)
    tax_share = _share(tax, end, whole) - _share(tax, done, whole)
    # Legacy lot returns may have credited more than their share of this receipt.
    credit = min(net_share + tax_share, max(0, charged - l.get("credited", 0)))
    tax_share = min(tax_share, credit)
    return credit - tax_share, tax_share


def create_from_invoice(db: Database, ctx: Context, supplier_id: str, invoice_id: str, lines: list[dict], *,
                        credit_note_no: str | None = None, note: str | None = None,
                        partial_bonus_reason: str | None = None) -> dict:
    """A return to the supplier from one approved purchase invoice. lines: [{purchase_line_id, paid_units,
    bonus_units, reason}]. Paid units are credited at the line's net price plus their share of its tax; bonus
    units go back on their own line at 0. Default settlement: on the supplier's account. A line that came with
    bonus units is returned whole (paid + bonus, owner #310) unless the person may return part of it
    (`purchases.return_bonus_part`) and writes why."""
    ctx.require("purchases.approve")
    sup = db.one("SELECT id, name FROM suppliers WHERE id=? AND org_id=?", (supplier_id, ctx.org_id))
    if not sup:
        raise NotFound(msg("purchase.supplier_missing"))
    if not isinstance(lines, list) or not lines or len(lines) > MAX_LINES:
        raise ValidationFailed("أضف الأصناف المرتجعة")
    cn = (str(credit_note_no).strip()[:40] or None) if credit_note_no else None
    why = (partial_bonus_reason or "").strip()[:200]
    with db.transaction():
        inv_row = _invoice(db, ctx, supplier_id, invoice_id=invoice_id)
        if inv_row["branch_id"] != ctx.branch_id:      # its units are that branch's stock (independent review)
            raise Conflict(msg("returns.other_branch"), code="other_branch")
        by_id = {l["id"]: l for l in _invoice_lines(db, ctx, inv_row["id"])}
        plan, partial = [], []
        ids = [str(ln.get("purchase_line_id") or "") for ln in lines if isinstance(ln, dict)]
        if len(ids) != len(lines) or len(set(ids)) != len(ids):      # one entry per line (Codex P1 on #396)
            raise ValidationFailed(msg("returns.one_line_once"), code="duplicate_line")
        for ln in lines:
            l = by_id.get(str(ln.get("purchase_line_id") or ""))
            if not l:
                raise NotFound(msg("returns.line_not_in_invoice"))
            pu, bu, reason = ln.get("paid_units", 0), ln.get("bonus_units", 0), ln.get("reason")
            for v in (pu, bu):
                if not isinstance(v, int) or isinstance(v, bool) or v < 0:
                    raise ValidationFailed(msg("inventory.qty_invalid"))
            if not pu and not bu:
                continue
            ps = l["pack_size"]
            if ps > 1 and (pu % ps or bu % ps):
                # owner 05/12 and 15/12/2026: the supplier takes back whole boxes only, the box he delivered
                raise ValidationFailed(msg("returns.whole_box_needed_plain", name=l['name'], pack=ps),
                                       code="return_whole_box", details={"pack_size": ps, "paid_units": pu,
                                                                          "bonus_units": bu})
            if reason not in REASONS:
                raise ValidationFailed("اختر سبب المرتجع لكل صنف")
            if (pu > l["paid_units"] - l["paid_returned"] or bu > l["bonus_units"] - l["bonus_returned"]
                    or pu + bu > l["receipt_left"]):
                raise Conflict(msg("returns.exceeds_line", name=l['name']), code="return_exceeds")
            if l["bonus_units"] and (pu != l["paid_units"] - l["paid_returned"] or bu != l["bonus_units"] - l["bonus_returned"]):
                partial.append(l["name"])
            if inv.batch_qty(db, ctx.org_id, ctx.branch_id, l["item_id"], l["batch_id"]) < pu + bu:
                raise Conflict(msg("returns.insufficient_stock", name=l['name']), code="insufficient_stock")
            plan.append((l, pu, bu, reason))
        if not plan:
            raise ValidationFailed("اكتب كمية المرتجع", code="empty_return")
        _leave_what_is_put_apart(db, ctx, [(l["item_id"], l["batch_id"], pu + bu) for l, pu, bu, _ in plan])
        if partial:
            ctx.require("purchases.return_bonus_part")
            if len(why) < 3:
                raise ValidationFailed(msg("returns.bonus_line_whole"),
                                       code="bonus_line_whole", details={"items": partial})
        db.execute("INSERT INTO branch_counters (org_id, branch_id, kind, next_no) VALUES (?,?,'supplier_return',1)"
                   " ON CONFLICT(org_id, branch_id, kind) DO NOTHING", (ctx.org_id, ctx.branch_id))
        no = db.one("SELECT next_no FROM branch_counters WHERE org_id=? AND branch_id=? AND kind='supplier_return'",
                    (ctx.org_id, ctx.branch_id))["next_no"]
        db.execute("UPDATE branch_counters SET next_no=next_no+1 WHERE org_id=? AND branch_id=? AND kind='supplier_return'",
                   (ctx.org_id, ctx.branch_id))
        rid = new_id()
        rows, total, tax_total = [], 0, 0
        credit_left = {}
        for l, pu, bu, reason in plan:
            if pu:
                lot = (l["item_id"], l["batch_id"])
                if lot not in credit_left:
                    _, _, _, credit_left[lot] = _lot_invoice_lines(db, ctx, supplier_id, *lot)
                net, tax = line_value(l, pu)
                credit = min(net + tax, credit_left[lot])
                credit_left[lot] -= credit
                tax = min(tax, credit)
                net = credit - tax
                for q, v in _pieces(pu, net):
                    rows.append((l, q, v, 0, reason, 0))
                if tax:
                    rows[-1] = (*rows[-1][:5], tax)          # the line's tax on its last paid row
                total += net + tax
                tax_total += tax
            if bu:
                rows.append((l, bu, 0, 1, reason, 0))
        db.execute("INSERT INTO supplier_returns (id, org_id, branch_id, supplier_id, return_no, total, note, created_by,"
                   " purchase_invoice_id, credit_note_no, tax_total) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                   (rid, ctx.org_id, ctx.branch_id, supplier_id, no, total,
                    ((note or "").strip() + (f" — مرتجع جزئي من سطر عليه بونص: {why}" if partial else "")).strip(" —")[:300] or None,
                    ctx.user_id, inv_row["id"], cn, tax_total))
        for l, q, v, bonus, reason, tax in rows:
            lid = new_id()
            db.execute("INSERT INTO supplier_return_lines (id, return_id, item_id, batch_id, qty_base, unit_value, reason,"
                       " purchase_line_id, is_bonus, tax_value) VALUES (?,?,?,?,?,?,?,?,?,?)",
                       (lid, rid, l["item_id"], l["batch_id"], q, v, reason, l["id"], bonus, tax))
            inv.post_movement(db, ctx, item_id=l["item_id"], qty_delta=-q, batch_id=l["batch_id"],
                              movement_type="supplier_return", unit_cost=avg_cost(db, ctx.org_id, ctx.branch_id, l["item_id"]),
                              ref_type="supplier_return", ref_id=rid, ref_line_id=lid,
                              note=f"مرتجع للمورد {sup['name']} من فاتورة {inv_row['invoice_no'] or ''}".strip(), reason=reason)
        if total:
            db.execute("INSERT INTO supplier_ledger (id, org_id, supplier_id, amount, kind, ref_id, note, created_by)"
                       " VALUES (?,?,?,?,'return',?,?,?)", (new_id(), ctx.org_id, supplier_id, -total, rid,
                                                          f"مرتجع رقم {no}" + (f" — إشعار {cn}" if cn else ""), ctx.user_id))
        audit.record(db, ctx, "supplier.return", "supplier_return", rid,
                     after={"supplier": supplier_id, "no": no, "total": total, "tax": tax_total, "lines": len(rows),
                            "invoice": inv_row["id"], "credit_note": cn, "partial_bonus": why if partial else None})
        notify.emit(db, ctx, "supplier_return", "warning" if partial else "info",
                    f"مرتجع رقم {no} إلى {sup['name']} — {total / 100:,.2f} ج",
                    f"من فاتورة {inv_row['invoice_no'] or ''}" + (f" · مرتجع جزئي من سطر عليه بونص: {why}" if partial else ""),
                    "supplier_return", rid)
    if not ctx.can("purchases.read"):
        return {"ok": True, "id": rid, "return_no": no}
    return get(db, ctx, rid)
