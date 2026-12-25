"""Reports and the home screen. Everything is filtered by what the person may see."""
from __future__ import annotations

from calendar import monthrange
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from fractions import Fraction
from math import lcm

from ..core import accounts, notify
from ..core.errors import ValidationFailed
from ..core.expiry_rules import LAST_DAY
from ..core.messages import day_read
from ..core.permissions import Context
from ..db import Database
from ..sales.estock_returns import day_returns
from ..sales.service import (RETURN_ACTIVITY, cancelled_later, cost_piasters, kept_at, line_fixed, local_day_bounds, local_today,
                             of_an_earlier_day, outstanding_value, retail_value, returns_history)
from ..core.clock import pharmacy_tz, same_time_on


def _period(date_from: str, date_to: str) -> tuple[date, date, str, str]:
    try:
        d1, d2 = date.fromisoformat(date_from), date.fromisoformat(date_to)
    except ValueError:
        raise ValidationFailed("الفترة غير صحيحة")
    if d2 < d1 or (d2 - d1).days > 400:
        raise ValidationFailed("الفترة غير صحيحة (سنة على الأكثر)")
    return d1, d2, local_day_bounds(d1)[0], local_day_bounds(d2)[1]


def local_buckets(db: Database, column: str, cols: str, from_where: str, params: tuple):
    """Sums per UTC quarter-hour of `column`, each with the local time of that quarter-hour: the caller groups them
    by local day or hour. One fixed offset for the whole report is wrong across a daylight-saving change (Egypt
    has one again since 2023), and quarter-hours also fit the time zones that are 30 or 45 minutes off."""
    from datetime import datetime, timedelta, timezone
    out = []
    for r in db.all(f"SELECT substr({column}, 1, 13) h, CAST(substr({column}, 15, 2) AS INTEGER) / 15 q, {cols}"
                    f"{from_where} GROUP BY 1, 2 ORDER BY 1, 2", params):
        d = dict(r)
        utc = datetime.strptime(d.pop("h"), "%Y-%m-%dT%H").replace(tzinfo=timezone.utc) + timedelta(minutes=15 * d.pop("q"))
        out.append((utc.astimezone(pharmacy_tz()), d))
    return out


