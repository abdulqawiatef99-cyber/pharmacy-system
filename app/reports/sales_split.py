"""Delivery and in-pharmacy sales for the current branch, in integer piastres."""
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from itertools import groupby

from ..core.errors import ValidationFailed
from ..core.messages import msg
from ..core.permissions import Context
from ..db import Database
from ..inventory.service import no_cost
from ..sales.service import cost_piasters, line_fixed, local_day_bounds, local_today, outstanding_value, returns_history

_PERIOD = """
WITH period_sales AS (
    SELECT s.*, CASE WHEN d.sale_id IS NULL THEN 'in_pharmacy' ELSE 'delivery' END AS group_key
    FROM sales s
    LEFT JOIN sale_deliveries d ON d.sale_id=s.id AND d.org_id=s.org_id
    WHERE s.org_id=? AND s.branch_id=? AND s.status='completed'
      AND s.completed_at>=? AND s.completed_at<?
)
"""
_METHODS = ("cash", "card", "transfer", "credit")


def _period(date_from: str, date_to: str) -> tuple[date, date, str, str]:
    today = local_today()
    date_from = date_from or today.replace(day=1).isoformat()
    date_to = date_to or today.isoformat()
    try:
        start, end = date.fromisoformat(date_from), date.fromisoformat(date_to)
        if start.isoformat() != date_from or end.isoformat() != date_to or start > end:
            raise ValueError
        if (end - start).days >= 92:
            raise ValidationFailed(msg("sales_split.period_limit"))
        return start, end, local_day_bounds(start)[0], local_day_bounds(end)[1]
    except (ValueError, OverflowError, OSError):
        raise ValidationFailed(msg("sales_split.period_invalid")) from None


def _profit(db: Database, org_id: str, params: tuple, groups: dict) -> None:
    rows = db.all(_PERIOD + """
        SELECT s.group_key, s.id sale_id, l.id line_id, l.line_total, l.discount_bp,
               l.discount_amount, l.invoice_share, a.id, a.rowid rid, a.qty_base,
               a.returned_qty, a.unit_cost, a.unit_price, a.pack_price, a.pack_size
        FROM period_sales s
        JOIN sale_lines l ON l.sale_id=s.id AND l.org_id=s.org_id
        JOIN sale_allocations a ON a.sale_line_id=l.id
        ORDER BY l.id, a.rowid
    """, params)
    history = returns_history(db, org_id, {a["sale_id"] for a in rows if a["returned_qty"]})
    revenue = dict.fromkeys(groups, 0)
    costs = dict.fromkeys(groups, Decimal(0))
    for line_id, allocations in groupby(rows, key=lambda a: a["line_id"]):
        allocs = [dict(a) for a in allocations]      # the sales helpers read rows as dicts (Codex P2 on #763)
        line = allocs[0]
        key = line["group_key"]
        kept = {a["id"]: a["qty_base"] - a["returned_qty"] for a in allocs}
        if not any(kept.values()):
            continue
        if any(no_cost(a["unit_cost"]) and kept[a["id"]] for a in allocs):
            groups[key]["unknown_cost_lines"] += 1
        if any(a["unit_cost"] is None and kept[a["id"]] for a in allocs):
            continue                         # out of this profit; a line at 0.00 is counted above and stays in it, as it was
        revenue[key] += outstanding_value(
            allocs, kept, line["discount_bp"], line["line_total"], line_id,
            history.get(line["sale_id"], []), fixed=line_fixed(line),
        )
        costs[key] += sum(Decimal(a["unit_cost"]) * kept[a["id"]] * 100 for a in allocs if kept[a["id"]])
    for key, group in groups.items():
        group["gross_profit"] = revenue[key] - cost_piasters(costs[key])


def report(db: Database, ctx: Context, date_from: str = "", date_to: str = "") -> dict:
    """Group invoices by completion day, with their recorded returns and current void status."""
    ctx.require("sales.totals")
    start, end, lo, hi = _period(date_from, date_to)
    params = (ctx.org_id, ctx.branch_id, lo, hi)
    fields = ("invoices", "net_sales", *_METHODS)
    if ctx.can("costs.read"):
        fields += ("gross_profit", "unknown_cost_lines")
    groups = {key: dict.fromkeys(fields, 0) for key in ("delivery", "in_pharmacy")}
    with db.read_snapshot():
        for row in db.all(_PERIOD + """
            SELECT group_key, count(*) invoices, sum(total-returned_total) net_sales,
                   sum(paid_cash) cash, sum(paid_card) card, sum(paid_transfer) transfer, sum(on_credit) credit
            FROM period_sales GROUP BY group_key
        """, params):
            group = groups[row["group_key"]]
            group.update({field: row[field] for field in ("invoices", "net_sales", *_METHODS)})
        for row in db.all(_PERIOD + """
            SELECT s.group_key, r.refund_method, sum(r.total) amount
            FROM period_sales s
            JOIN sale_returns r ON r.sale_id=s.id AND r.org_id=s.org_id
            GROUP BY s.group_key, r.refund_method
        """, params):
            groups[row["group_key"]][row["refund_method"]] -= row["amount"]
        if ctx.can("costs.read"):
            _profit(db, ctx.org_id, params, groups)

    total = {field: sum(group[field] for group in groups.values()) for field in fields}
    for group in (*groups.values(), total):
        # half up to the piastre, like every other money figure (Codex P1 on #763: // truncated)
        group["average_invoice"] = (int((Decimal(group["net_sales"]) / group["invoices"]).quantize(Decimal(1), ROUND_HALF_UP))
                                    if group["invoices"] else 0)
    return {"from": start.isoformat(), "to": end.isoformat(), **groups, "total": total}
