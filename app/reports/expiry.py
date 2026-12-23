"""The complete expiry picture (review 14/12/2026, F2 and F3; owner 14/12: «حل للنير اكسباير»).

`reports.service.stock_report` keeps its two short lists (the first 500 expired, the first 500 near expiry) for the
panel the bottom strip opens. This module is the whole shelf, with no row limit on any total:
- expired stock, as its own list;
- stock that ends in the coming months, one block per calendar month;
- stock that has NO expiry date at all (no lot, or a lot with an empty date), under its own name instead of
  being outside every list.
The totals are computed over every row. The row lists are read a page at a time and always say how many rows
exist, so a screen or a file can read all of them and can never be cut without saying so.
Read only. The same filters as the strip and the short lists: this branch, the pharmacy's own stock (never a
hospital-owned lot), hidden items only for a person who may see them.
"""
from __future__ import annotations

from calendar import monthrange
from datetime import date
from decimal import Decimal

from ..core.errors import ValidationFailed
from ..core.expiry_rules import LAST_DAY
from ..core.permissions import Context
from ..db import Database
from ..sales.service import cost_piasters, local_today, retail_value

GROUPS = ("expired", "near", "no_expiry")
PAGE_DEFAULT = 200
PAGE_MAX = 1000
MONTHS_MAX = 36

_FROM = (" FROM stock_balances sb"
         " LEFT JOIN batches b ON b.id=nullif(sb.batch_key,'') AND b.org_id=sb.org_id"
         " JOIN items i ON i.id=sb.item_id AND i.org_id=sb.org_id"
         " WHERE sb.org_id=? AND sb.branch_id=? AND sb.qty>0"
         " AND coalesce(b.owner,'pharmacy')='pharmacy' AND (i.hidden=0 OR ?)")
_COLS = ("SELECT i.id item_id, i.name_en, i.name_ar, i.pack_size, i.base_unit_name, i.is_drug,"
         " sb.batch_key batch_id, b.batch_no, b.expiry_date, sb.qty,"
         " coalesce(b.public_price, CASE WHEN sb.batch_key='' THEN i.untracked_public_price END, i.public_price) price")
_ORDER = {
    "expired": " ORDER BY b.expiry_date, coalesce(i.name_en, i.name_ar), sb.batch_key",
    "near": " ORDER BY b.expiry_date, coalesce(i.name_en, i.name_ar), sb.batch_key",
    # a drug with no date is the one that matters: drugs (and items not yet marked either way) come first
    "no_expiry": " ORDER BY (coalesce(i.is_drug,1)=0), coalesce(i.name_en, i.name_ar), sb.batch_key",
}


def horizon_end(today: date, months: int) -> date:
    """The last day of the monthly view: the END of the month that is `months` months after this one. A lot
    printed 06/2027 ends on 30/06, so a view that stopped on today's day number would show June nearly empty."""
    y, m = divmod(today.month - 1 + months, 12)
    y, m = today.year + y, m + 1
    return date(y, m, monthrange(y, m)[1])


def _months(db: Database, ctx: Context, months: int | None) -> int:
    if months is None:                      # the owner's own number, the one the strip warns with
        from ..core import staff_ui
        months = staff_ui.get(db, ctx.org_id)["expiry_months"]
    if isinstance(months, bool) or not isinstance(months, int) or not 1 <= months <= MONTHS_MAX:
        raise ValidationFailed(f"عدد الشهور لازم يكون رقم صحيح من 1 إلى {MONTHS_MAX}", code="expiry_months_invalid")
    return months


def _where(group: str, today: date, end: date, month: str | None) -> tuple[str, tuple]:
    if group == "expired":
        return f" AND b.expiry_date IS NOT NULL AND {LAST_DAY} < ?", (today.isoformat(),)
    if group == "near":
        if month:
            return (f" AND b.expiry_date IS NOT NULL AND {LAST_DAY} >= ? AND b.expiry_date <= ?"
                    " AND substr(b.expiry_date,1,7)=?", (today.isoformat(), end.isoformat(), month))
        return (f" AND b.expiry_date IS NOT NULL AND {LAST_DAY} >= ? AND b.expiry_date <= ?",
                (today.isoformat(), end.isoformat()))
    return " AND (sb.batch_key='' OR b.expiry_date IS NULL)", ()


def _base(ctx: Context) -> tuple:
    return (ctx.org_id, ctx.branch_id, int(ctx.can("items.hidden")))


def _row(r, today: date) -> dict:
    d = dict(r)
    d["batch_id"] = d["batch_id"] or None
    d["is_drug"] = d["is_drug"] != 0            # NULL = not marked either way: treated as a drug, as at purchase
    d["days_left"] = (date.fromisoformat(d["expiry_date"]) - today).days if d["expiry_date"] else None
    d["value"] = retail_value(d["qty"], d["price"] or 0, d["pack_size"])
    return d