def sales_report(db: Database, ctx: Context, date_from: str, date_to: str) -> dict:
    ctx.require("sales.totals")
    d1, d2, lo, hi = _period(date_from, date_to)
    base = " FROM sales s WHERE s.org_id=? AND s.branch_id=? AND s.status='completed' AND s.completed_at>=? AND s.completed_at<?"
    p = (ctx.org_id, ctx.branch_id, lo, hi)
    # local day/hour: completed_at is UTC and the offset of each moment is its own (daylight saving time), so the
    # sums come per UTC quarter-hour and are put on their local day and hour here (R7, 16/11)
    cols = ("count(*) n, sum(s.total) total, sum(s.paid_cash) cash, sum(s.paid_card) card, sum(s.paid_transfer) transfer,"
            " sum(s.on_credit) credit, sum(s.discount_total) discount, sum(s.rounding) rounding")
    refund_cols = "sum(r.total) refund_total, sum(r.total-r.rounding) returns, -sum(r.rounding) rounding"
    day_columns = ("n", "total", "cash", "card", "transfer", "credit", "discount", "returns", "refund_total", "rounding")
    days: dict = {}
    hours: dict = {}

    def add_day(when, amounts):
        day = when.date().isoformat()
        d = days.setdefault(day, {"day": day, **dict.fromkeys(day_columns, 0)})
        for k, v in amounts.items():
            d[k] += v or 0

    for when, r in local_buckets(db, "s.completed_at", cols, base, p):
        add_day(when, r)
        h = hours.setdefault(when.hour, {"hour": when.hour, "n": 0, "total": 0})
        h["n"] += r["n"]
        h["total"] += r["total"] or 0
    for when, r in local_buckets(db, "r.created_at", refund_cols, RETURN_ACTIVITY, p):
        add_day(when, r)
    for x in day_returns(db, *p):                          # of the old program's invoices
        add_day(accounts.parse_iso(x["at"]).astimezone(pharmacy_tz()), {"returns": x["refund"], "refund_total": x["refund"]})
    people = {r["id"]: dict(r) for r in db.all(
        f"SELECT u.id, u.full_name name, count(*) n, sum(s.total) total, sum(s.discount_total) discount{base.replace('FROM sales s', 'FROM sales s JOIN users u ON u.id=s.created_by')}"
        " GROUP BY s.created_by", p)}
    late = cancelled_later(db, *p)                         # an order that came back on a later day: on its day, and off the day it was cancelled
    for x in late:
        add_day(accounts.parse_iso(x["at"]).astimezone(pharmacy_tz()), {k: x["sign"] * x[of] for k, of in (
            ("total", "total"), ("cash", "paid_cash"), ("card", "paid_card"), ("transfer", "paid_transfer"), ("credit", "on_credit"),
            ("discount", "discount_total"), ("rounding", "rounding"))})
        made = accounts.parse_iso(x["completed_at"]).astimezone(pharmacy_tz())
        if x["one"]:                                       # its money leaves the day it was cancelled; its number the day it was made, as its hour and its seller below: a row never counts below none
            add_day(made, {"n": x["sign"]})
        hour = made.hour
        who = people.setdefault(x["created_by"], {"id": x["created_by"], "name": x["by_name"], "n": 0, "total": 0, "discount": 0})
        for of in (hours.setdefault(hour, {"hour": hour, "n": 0, "total": 0}), who):
            of["n"] += x["sign"] * x["one"]
            of["total"] += x["sign"] * x["total"]
        who["discount"] += x["sign"] * x["discount_total"]
    daily = [days[k] for k in sorted(days)]
    by_hour = [hours[k] for k in sorted(hours)]
    by_user = [{k: v for k, v in r.items() if k != "id"} for r in sorted(people.values(), key=lambda r: -r["total"])]
    top = _top_items(db, ctx, p, late)
    totals = {k: sum(d[k] for d in daily) for k in ("n", "total", "returns", "refund_total", "discount", "rounding")}
    return {"from": d1.isoformat(), "to": d2.isoformat(), "totals": totals, "daily": daily, "by_user": by_user, "cancelled_later": of_an_earlier_day(late, lo),
            "by_hour": by_hour, "top_items": top}


# a completed sale of the period, through ix_sales_completed. CROSS JOIN keeps the invoices of the period as the
# outer loop: left to itself the planner may start from every line an item ever had (ix_sale_lines_item)
_SOLD = (" FROM sales s CROSS JOIN sale_lines l ON l.sale_id=s.id{allocations}"
         " WHERE s.org_id=? AND l.org_id=s.org_id AND s.branch_id=? AND s.status='completed'"
         " AND s.completed_at>=? AND s.completed_at<?")
_ALLOCATIONS = " CROSS JOIN sale_allocations a ON a.sale_line_id=l.id"
# an invoice something was returned from. A return always writes its `sale_returns` row with the returned
# quantities, in one transaction, also when it refunds 0.00 (a 0.01 strip), so `returned_total` alone is not enough
_RETURNED = ("(s.returned_total > 0 OR EXISTS (SELECT 1 FROM sale_returns r WHERE r.sale_id=s.id"
             " AND r.org_id=s.org_id))")


def units_sold(sold: dict, pack: int | None) -> tuple[int, int]:
    """`sold`: units by the pack the item had when they were sold. Their sum, never rounded, and the pack whose units it counts:
    today's (ten boxes sold while the card said «box of 1» are 240 sachets once it says 24), or, when that would leave a part
    of a unit (a sachet of a box of 24, and the card says «box of 1» now), the smaller unit they were sold in."""
    pack = pack or 1
    boxes = sum((Fraction(q, then or pack) for then, q in sold.items()), Fraction(0))
    if (boxes * pack).denominator != 1:
        pack = lcm(pack, *(then for then, q in sold.items() if then and q))
    return int(boxes * pack), pack


