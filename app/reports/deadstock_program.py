"""«الرواكد» from the program's own data (full review 15/12/2026, item 15 / UI P1-4).

The screen used to ask for three E-Stock exports and said the sales were still on E-Stock; since 21/11/2026 the
program itself is the cashier. This is the same question asked of the program: every item with stock in this
branch that has not sold for N days, with when it last sold and was last bought.

Read only. The pharmacy's own stock in this branch (never a hospital-owned lot), hidden items only for a person
who may see them, the cost only for a person with costs.read. Most valuable first (owner: lists go from the most
expensive down).
"""
from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from ..core.clock import local_day_bounds, local_today
from ..core.errors import ValidationFailed
from ..core.messages import msg
from ..core.permissions import Context
from ..db import Database
from ..sales.service import cost_piasters, retail_value

DAYS_ALLOWED = (30, 60, 90, 180, 365)
ROWS_MAX = 2000


def report(db: Database, ctx: Context, *, days: int = 90, today=None) -> dict:
    ctx.require("inventory.read")
    if isinstance(days, bool) or days not in DAYS_ALLOWED:
        raise ValidationFailed(msg("report.deadstock_days_invalid"), code="deadstock_days_invalid")
    today = today or local_today()
    since = local_day_bounds(today - timedelta(days=days))[0]
    hidden_ok = int(ctx.can("items.hidden"))
    # stock of the pharmacy's own lots in this branch, per item
    stock = db.all(
        "SELECT sb.item_id, sum(sb.qty) qty FROM stock_balances sb"
        " LEFT JOIN batches b ON b.id=nullif(sb.batch_key,'') AND b.org_id=sb.org_id"
        " JOIN items i ON i.id=sb.item_id AND i.org_id=sb.org_id"
        " WHERE sb.org_id=? AND sb.branch_id=? AND sb.qty>0 AND coalesce(b.owner,'pharmacy')='pharmacy'"
        " AND (i.hidden=0 OR ?) GROUP BY sb.item_id", (ctx.org_id, ctx.branch_id, hidden_ok))
    if not stock:
        return _empty(days, today, db, ctx)
    # last sale and last purchase of the pharmacy's own lots (a hospital-store sale is not the pharmacy's demand)
    moves = {r["item_id"]: r for r in db.all(
        "SELECT m.item_id,"
        " max(CASE WHEN m.movement_type='sale' THEN m.created_at END) last_sale,"
        " max(CASE WHEN m.movement_type='purchase' THEN m.created_at END) last_purchase"
        " FROM stock_movements m LEFT JOIN batches b ON b.id=m.batch_id AND b.org_id=m.org_id"
        " WHERE m.org_id=? AND m.branch_id=? AND coalesce(b.owner,'pharmacy')='pharmacy'"
        " AND m.movement_type IN ('sale','purchase') GROUP BY m.item_id",
        (ctx.org_id, ctx.branch_id))}
    items = {r["id"]: r for r in db.all(
        "SELECT id, name_en, name_ar, code, pack_size, public_price, base_unit_name, pack_unit_name FROM items WHERE org_id=?", (ctx.org_id,))}
    costs = {}
    show_cost = ctx.can("costs.read")
    if show_cost:
        costs = {r["item_id"]: r["avg_cost"] for r in db.all(
            "SELECT item_id, avg_cost FROM item_costs WHERE org_id=? AND branch_id=?", (ctx.org_id, ctx.branch_id))}
    rows = []
    for s in stock:
        m = moves.get(s["item_id"])
        last_sale = m["last_sale"] if m else None
        if last_sale and last_sale >= since:
            continue                                   # sold inside the period: not dead
        it = items.get(s["item_id"])
        if not it:
            continue
        qty = int(s["qty"])
        row = {"item_id": it["id"], "name": it["name_en"] or it["name_ar"], "name_ar": it["name_ar"],
               "code": it["code"], "qty": qty, "pack_size": it["pack_size"] or 1,
               "base_unit_name": it["base_unit_name"], "pack_unit_name": it["pack_unit_name"],
               "last_sale": last_sale, "last_purchase": m["last_purchase"] if m else None,
               "value_price": retail_value(qty, it["public_price"] or 0, it["pack_size"] or 1)}
        if show_cost:
            c = costs.get(it["id"])
            row["value_cost"] = cost_piasters(Decimal(c) * qty * 100) if c else None
        rows.append(row)
    key = (lambda r: (r.get("value_cost") or 0, r["value_price"])) if show_cost else (lambda r: r["value_price"])
    rows.sort(key=key, reverse=True)
    out = {"days": days, "today": today.isoformat(), "show_cost": show_cost, "items": len(rows),
           "value_price": sum(r["value_price"] for r in rows), "truncated": len(rows) > ROWS_MAX,
           "rows": rows[:ROWS_MAX], "history_since": _history_since(db, ctx)}
    if show_cost:
        out["value_cost"] = sum(r.get("value_cost") or 0 for r in rows)
        out["unknown_cost"] = sum(1 for r in rows if r.get("value_cost") is None)
    return out


def _history_since(db: Database, ctx: Context) -> str | None:
    """The first sale this program recorded in this branch: before it, sales were on the old program, so an item
    «not sold since» that day may have sold there. The screen says so instead of calling it dead."""
    r = db.one("SELECT min(created_at) d FROM stock_movements WHERE org_id=? AND branch_id=? AND movement_type='sale'",
               (ctx.org_id, ctx.branch_id))
    return r["d"] if r and r["d"] else None


def _empty(days, today, db, ctx) -> dict:
    out = {"days": days, "today": today.isoformat(), "show_cost": ctx.can("costs.read"), "items": 0,
           "value_price": 0, "truncated": False, "rows": [], "history_since": _history_since(db, ctx)}
    if out["show_cost"]:
        out["value_cost"] = 0
        out["unknown_cost"] = 0
    return out