class _Sum:
    def __init__(self):
        self.lots = self.qty = self.value = 0
        self.items: set[str] = set()
        self.cost = Decimal(0)
        self.no_cost_lots = 0

    def add(self, r: dict, cost: Decimal | None, with_cost: bool) -> None:
        self.lots += 1
        self.qty += r["qty"]
        self.value += r["value"]
        self.items.add(r["item_id"])
        if with_cost:
            if cost is None or cost == 0:         # no recorded cost (or a stored 0.00): said apart, never added as 0
                self.no_cost_lots += 1
            else:
                self.cost += cost * r["qty"] * 100

    def out(self, with_cost: bool) -> dict:
        d = {"lots": self.lots, "items": len(self.items), "qty": self.qty}
        if with_cost:
            # a group's money total is held back with the costs, as the stock-value panel is: the undated group
            # alone can be most of the shelf. A lot's own value at the public price stays on its row, as in the
            # short list (tests/test_stock_value_panel_browser.py)
            d["value"] = self.value
            d["value_cost"] = cost_piasters(self.cost)
            d["no_cost_lots"] = self.no_cost_lots
        return d


def expiry_overview(db: Database, ctx: Context, today: date | None = None, months: int | None = None) -> dict:
    """Totals for the whole shelf, no row limit: expired, each coming month, and stock with no expiry date."""
    ctx.require("inventory.read")
    today = today or local_today()
    months = _months(db, ctx, months)
    end = horizon_end(today, months)
    with_cost = ctx.can("costs.read")
    costs = {}
    if with_cost:
        costs = {r["item_id"]: (Decimal(r["avg_cost"]) if r["avg_cost"] is not None else None) for r in db.all(
            "SELECT item_id, avg_cost FROM item_costs WHERE org_id=? AND branch_id=?", (ctx.org_id, ctx.branch_id))}
    # every month of the view is listed, the empty ones too: «0» is an answer, a missing month is a question
    keys, y, m = [], today.year, today.month
    for _ in range(months + 1):
        keys.append(f"{y:04d}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    by_month = {k: _Sum() for k in keys}
    expired, no_expiry, no_expiry_drugs = _Sum(), _Sum(), _Sum()
    for group in GROUPS:
        cond, args = _where(group, today, end, None)
        for raw in db.all(_COLS + _FROM + cond, (*_base(ctx), *args)):
            r = _row(raw, today)
            cost = costs.get(r["item_id"])
            if group == "expired":
                expired.add(r, cost, with_cost)
            elif group == "near":
                by_month[r["expiry_date"][:7]].add(r, cost, with_cost)
            else:
                no_expiry.add(r, cost, with_cost)
                if r["is_drug"]:
                    no_expiry_drugs.add(r, cost, with_cost)
    near = _Sum()
    for s in by_month.values():
        near.lots += s.lots
        near.qty += s.qty
        near.value += s.value
        near.items |= s.items
        near.cost += s.cost
        near.no_cost_lots += s.no_cost_lots
    return {
        "today": today.isoformat(), "months": months, "until": end.isoformat(), "with_cost": with_cost,
        "expired": expired.out(with_cost),
        "near": near.out(with_cost),
        "by_month": [{"month": k, **by_month[k].out(with_cost)} for k in keys],
        "no_expiry": {**no_expiry.out(with_cost), "drug_lots": no_expiry_drugs.lots,
                      "drug_items": len(no_expiry_drugs.items)},
    }


def expiry_list(db: Database, ctx: Context, group: str, *, month: str | None = None, offset: int = 0,
                limit: int = PAGE_DEFAULT, today: date | None = None, months: int | None = None) -> dict:
    """One page of one list. `total` is the number of rows in the whole list and `has_more` says whether rows
    remain after this page: the caller pages until it is false, so nothing is ever dropped in silence."""
    ctx.require("inventory.read")
    if group not in GROUPS:
        raise ValidationFailed("القايمة المطلوبة غير معروفة", code="expiry_group_invalid")
    for name, v, top in (("offset", offset, None), ("limit", limit, PAGE_MAX)):
        if isinstance(v, bool) or not isinstance(v, int) or v < (0 if name == "offset" else 1) \
                or (top is not None and v > top):
            raise ValidationFailed("رقم الصفحة غير صحيح", code="expiry_page_invalid")
    if month is not None:
        try:
            if group != "near" or len(month) != 7:
                raise ValueError
            date.fromisoformat(month + "-01")
        except ValueError as e:
            raise ValidationFailed("الشهر غير صحيح", code="expiry_month_invalid") from e
    today = today or local_today()
    months = _months(db, ctx, months)
    end = horizon_end(today, months)
    cond, args = _where(group, today, end, month)
    params = (*_base(ctx), *args)
    total = db.one("SELECT count(*) n" + _FROM + cond, params)["n"]
    rows = [_row(r, today) for r in db.all(_COLS + _FROM + cond + _ORDER[group] + " LIMIT ? OFFSET ?",
                                            (*params, limit, offset))]
    if ctx.can("costs.read"):
        costs = {r["item_id"]: r["avg_cost"] for r in db.all(
            "SELECT item_id, avg_cost FROM item_costs WHERE org_id=? AND branch_id=?", (ctx.org_id, ctx.branch_id))}
        for r in rows:
            c = costs.get(r["item_id"])
            c = Decimal(c) if c is not None else None
            r["value_cost"] = cost_piasters(c * r["qty"] * 100) if c else None
    return {"group": group, "month": month, "today": today.isoformat(), "until": end.isoformat(),
            "total": total, "offset": offset, "limit": limit, "rows": rows,
            "has_more": offset + len(rows) < total}
