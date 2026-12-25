"""«الرواكد» from the program's own data (full review 15/12/2026, item 15 / UI P1-4).

The screen used to ask for three E-Stock exports and said the sales were still on E-Stock; since 21/11/2026 the
program itself is the cashier. This is the same question asked of the program: every item with stock in this
branch that has not sold for N days, with when it last sold and was last bought.

Read only. The pharmacy's own stock in this branch (never a hospital-owned lot), hidden items only for a person
who may see them, the cost only for a person with costs.read. Most valuable first (owner: lists go from the most
expensive down).
"""
from __future__ import annotations

import json
from datetime import timedelta
from decimal import Decimal

from ..core.clock import local_day_bounds, local_today
from ..core.errors import ValidationFailed
from ..core.messages import msg
from ..core.permissions import Context
from ..db import Database
from ..inventory.service import no_cost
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
    # last REAL sale and purchase of the pharmacy's own lots: an invoice whose units all came back (voided or
    # returned) is not a time it sold, and a purchase reversed whole is not a purchase (smart_order's rule; review)
    # The ledger is asked twice about the sales, not walked whole: once for the period (what sold in it is not on this list), then
    # for the items that are left, each from its own rows. All of it, item after item, took 22 s on the counter's machine after
    # three years of work (23/12/2026). `+m.branch_id` keeps SQLite off the branch's index, which is that walk.
    _own = (" FROM stock_movements m LEFT JOIN batches b ON b.id=m.batch_id AND b.org_id=m.org_id"
            " WHERE m.org_id=? AND +m.branch_id=? AND coalesce(b.owner,'pharmacy')='pharmacy'")
    _sales = " AND m.movement_type IN ('sale','sale_return') AND (m.movement_type='sale' OR m.ref_type IN ('sale','sale_void'))"
    # sold in the period: an invoice whose rows since then are not all back. If one of its returns is older than the period (a clock
    # that was put back), the item is not decided here but below, by all its rows
    sold_inside = {r["item_id"] for r in db.all(
        "WITH w AS MATERIALIZED (SELECT m.item_id, coalesce(m.ref_id,'') ref, m.qty_delta" + _own + _sales + " AND m.created_at>=?)"
        " SELECT DISTINCT g.item_id FROM (SELECT item_id, ref FROM w GROUP BY item_id, ref HAVING sum(qty_delta) < 0) g"
        " WHERE NOT EXISTS (SELECT 1 FROM stock_movements e WHERE e.org_id=? AND e.item_id=g.item_id AND e.movement_type='sale_return'"
        " AND coalesce(e.ref_id,'')=g.ref AND +e.created_at<?)", (ctx.org_id, ctx.branch_id, since, ctx.org_id, since))}
    stock = [st for st in stock if st["item_id"] not in sold_inside]
    left = json.dumps([st["item_id"] for st in stock])
    _left = " AND m.item_id IN (SELECT value FROM json_each(?)))"
    last_sale = {r["item_id"]: r["at"] for r in db.all(
        "WITH w AS MATERIALIZED (SELECT m.item_id, m.ref_id, m.qty_delta, m.movement_type, m.created_at" + _own + _sales + _left +
        " SELECT item_id, max(at) at FROM (SELECT item_id, max(CASE WHEN movement_type='sale' THEN created_at END) at"
        " FROM w GROUP BY item_id, coalesce(ref_id,'') HAVING sum(qty_delta) < 0) GROUP BY item_id",
        (ctx.org_id, ctx.branch_id, left))}
    last_purchase = {r["item_id"]: r["at"] for r in db.all(
        "WITH w AS MATERIALIZED (SELECT m.item_id, m.ref_id, m.qty_delta, m.movement_type, m.created_at" + _own +
        " AND m.movement_type IN ('purchase','purchase_reversal')" + _left +
        " SELECT item_id, max(at) at FROM (SELECT item_id, max(CASE WHEN movement_type='purchase' THEN created_at END) at"
        " FROM w GROUP BY item_id, coalesce(ref_id,'') HAVING sum(qty_delta) > 0) GROUP BY item_id",
        (ctx.org_id, ctx.branch_id, left))}
    # before the program's first sale the old program (E-Stock) was the cashier: its archive, already inside the
    # program, says when each item last sold there (by month), so an item that sold every week in October is not
    # called dead (review P1)
    archived, archive_broken = _archive_last_month(db, ctx)
    since_day = (today - timedelta(days=days)).isoformat()
    items = {r["id"]: r for r in db.all(
        "SELECT id, name_en, name_ar, code, pack_size, public_price, base_unit_name, pack_unit_name FROM items WHERE org_id=?", (ctx.org_id,))}
    costs = {}
    show_cost = ctx.can("costs.read")
    if show_cost:
        costs = {r["item_id"]: r["avg_cost"] for r in db.all(
            "SELECT item_id, avg_cost FROM item_costs WHERE org_id=? AND branch_id=?", (ctx.org_id, ctx.branch_id))}
    rows = []
    for st in stock:
        iid = st["item_id"]
        sold_at = last_sale.get(iid)
        if sold_at and sold_at >= since:
            continue                                   # sold inside the period: not dead
        old_month = archived.get(iid)
        if not sold_at and old_month and _month_end(old_month) >= since_day:
            continue                                   # sold on the old program inside the period
        it = items.get(iid)
        if not it:
            continue
        qty = int(st["qty"])
        row = {"item_id": it["id"], "name": it["name_en"] or it["name_ar"], "name_en": it["name_en"],
               "name_ar": it["name_ar"], "code": it["code"], "qty": qty, "pack_size": it["pack_size"] or 1,
               "base_unit_name": it["base_unit_name"], "pack_unit_name": it["pack_unit_name"],
               "last_sale": sold_at, "last_sale_old_month": None if sold_at else old_month,
               "last_purchase": last_purchase.get(iid),
               "value_price": retail_value(qty, it["public_price"] or 0, it["pack_size"] or 1)}
        if show_cost:
            c = costs.get(it["id"])
            row["value_cost"] = None if no_cost(c) else cost_piasters(Decimal(c) * qty * 100)
        rows.append(row)
    # an item with no recorded cost sorts by its shelf value, never as worth nothing (review P2)
    key = ((lambda r: (r["value_cost"] if r.get("value_cost") is not None else r["value_price"], r["value_price"]))
           if show_cost else (lambda r: r["value_price"]))
    rows.sort(key=key, reverse=True)
    out = {"days": days, "today": today.isoformat(), "show_cost": show_cost, "items": len(rows),
           "value_price": sum(r["value_price"] for r in rows), "truncated": len(rows) > ROWS_MAX,
           "rows": rows[:ROWS_MAX], "history_since": _history_since(db, ctx), "archive_unreadable": archive_broken}
    if show_cost:
        out["value_cost"] = sum(r.get("value_cost") or 0 for r in rows)
        out["unknown_cost"] = sum(1 for r in rows if r.get("value_cost") is None)
    return out


def _archive_last_month(db: Database, ctx: Context) -> tuple[dict[str, str], bool]:
    """{item_id: "YYYY-MM"} — the last month the item sold on the old program, from the E-Stock archive inside the
    program (the same read and the same org/branch guards as the order's demand). {} without an archive."""
    from ..procurement import demand
    try:
        arch = demand._archive_months(db, ctx, demand.cutoff(db, ctx))
    except Exception:                          # an unreadable archive never breaks the list: the screen says so
        return {}, True
    out = {}
    for iid, months in (arch.get("items") or {}).items():
        sold = [m for m, cell in months.items() if cell[0] > 0]
        if sold:
            out[iid] = max(sold)
    return out, False


def _month_end(month: str) -> str:
    from calendar import monthrange
    y, m = int(month[:4]), int(month[5:7])
    return f"{month}-{monthrange(y, m)[1]:02d}"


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
