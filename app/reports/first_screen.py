"""What the first screen adds for whoever sees the whole day and the drawer (the owner, a manager): today until now, yesterday, each open
drawer and with whom it is, and what the bell holds about money, one line for each kind.

The owner's tester, 23/12/2026: the first screen said neither what the day earned nor what happened yesterday, nor what the drawer holds;
three screens and more than a minute a day, and on the phone no figure without going down. Read only. Every figure is the one its own
page shows: the net and the closings of «مراجعة اليوم», the profit of «الربح», the drawer of «الشيفت»."""
from __future__ import annotations

import json
from datetime import date, timedelta

from ..core.clock import local_day_bounds, same_time_on
from ..core.permissions import Context
from ..db import Database

NOTICE_DAYS = 3
# the notices about money, the gravest first; one line for each kind here, and every one of them in the bell
MONEY = ("cash_difference", "money_count_difference", "transfer_problem", "transfer_duplicate", "supplier_payment_twice", "void", "discount", "below_cost", "return",
         "delivery_to_credit", "credit_only_override", "cash_delivery_override", "expense_rejected", "cash.opening_difference",
         "money.owner_movement_by_other", "stock_loss")


def board(db: Database, ctx: Context, today: date) -> dict | None:
    """None for whoever may not see the whole day and what the drawer should hold: his first screen stays as it is."""
    if not (ctx.can("sales.totals") and ctx.can("cash.see_expected")):
        return None
    from ..sales.cash import courier_cash
    n, held = courier_cash(db, ctx.org_id, ctx.branch_id)
    return {"today": _day(db, ctx, today), "yesterday": _day(db, ctx, today - timedelta(days=1)), "week_ago": _week_ago(db, ctx, today), "drawers": _drawers(db, ctx),
            "courier": {"n": n, "amount": held}, "money": _notices(db, ctx, today), "prices": _prices(db, ctx, today)}


def _day(db: Database, ctx: Context, day: date) -> dict:
    from ..finance.expenses import profit
    from .day_review import day_review
    iso = day.isoformat()
    r = day_review(db, ctx, iso)
    out = {"day": iso, "net": r["net_sales"], "n": r["sales"]["n"] - r["sales"]["voided_count"],           # as the net beside it: less what was cancelled that day
           "closings": [{"difference": s["difference"] or 0, "by": s["closed_by"], "register": s["register_name"]} for s in r["drawer"]["shifts"]]}
    if ctx.can("costs.read"):
        p = profit(db, ctx, iso, iso)
        out.update(profit=p["gross_profit"], no_cost=p["unknown_cost_lines"])
    return out


def _week_ago(db: Database, ctx: Context, today: date) -> int:
    """The same day of last week until this hour, counted as the figure that stands beside it: the net."""
    from .day_review import net_between
    day = today - timedelta(days=7)
    lo, hi = local_day_bounds(day)
    return net_between(db, ctx.org_id, ctx.branch_id, lo, min(hi, same_time_on(day)))


def _drawers(db: Database, ctx: Context) -> list[dict]:
    """Each open drawer: what it should hold now (its opening and every movement since, as the shift's own page counts it)."""
    return [dict(r) for r in db.all(
        "SELECT s.id, s.opened_at, u.full_name who, r.name register,"
        " s.opening_cash + coalesce((SELECT sum(m.amount) FROM cash_movements m WHERE m.shift_id=s.id AND m.org_id=s.org_id),0) cash"
        " FROM cash_shifts s JOIN registers r ON r.org_id=s.org_id AND r.branch_id=s.branch_id AND r.id=s.register_id"
        " LEFT JOIN users u ON u.id=s.opened_by WHERE s.org_id=? AND s.branch_id=? AND s.status='open' ORDER BY s.opened_at", (ctx.org_id, ctx.branch_id))]


def _unread(db: Database, ctx: Context, today: date) -> list[dict]:
    """What he has not read of the last days about money and somebody else did, the newest first."""
    if not ctx.can("notifications.read"):
        return []
    return [dict(r) for r in db.all(
        "SELECT n.id, n.kind, n.severity level, n.title text, n.entity_type, n.entity_id, n.created_at at, u.full_name who, x.discount_total"
        " FROM notifications n LEFT JOIN users u ON u.id=n.actor_id"
        " LEFT JOIN sales x ON n.kind='discount' AND x.id=n.entity_id AND x.org_id=n.org_id"
        " WHERE n.org_id=? AND (n.branch_id IS NULL OR n.branch_id=?) AND n.created_at>=? AND coalesce(n.actor_id,'')<>?"
        " AND n.kind IN (SELECT value FROM json_each(?))"
        " AND NOT EXISTS (SELECT 1 FROM notification_reads d WHERE d.notification_id=n.id AND d.user_id=?)"
        " ORDER BY n.created_at DESC, n.rowid DESC",
        (ctx.org_id, ctx.branch_id, local_day_bounds(today - timedelta(days=NOTICE_DAYS - 1))[0], ctx.user_id, json.dumps(MONEY), ctx.user_id))]


def red_unread(db: Database, ctx: Context, today: date) -> list[str]:
    """The red ones of them (a shortage, a cancelled invoice, a transfer that did not come), by their titles: what «تعليم الكل كمقروء» would
    take off his first screen unopened. Nothing for whoever has no such screen."""
    if not (ctx.can("sales.totals") and ctx.can("cash.see_expected")):
        return []
    return [r["text"] for r in _unread(db, ctx, today) if r["level"] == "error"]


def _notices(db: Database, ctx: Context, today: date) -> list[dict]:
    """Of each kind the newest (of the discounts the largest), and how many more there are."""
    kinds: dict[str, list[dict]] = {}
    for r in _unread(db, ctx, today):
        kinds.setdefault(r["kind"], []).append(r)
    out = []
    for kind in MONEY:
        rows = kinds.get(kind)
        if rows:
            shown = max(rows, key=lambda r: r.pop("discount_total") or 0)          # the first of equals: the newest
            out.append({**shown, "more": len(rows) - 1})
    return out


def _prices(db: Database, ctx: Context, today: date) -> int:
    """How many items have another public price since this morning, as «تغيير الأسعار» counts them."""
    lo, hi = local_day_bounds(today)
    return db.one("SELECT count(DISTINCT h.item_id) n FROM item_price_history h JOIN items i ON i.id=h.item_id WHERE h.org_id=? AND h.observed_at>=?"
                  " AND h.observed_at<? AND h.previous_price IS NOT NULL AND h.previous_price<>h.public_price AND (coalesce(i.hidden,0)=0 OR ?)",
                  (ctx.org_id, lo, hi, ctx.can("items.hidden")))["n"]
