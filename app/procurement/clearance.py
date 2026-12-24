"""«عرض التصريف»: a ready offer list of what sits on the shelf (owner's note 22/12/2026: «نخلص من ليستة الادوية النير
و الرواكد عشان فلوسها للتجديد» and «تصريف الرواكد عشان التجديد هنضيف عليهم نواقص عشان نحلي البضاعه»).

Three groups, whole boxes only:
- near: lots that end within the chosen months, only the boxes our own sales will not empty before the date;
- slow: items with no sale for the chosen days (the «الرواكد» report's own rule, E-Stock's months included) that were
  not bought in those days either;
- sweet: what makes the offer worth taking: an item a supplier told us he does not have (an order line marked «مش
  موجود عنده» in the last months) that we hold more of than we sell in a month. Never a box we need ourselves.

Read-only: nothing is stored, reserved, sold or sent, and no price changes. The buyer's Excel file carries no cost.
Never offered: an expired lot, a lot under a recall (confirmed or not decided yet), a lot that is not the pharmacy's own.
Money: integer piasters; a line's total is boxes x the price after discount, that price rounded once (discount_of).
"""
from __future__ import annotations

import io
import json
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction

from ..core.clock import local_day_bounds, local_today
from ..core.errors import NotFound, ValidationFailed
from ..core.expiry_rules import LAST_DAY
from ..core.messages import msg
from ..core.numbers import whole_number
from ..core.permissions import Context
from ..db import Database
from ..reports import deadstock_program
from ..reports.expiry import horizon_end
from . import demand
from . import purchase_plan as pp
from .service import NOT_COVER

# a lot a recall notice may be about and nobody decided yet is not handed to another buyer either
UNDECIDED = (" AND NOT EXISTS (SELECT 1 FROM recall_matches rp WHERE rp.org_id=sb.org_id AND rp.batch_id=sb.batch_key"
             " AND rp.status='pending')")
MONTHS_ALLOWED = (3, 6, 9, 12)
KEEP_DAYS_COVER = 30            # a sweetener leaves a month of our own sales on the shelf
MAX_LINES = 500
MAX_ROWS = 2000


def _lots(db: Database, ctx: Context, today: date, item_ids=None) -> dict[str, list[dict]]:
    """{item: its sellable lots, the earliest date first, the undated last}: ours, in date, under no recall."""
    pick, args = "", ()
    if item_ids is not None:
        pick, args = " AND i.id IN (SELECT value FROM json_each(?))", (json.dumps(sorted(item_ids)),)
    out: dict[str, list[dict]] = {}
    for r in db.all(
            "SELECT i.id item_id, i.code, coalesce(i.name_en, i.name_ar) label, i.pack_size, sb.batch_key, b.batch_no,"
            " b.expiry_date, sb.qty, coalesce(b.public_price, CASE WHEN sb.batch_key='' THEN i.untracked_public_price"
            " END, i.public_price) price FROM stock_balances sb LEFT JOIN batches b ON b.id=nullif(sb.batch_key,'')"
            " AND b.org_id=sb.org_id JOIN items i ON i.id=sb.item_id AND i.org_id=sb.org_id WHERE sb.org_id=? AND"
            " sb.branch_id=? AND sb.qty>0 AND i.status='active' AND i.is_service=0 AND (coalesce(i.hidden,0)=0 OR ?)"
            " AND (b.expiry_date IS NULL OR " + LAST_DAY + ">=?)" + NOT_COVER + UNDECIDED + pick +
            " ORDER BY i.id, b.expiry_date IS NULL, b.expiry_date, sb.batch_key",
            (ctx.org_id, ctx.branch_id, int(ctx.can("items.hidden")), today.isoformat(), *args)):
        out.setdefault(r["item_id"], []).append({**dict(r), "pack_size": max(int(r["pack_size"] or 1), 1)})
    return out


def _costs(db: Database, ctx: Context) -> dict[str, Decimal]:
    return {r["item_id"]: Decimal(r["avg_cost"]) for r in db.all(
        "SELECT item_id, avg_cost FROM item_costs WHERE org_id=? AND branch_id=?", (ctx.org_id, ctx.branch_id))
        if r["avg_cost"] and Decimal(r["avg_cost"]) > 0}


def _line(lot: dict, packs: int, cost: Decimal | None, **more) -> dict:
    from ..sales.service import cost_piasters
    price = lot["price"] or 0
    return {"item_id": lot["item_id"], "batch": lot["batch_key"] or "", "code": lot["code"], "label": lot["label"],
            "batch_no": lot["batch_no"], "expiry_date": lot["expiry_date"], "packs": packs, "price": price,
            "value": price * packs,
            "cost": cost_piasters(cost * lot["pack_size"] * packs * 100) if cost is not None else None, **more}