def _top_items(db: Database, ctx: Context, p: tuple, late: list[dict] = (), limit: int = 50) -> list[dict]:
    """Items sold in the period, net of their returns through the period end.

    A line with returns uses `outstanding_value`; refunds of earlier sales appear in the financial
    totals for the refund day and are outside this ranking of the period's own invoices.

    The database adds up per item (#304 B11: one row per sale line was a million rows for a year of a large
    pharmacy). Only the lines of invoices with a return, and lines from before `line_total` was recorded, are
    read one by one: only they need the return rule."""
    show_cost = ctx.can("costs.read")
    by_item: dict[str, dict] = {}

    def of(item_id: str) -> dict:
        return by_item.setdefault(item_id, {"item_id": item_id, "sold": {}, "revenue": 0, "unknown": 0, "costs": []})

    # 1. what was kept, in which pack and at which recorded cost: one row per item, pack and cost (exact: the stored
    #    decimal unit costs, never SQLite REAL). Every completed line has at least one allocation, so every item sold is here
    for r in db.all("SELECT l.item_id, a.unit_cost, a.pack_size, sum(a.qty_base - a.returned_qty) q, count(*) n"
                    + _SOLD.format(allocations=_ALLOCATIONS) + " GROUP BY l.item_id, a.unit_cost, a.pack_size", p):
        d = of(r["item_id"])
        d["sold"][r["pack_size"]] = d["sold"].get(r["pack_size"], 0) + r["q"]
        if r["unit_cost"] is None:
            d["unknown"] += r["n"]
        else:
            d["costs"].append((r["unit_cost"], r["q"]))
    # 2. the money of the invoices nothing was returned from: their lines' recorded totals, one row per item
    legacy = False
    for r in db.all("SELECT l.item_id, sum(l.line_total) revenue, sum(l.line_total IS NULL) no_total"
                    + _SOLD.format(allocations="") + f" AND NOT {_RETURNED} GROUP BY l.item_id", p):
        of(r["item_id"])["revenue"] += r["revenue"] or 0
        legacy = legacy or bool(r["no_total"])
    # 3. line by line: the invoices with a return, and (rare, sales from before 0.4) lines without a recorded total
    cols = ("l.id line_id, l.sale_id, l.item_id, l.discount_bp, l.discount_amount, l.invoice_share, l.line_total, a.id, a.rowid rid, a.qty_base,"
            " a.returned_qty, a.unit_price, a.pack_price, a.pack_size, a.unit_cost")
    one_by_one = [f" AND {_RETURNED}"] + ([f" AND NOT {_RETURNED} AND l.line_total IS NULL"] if legacy else [])
    lines: dict[str, list[dict]] = {}
    for where in one_by_one:
        for a in db.all(f"SELECT {cols}" + _SOLD.format(allocations=_ALLOCATIONS) + where, p):
            lines.setdefault(a["line_id"], []).append(dict(a))
    partial = [allocs for allocs in lines.values()
               if allocs[0]["line_total"] is None or any(a["returned_qty"] for a in allocs)]
    history = returns_history(db, ctx.org_id, {allocs[0]["sale_id"] for allocs in partial}, dated=True)
    end = p[-1]
    for allocs in lines.values():
        l = allocs[0]
        item = of(l["item_id"])
        if l["line_total"] is not None and not any(a["returned_qty"] for a in allocs):
            item["revenue"] += l["line_total"]     # an untouched line of an invoice with a return
            continue
        events = history.get(l["sale_id"], [])
        kept = kept_at(allocs, l["line_id"], events, end)
        for a in allocs:
            restored = kept[a["id"]] - (a["qty_base"] - a["returned_qty"])
            if restored:
                item["sold"][a["pack_size"]] = item["sold"].get(a["pack_size"], 0) + restored
                if a["unit_cost"] is not None:
                    item["costs"].append((a["unit_cost"], restored))
        item["revenue"] += outstanding_value(allocs, kept, l["discount_bp"], l["line_total"], l["line_id"],
                                             [r for r in events if r["returned_at"] < end], fixed=line_fixed(l))
    # 4. an order that still stood when the period ended and was cancelled after it (`cancelled_later`): nothing of it came back before that
    for x in late:
        if x["sign"] < 0 or x["voided_at"] < end:
            continue
        took: dict[str, list[dict]] = {}
        for a in db.all(f"SELECT {cols} FROM sale_lines l LEFT JOIN sale_allocations a ON a.sale_line_id=l.id WHERE l.org_id=? AND l.sale_id=?", (ctx.org_id, x["id"])):
            took.setdefault(a["line_id"], []).append(dict(a))
        for rows in took.values():
            l, item, allocs = rows[0], of(rows[0]["item_id"]), [a for a in rows if a["id"]]
            # its recorded total, or for a line of before it was recorded what its boxes were sold for, as in 3
            item["revenue"] += outstanding_value(allocs, {a["id"]: a["qty_base"] for a in allocs}, l["discount_bp"], l["line_total"], l["line_id"], [], fixed=line_fixed(l))
            for a in allocs:
                item["sold"][a["pack_size"]] = item["sold"].get(a["pack_size"], 0) + a["qty_base"]
                if a["unit_cost"] is None:
                    item["unknown"] += 1
                else:
                    item["costs"].append((a["unit_cost"], a["qty_base"]))
    # equal money: by item id, so the fiftieth place does not depend on the order the database answered in
    ranked = sorted(by_item.values(), key=lambda d: (-d["revenue"], d["item_id"]))[:limit]
    names = {r["id"]: dict(r) for r in db.all(
        "SELECT id, name_en, name_ar, pack_size, base_unit_name, hidden FROM items WHERE org_id=? AND id IN (%s)"
        % ",".join("?" * len(ranked)), (ctx.org_id, *[d["item_id"] for d in ranked]))} if ranked else {}
    top = []
    for d in ranked:
        i = names.get(d["item_id"], {})
        if i.get("hidden") and not ctx.can("items.hidden"):
            i = {**i, "name_en": "—", "name_ar": None}       # masked as in Invoices (#324 R7)
        qty, counted_in = units_sold(d["sold"], i.get("pack_size"))
        out = {"item_id": d["item_id"], "name_en": i.get("name_en"), "name_ar": i.get("name_ar"),
               "pack_size": i.get("pack_size"), "base_unit_name": i.get("base_unit_name"),
               "qty": qty, "revenue": d["revenue"]}
        if counted_in != (i.get("pack_size") or 1):          # a smaller unit than today's: its own pack, and not today's name
            out.update(pack_size=counted_in, base_unit_name=None)
        if show_cost and not d["unknown"]:
            cost = sum((Decimal(c) * q * 100 for c, q in d["costs"]), Decimal(0))
            out["profit"] = d["revenue"] - cost_piasters(cost)
        top.append(out)
    return top


EXPIRY_ROWS = 500


def expiry_cutoff(today: date, months: int) -> date:
    """The last day the near-expiry strip and the expiry list warn about: `months` calendar months from today,
    clamped to the end of that month (31 January + 1 month is 28/29 February, not March)."""
    y, m = divmod(today.month - 1 + months, 12)
    y, m = today.year + y, m + 1
    return date(y, m, min(today.day, monthrange(y, m)[1]))


def expiry_strip(db: Database, ctx: Context, months: int, today: date | None = None) -> dict:
    """The one-line strip at the bottom of every screen: how many lots in stock are already expired and how many
    end before the owner's months, plus the three nearest by expiry. Same filters as the expiry list below, so
    the number on the strip and the list it opens always agree. One person's screen, one branch."""
    today = today or local_today()
    out: dict = {"on": True, "months": months, "expired": 0, "near": 0,
                 "cutoff": expiry_cutoff(today, months).isoformat(), "nearest": []}
    if not ctx.can("inventory.read"):        # no stock, no strip (the list it opens needs the same permission)
        return {**out, "on": False}
    cutoff = out["cutoff"]
    hidden = int(ctx.can("items.hidden"))
    n = db.one(
        f"SELECT count(*) n, coalesce(sum(CASE WHEN {LAST_DAY} < ? THEN 1 ELSE 0 END), 0) expired"
        " FROM stock_balances sb JOIN batches b ON b.id=sb.batch_key JOIN items i ON i.id=sb.item_id"
        " WHERE sb.org_id=? AND sb.branch_id=? AND sb.qty>0 AND b.expiry_date IS NOT NULL"
        " AND b.expiry_date<=? AND coalesce(b.owner,'pharmacy')='pharmacy' AND (i.hidden=0 OR ?)",
        (today.isoformat(), ctx.org_id, ctx.branch_id, cutoff, hidden))
    out["expired"], out["near"] = int(n["expired"]), int(n["n"]) - int(n["expired"])
    # the nearest three by expiry, expired first: the name the person can go and pull off the shelf
    rows = db.all(
        "SELECT i.name_ar, i.name_en, min(b.expiry_date) expiry_date FROM stock_balances sb"
        " JOIN batches b ON b.id=sb.batch_key JOIN items i ON i.id=sb.item_id"
        " WHERE sb.org_id=? AND sb.branch_id=? AND sb.qty>0 AND b.expiry_date IS NOT NULL AND b.expiry_date<=?"
        " AND coalesce(b.owner,'pharmacy')='pharmacy' AND (i.hidden=0 OR ?)"
        " GROUP BY i.id ORDER BY expiry_date LIMIT 3",          # one line per item, at its earliest lot (min())
        (ctx.org_id, ctx.branch_id, cutoff, hidden))
    out["nearest"] = [{"name_ar": r["name_ar"], "name_en": r["name_en"], "expiry_date": r["expiry_date"],
                       "days_left": (date.fromisoformat(r["expiry_date"]) - today).days} for r in rows]
    return out