def offer(db: Database, ctx: Context, *, days: int = 90, months: int = 6, today: date | None = None) -> dict:
    """The lines the program proposes, group by group, the most money first."""
    ctx.require("inventory.read")
    ctx.require("costs.read")
    if months not in MONTHS_ALLOWED or days not in deadstock_program.DAYS_ALLOWED:
        raise ValidationFailed(msg("clearance.choice_invalid"))
    today = today or local_today()
    end = horizon_end(today, months).isoformat()
    lots, costs = _lots(db, ctx, today), _costs(db, ctx)
    dead = deadstock_program.report(db, ctx, days=days, today=today)
    still = {r["item_id"]: r for r in dead["rows"]}
    # the report hands over its 2,000 most valuable items; "slow_cut" says so when there are more
    m = demand.monthly(db, ctx, months=13, today=today)
    whole = m["months"][:-1]
    bought_since = local_day_bounds(today - timedelta(days=days))[0]

    def units(iid: str) -> list[int]:
        hist = m["items"].get(iid, {})
        return [int(hist.get(mo, {}).get("units", 0)) for mo in whole]

    def monthly(iid: str) -> Fraction:
        return pp.monthly_avg(units(iid))

    near, slow, taken = [], [], set()
    for iid, side in lots.items():
        # the report reads the program's own movements; a month uploaded from the old program is a sale too
        unsold = iid in still and not any(units(iid)[-(days // 30):])
        fresh = unsold and (still[iid]["last_purchase"] or "") >= bought_since      # just bought: still has its chance
        avg = Fraction(0) if unsold else monthly(iid)
        spent = 0                            # what the earlier lots take from our own sales is not counted twice
        for lot in side:
            packs, risk = lot["qty"] // lot["pack_size"], lot["qty"]
            exp = lot["expiry_date"]
            if exp and exp <= end:
                left = (date.fromisoformat(exp) - today).days
                sells = min(max(int(avg * left / 30) - spent, 0), lot["qty"])
                spent += sells
                risk = lot["qty"] - sells
                if risk // lot["pack_size"]:
                    near.append(_line(lot, risk // lot["pack_size"], costs.get(iid), why="near", days_left=left))
                    taken.add(iid)
            elif unsold and not fresh and packs:
                r = still[iid]
                slow.append(_line(lot, packs, costs.get(iid), why="slow", last_sale=r["last_sale"],
                                  last_sale_old_month=r["last_sale_old_month"]))
                taken.add(iid)
    sweet = []
    lacking = _lacking(db, ctx, today)
    for iid, supplier in lacking.items():
        if iid in taken or iid not in lots:
            continue
        side = lots[iid]
        spare = sum(x["qty"] for x in side) - -(-monthly(iid) * KEEP_DAYS_COVER // 30)
        for lot in reversed(side):           # our own customers empty the earliest dates; the spare comes off the end
            packs = min(int(spare), lot["qty"]) // lot["pack_size"]
            if packs > 0:
                sweet.append(_line(lot, packs, costs.get(iid), why="sweet", supplier=supplier))
                spare -= packs * lot["pack_size"]
    out = {"today": today.isoformat(), "until": end, "days": days, "months": months,
           "slow_cut": dead["truncated"],
           "history_since": dead["history_since"], "archive_unreadable": dead.get("archive_unreadable", False)}
    for name, rows in (("near", near), ("slow", slow), ("sweet", sweet)):
        rows.sort(key=lambda r: (-r["value"], r["label"] or "", r["expiry_date"] or "9"))
        known = [r["cost"] for r in rows if r["cost"] is not None]
        out[name] = {"rows": rows[:MAX_ROWS], "total": len(rows), "value": sum(r["value"] for r in rows),
                     "cost": sum(known), "unknown_cost": len(rows) - len(known)}
    return out


def _lacking(db: Database, ctx: Context, today: date) -> dict[str, str]:
    """{item: the supplier who did not have it}, from the tracked orders of the last KEEP_DAYS days, newest first."""
    since = pp._now(today - timedelta(days=pp.KEEP_DAYS))
    out: dict[str, str] = {}
    for o in reversed(pp._load(db, ctx.org_id)):
        if o.get("branch_id") != ctx.branch_id or str(o.get("created_at", "")) < since:
            continue
        for ln in o.get("lines", []):
            if ln.get("status") == "na":
                out.setdefault(str(ln.get("item_id")), o.get("supplier") or "")
    return out


def item_lines(db: Database, ctx: Context, item_id: str, *, today: date | None = None) -> dict:
    """The lots of one item the person adds by hand (a sweetener he knows about): every whole box on the shelf."""
    ctx.require("inventory.read")
    ctx.require("costs.read")
    lots = _lots(db, ctx, today or local_today(), {str(item_id)}).get(str(item_id), [])
    cost = _costs(db, ctx).get(str(item_id))
    rows = [_line(x, x["qty"] // x["pack_size"], cost, why="hand") for x in lots if x["qty"] >= x["pack_size"]]
    if not rows:
        raise NotFound(msg("clearance.item_no_stock"))
    return {"rows": rows}


def price(db: Database, ctx: Context, lines, *, today: date | None = None) -> dict:
    """The picked lines with their discount: what the buyer pays, what it cost us, and the difference. Each line is
    read again from the shelf: a lot sold, recalled or expired since the list was drawn is refused by name."""
    from ..sales.service import cost_piasters, discount_of
    ctx.require("inventory.read")
    ctx.require("costs.read")
    if not isinstance(lines, list) or not lines or len(lines) > MAX_LINES:
        raise ValidationFailed(msg("clearance.lines_invalid", limit=MAX_LINES))
    want: dict[tuple[str, str], tuple[int, int]] = {}
    for ln in lines:
        try:
            key = (str(ln["item_id"]), str(ln.get("batch") or ""))
            packs, bp = whole_number(ln["packs"]), whole_number(ln["discount_bp"])
        except (TypeError, ValueError, KeyError, AttributeError):
            raise ValidationFailed(msg("clearance.line_invalid")) from None
        if key in want or packs < 1 or not 0 <= bp < 10000:
            raise ValidationFailed(msg("clearance.line_invalid"))
        want[key] = (packs, bp)
    lots = _lots(db, ctx, today or local_today(), {k[0] for k in want})
    shelf = {(iid, x["batch_key"] or ""): x for iid, side in lots.items() for x in side}
    costs = _costs(db, ctx)
    rows, total, public, cost, unknown = [], 0, 0, Decimal(0), 0
    for key, (packs, bp) in want.items():
        lot = shelf.get(key)
        have = lot["qty"] // lot["pack_size"] if lot else 0
        if packs > have:
            it = db.one("SELECT coalesce(name_en, name_ar) n FROM items WHERE id=? AND org_id=?"
                        " AND (coalesce(hidden,0)=0 OR ?)", (key[0], ctx.org_id, int(ctx.can("items.hidden"))))
            if not it:
                raise NotFound(msg("purchase.item_missing"))
            raise ValidationFailed(msg("clearance.not_enough", name=it["n"], packs=have), code="not_enough")
        if not lot["price"]:
            raise ValidationFailed(msg("clearance.no_price", name=lot["label"]))
        c = costs.get(key[0])
        row = _line(lot, packs, c, discount_bp=bp)
        row["net"] = lot["price"] - discount_of(lot["price"], bp)
        row["total"] = row["net"] * packs
        rows.append(row)
        total += row["total"]
        public += row["value"]
        if c is None:
            unknown += 1
        else:
            cost += c * lot["pack_size"] * packs * 100
    known = sum(r["total"] for r in rows if r["cost"] is not None)
    cost_p = cost_piasters(cost)
    return {"rows": rows, "total": total, "public": public, "cost": cost_p, "unknown_cost": unknown,
            "profit": known - cost_p}


def workbook(db: Database, ctx: Context, lines, *, today: date | None = None) -> bytes:
    """The offer as the buyer gets it: item, expiry, boxes, public price, discount, price, total. No cost in it."""
    from openpyxl import Workbook

    from ..core.xlsx_safe import as_text
    p = price(db, ctx, lines, today=today)
    org = db.one("SELECT name FROM organizations WHERE id=?", (ctx.org_id,))
    wb = Workbook()
    ws = wb.active
    ws.title = "العرض"
    ws.sheet_view.rightToLeft = True
    ws.append(["عرض من", org["name"] if org else ""])
    ws.append(["الصنف", "الصلاحية", "الكمية (علبة)", "سعر الجمهور", "الخصم %", "سعر العلبة بعد الخصم", "الإجمالي"])
    for r in p["rows"]:
        exp = r["expiry_date"]
        ws.append([r["label"], f"{exp[5:7]}/{exp[:4]}" if exp else "", r["packs"], Decimal(r["price"]) / 100,
                   Decimal(r["discount_bp"]) / 100, Decimal(r["net"]) / 100, Decimal(r["total"]) / 100])
    ws.append(["الإجمالي", "", sum(r["packs"] for r in p["rows"]), "", "", "", Decimal(p["total"]) / 100])
    for row in ws.iter_rows(min_row=3, min_col=4, max_col=7):
        for c in row:
            c.number_format = "#,##0.00"
    ws.column_dimensions["A"].width = 42
    for col in "BCDEFG":
        ws.column_dimensions[col].width = 16
    as_text(wb)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