def stock_report(db: Database, ctx: Context, today: date | None = None, months: int | None = None) -> dict:
    ctx.require("inventory.read")
    today = today or local_today()
    if months is None:                        # the same number the strip warns with, so the two always agree
        from ..core import staff_ui
        months = staff_ui.get(db, ctx.org_id)["expiry_months"]
    cutoff = expiry_cutoff(today, months)
    soon = cutoff.isoformat()
    out: dict = {}
    exp, truncated, cut = [], False, []
    # the expired and the still-sellable are read apart, each with its own limit: 500 expired lots used to fill
    # the list and push every lot that is still sellable out of it, with no sign the list was cut (b-stock 5)
    # one flag per list: with one flag for both, the screen could not say which list was cut (M-044)
    for list_name, cond, args in (("expired", f"{LAST_DAY} < ?", (today.isoformat(),)),
                                  ("near_expiry", f"{LAST_DAY} >= ? AND b.expiry_date <= ?",
                                   (today.isoformat(), soon))):
        rows = db.all(
            "SELECT i.id item_id, i.name_en, i.name_ar, i.pack_size, i.base_unit_name, b.batch_no, b.expiry_date, sb.qty,"
            " coalesce(b.public_price, i.public_price) price FROM stock_balances sb JOIN batches b ON b.id=sb.batch_key"
            " JOIN items i ON i.id=sb.item_id WHERE sb.org_id=? AND sb.branch_id=? AND sb.qty>0 AND b.expiry_date IS NOT NULL"
            f" AND {cond} AND coalesce(b.owner,'pharmacy')='pharmacy' AND (i.hidden=0 OR ?) ORDER BY b.expiry_date LIMIT ?",
            (ctx.org_id, ctx.branch_id, *args, int(ctx.can("items.hidden")), EXPIRY_ROWS + 1))
        if len(rows) > EXPIRY_ROWS:
            truncated = True
            cut.append(list_name)
        for r in rows[:EXPIRY_ROWS]:
            d = dict(r)
            d["days_left"] = (date.fromisoformat(d["expiry_date"]) - today).days
            d["value"] = retail_value(d["qty"], d["price"] or 0, d["pack_size"])
            exp.append(d)
    out["expiring"] = exp
    out["expiring_truncated"] = truncated          # kept for the screens that only ask "was it cut"
    out["expiry_cut"] = cut                        # which list was cut: "expired" and/or "near_expiry"
    out["expiry_months"] = months
    out["expiry_horizon_days"] = (cutoff - today).days
    if ctx.can("costs.read"):
        # cost summed in Decimal from the stored decimal cost (not SQLite REAL) and rounded once per category
        # by the sale's cost rule; retail priced per balance row by the sale's own pricing rule (exact integers)
        cats: dict[str, list] = {}
        # an item with no recorded cost (or a 0.00, below) is not part of the cost figure and is not added to it
        # as 0 (owner 05/12/2026 18:32): it keeps its place in the item count and in the public-price value, it
        # is counted apart here so the screen can say how many, and it stays out of the expected profit below
        no_cost: dict[str, int] = {}
        # the retail value of each item, priced the way its category is priced below (one quantity per item,
        # price and pack size): the part of the total standing on a costless item is the same money, not a
        # second reading of it
        retail_of_item: dict[str, int] = {}
        # the price of the lot when it has its own (an older pack bought before a price rise is still sold at
        # its printed price): the item's current price for every pack overstated the stock against the sale
        # screen and the expiry list above (#324 R4)
        from ..inventory import layers
        shelf = layers.Shelf(db, ctx.org_id, ctx.branch_id) if layers.on(db, ctx.org_id) else None     # ADR-032
        for r in db.all("SELECT coalesce(c.name, 'بدون قسم') category, i.id item_id, sb.batch_key, sb.qty, ic.avg_cost,"
                        " coalesce(b.public_price, i.public_price, 0) price, i.pack_size"
                        " FROM stock_balances sb JOIN items i ON i.id=sb.item_id LEFT JOIN categories c ON c.id=i.category_id"
                        " LEFT JOIN batches b ON b.id=nullif(sb.batch_key,'')"
                        " LEFT JOIN item_costs ic ON ic.item_id=i.id AND ic.org_id=sb.org_id AND ic.branch_id=sb.branch_id"
                        " WHERE sb.org_id=? AND sb.branch_id=? AND sb.qty>0 AND coalesce(b.owner,'pharmacy')='pharmacy'",
                        (ctx.org_id, ctx.branch_id)):
            g = cats.setdefault(r["category"], [Decimal(0), {}])
            # a stored 0.00 is not a cost this panel can answer with: the E-Stock import posts a line the
            # pharmacy accepted as zero-cost at 0.00 (app/dataimport/estock_job.py, accept_zero_cost) and
            # app/inventory/service.py stores exactly that as the average cost, so a 0.00 reads here like no
            # cost at all - a 70.00 item would otherwise show 70.00 of expected profit
            cost = None if r["avg_cost"] is None else Decimal(r["avg_cost"])
            worth = shelf.worth(r["item_id"], r["batch_key"], r["qty"]) if shelf else cost and r["qty"] * cost
            if not worth:
                no_cost[r["item_id"]] = no_cost.get(r["item_id"], 0) + r["qty"]
            else:
                g[0] += worth * 100
            # an item's balances over several batches are one quantity, as a sale prices them (line_gross):
            # one unit here and two there of a pack of 3 is a whole pack, not three loose units
            k = (r["item_id"], r["price"], r["pack_size"])
            g[1][k] = g[1].get(k, 0) + r["qty"]
        out["value_by_category"] = sorted(
            ({"category": name, "cost": cost_piasters(c),
              "retail": sum(retail_value(q, price, ps) for (_, price, ps), q in qty.items()),
              "items": len({item for item, _, _ in qty})}
             for name, (c, qty) in cats.items()), key=lambda x: -x["cost"])
        out["value_cost"] = sum(r["cost"] for r in out["value_by_category"])
        out["value_retail"] = sum(r["retail"] for r in out["value_by_category"])
        out["value_no_cost_items"] = len(no_cost)
        out["value_no_cost_qty"] = sum(no_cost.values())
        for group in cats.values():
            for (item, price, ps), q in group[1].items():
                retail_of_item[item] = retail_of_item.get(item, 0) + retail_value(q, price, ps)
        # the money the cost figure cannot answer for, and what is left of the public-price value once it is
        # taken out: 190.00 of shelf with 90.00 of it costless carries 80.00 of expected profit, not the
        # 170.00 that retail minus cost reads when the costless items are quietly counted as zero
        out["value_no_cost_retail"] = sum(retail_of_item.get(item, 0) for item in no_cost)
        out["value_retail_priced"] = out["value_retail"] - out["value_no_cost_retail"]
        out["value_profit_expected"] = out["value_retail_priced"] - out["value_cost"]
    return out


def home(db: Database, ctx: Context) -> dict:
    """The first screen: today at a glance and what needs attention, by permission. `know` on an alert: good to know, no decision waits
    on it. `first`: the days and the drawer, for whoever may see them (first_screen.py)."""
    today = local_today()
    lo, hi = local_day_bounds(today)
    out: dict = {"today": today.isoformat(), "alerts": []}
    mine = db.one("SELECT count(*) n, coalesce(sum(total),0) t FROM sales WHERE org_id=? AND branch_id=? AND status='completed'"
                  " AND created_by=? AND completed_at>=? AND completed_at<?", (ctx.org_id, ctx.branch_id, ctx.user_id, lo, hi))
    out["mine"] = dict(mine)
    if ctx.can("sales.totals"):
        out["sales"] = dict(db.one("SELECT count(*) n, coalesce(sum(total),0) total, coalesce(sum(rounding),0) rounding,"
                                   " coalesce(sum(returned_total),0) returns FROM sales"
                                   " WHERE org_id=? AND branch_id=? AND status='completed' AND completed_at>=? AND completed_at<?",
                                   (ctx.org_id, ctx.branch_id, lo, hi)))
        # what the drawer actually took: the invoice plus its cash rounding, the way the day review already ties
        # (track 10, money 5: the first screen read up to 0.50 a sale high against the cash in the drawer)
        out["sales"]["taken"] = out["sales"]["total"] + out["sales"]["rounding"]
        # to the same hour: an open day beside a whole one read «▼ 58%» at six in the evening, when it was 36 (the owner's day, 23/12/2026)
        y_lo, y_hi = local_day_bounds(today - timedelta(days=7))
        y_hi = min(y_hi, same_time_on(today - timedelta(days=7)))
        out["sales_week_ago"] = db.one("SELECT coalesce(sum(total),0) t FROM sales WHERE org_id=? AND branch_id=? AND status='completed'"
                                       " AND completed_at>=? AND completed_at<?", (ctx.org_id, ctx.branch_id, y_lo, y_hi))["t"]
    from ..sales import cash
    sh = cash.open_shift_id(db, ctx)
    out["shift_open"] = bool(sh)
    if not sh:
        out["alerts"].append({"level": "warning", "text": "لا يوجد شيفت مفتوح — البيع النقدي متوقف", "link": "#/shift"})
    from ..finance import change_count
    if change_count.due(db, ctx):
        out["alerts"].append({"level": "warning", "text": "حان موعد عدّ الفكة في هذه الخزينة", "link": "#/change-count"})
    if ctx.can("inventory.read"):
        soon = (today + timedelta(days=30)).isoformat()
        n = db.one("SELECT count(*) c FROM stock_balances sb JOIN batches b ON b.id=sb.batch_key WHERE sb.org_id=? AND sb.branch_id=?"
                   " AND sb.qty>0 AND b.expiry_date IS NOT NULL AND b.expiry_date<=? AND coalesce(b.owner,'pharmacy')='pharmacy'", (ctx.org_id, ctx.branch_id, soon))["c"]
        expired = db.one("SELECT count(*) c FROM stock_balances sb JOIN batches b ON b.id=sb.batch_key WHERE sb.org_id=? AND sb.branch_id=?"
                         f" AND sb.qty>0 AND b.expiry_date IS NOT NULL AND {LAST_DAY}<? AND coalesce(b.owner,'pharmacy')='pharmacy'", (ctx.org_id, ctx.branch_id, today.isoformat()))["c"]
        from ..procurement.expired_returns import STILL_ON_THE_SHELF
        there = expired and db.one("SELECT count(*) c FROM stock_balances sb JOIN batches b ON b.id=sb.batch_key WHERE sb.org_id=? AND sb.branch_id=? AND sb.qty>0"
                                   f" AND {LAST_DAY}<? AND coalesce(b.owner,'pharmacy')='pharmacy'" + STILL_ON_THE_SHELF, (ctx.org_id, ctx.branch_id, today.isoformat()))["c"]
        if there:
            out["alerts"].append({"level": "error", "text": f"{there} تشغيلة انتهت صلاحيتها وبها رصيد — ارفعها من الرف", "link": "#/reports", "at": "expiry", "know": True})
        if n - expired > 0:
            out["alerts"].append({"level": "warning", "text": f"{n - expired} تشغيلة تنتهي صلاحيتها خلال 30 يومًا", "link": "#/reports", "at": "expiry", "know": True})
        short = db.one("SELECT count(*) c FROM items WHERE org_id=? AND shortage_at IS NOT NULL", (ctx.org_id,))["c"]
        if short:
            out["alerts"].append({"level": "warning", "text": f"{short} صنف مسجل ناقصًا", "link": "#/shortages", "know": True})
    # this branch's couriers only: the money in a courier's hand belongs to the till that sold the invoice, and a
    # second branch's delivery showed here as if it were this one's (review part أ, 21/12/2026)
    d = db.one("SELECT count(*) n, coalesce(sum(d.cash_due),0) c FROM sale_deliveries d JOIN sales s"
               " ON s.id=d.sale_id AND s.org_id=d.org_id WHERE d.org_id=? AND s.branch_id=?"
               " AND d.status IN ('out','delivered')", (ctx.org_id, ctx.branch_id)) \
        if ctx.can("sales.create") else {"n": 0}
    if d["n"]:
        out["alerts"].append({"level": "info", "text": f"{d['n']} توصيلة مفتوحة — {d['c'] / 100:,.2f} ج مع مندوب التوصيل", "link": "#/pos", "know": True})
    if ctx.can("purchases.approve") and ctx.can("purchases.read"):
        # what somebody else typed, or what was left since yesterday: its boxes stand on the shelf and cannot be sold
        p = db.one("SELECT count(*) n FROM purchase_invoices p WHERE p.org_id=? AND p.branch_id=? AND p.status='draft' AND (coalesce(p.created_by,'')<>? OR p.created_at<?)"
                   " AND EXISTS (SELECT 1 FROM purchase_invoice_lines l WHERE l.invoice_id=p.id AND +l.org_id=p.org_id)",
                   (ctx.org_id, ctx.branch_id, ctx.user_id, lo))["n"]
        if p:
            out["alerts"].append({"level": "warning", "text": f"{p} فاتورة شراء لم تُعتمد بعد: أصنافها لا تُباع", "link": "#/purchases"})
    if ctx.can("expenses.approve"):
        e = db.one("SELECT count(*) n, sum(amount) total, min(spent_on) oldest FROM expenses WHERE org_id=? AND status='pending'", (ctx.org_id,))
        if e["n"]:
            out["alerts"].append({"level": "warning", "text": f"{e['n']} مصروف بانتظار موافقتك", "link": "#/expenses",
                                  "amount": e["total"], "oldest": e["oldest"]})
        from ..finance import schedules
        for sc in schedules.listing(db, ctx, today):
            n = sc["next"]
            if n and n["state"] != "later":
                when = "فات موعده" if n["state"] == "late" else "موعده اليوم" if n["days"] == 0 else f"موعده بعد {n['days']} يوم"
                out["alerts"].append({"level": "error" if n["state"] == "late" else "warning",
                                      "text": f"{sc['name']} {when} ({day_read(n['due'])})", "link": "#/expenses"})
    from ..sales.customers import next_refills
    soon = (today + timedelta(days=5)).isoformat()
    r = sum(due <= soon for due in next_refills(db, ctx.org_id).values()) if ctx.can("sales.read") else 0
    if r:
        out["alerts"].append({"level": "info", "text": f"{r} عميل اقترب موعد طلبهم الشهري", "link": "#/customers", "know": True})
    from ..staff import messages as staff_messages
    if ctx.can(staff_messages.PERM):          # a task that was read leaves the top bar, never this list, until it is done
        t = staff_messages.summary(db, ctx)
        if t["overdue"]:
            out["alerts"].append({"level": "error", "text": f"{t['overdue']} مهمة متأخرة مطلوبة منك", "link": "#/messages"})
        if t["open_tasks"] > t["overdue"]:
            out["alerts"].append({"level": "info", "text": f"{t['open_tasks'] - t['overdue']} مهمة مفتوحة مطلوبة منك", "link": "#/messages"})
    if ctx.can("notifications.read"):
        out["notifications_unread"] = notify.unread_count(db, ctx)
    from . import first_screen
    out["first"] = first_screen.board(db, ctx, today)
    return out
