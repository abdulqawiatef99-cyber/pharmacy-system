"""Which items were sold in E-Stock by a part of the box while their card says «box of 1».

A strip was sold by typing its price on a card that knows no strip: the line says one unit at 12.00 of a box of 288.00. The
program cannot sell a strip of such an item, and its order counts every old strip as a whole box, until somebody opens the box
and corrects the pack. This only finds them, for «فحص بيانات الأصناف»: the item that was sold so most often comes first."""
from __future__ import annotations

from collections import defaultdict
from contextlib import closing
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from ..core.errors import NotFound
from ..core.permissions import Context
from ..db import Database
from . import estock_history as history
from .estock_units import CLEAR, ident, number

DAYS = 180                  # the last days of the old program: nearest to the price its card still has
TIMES = 2                   # one line alone may be a slip of the finger
WHOLE = Decimal("0.8")      # a line at this share of the card's price or more sold a box
A_PART = Decimal("1.5")     # the cost on the line is a part's too; a box sold at half its price still cost a box


def part_of(box: Decimal, cost: Decimal, price: Decimal, paid: Decimal) -> int | None:
    """How many of what was sold make the box, when its price and its cost say plainly that it was a part of one: 2 or more."""
    if box <= 0 or price <= 0:
        return None
    n = int((box / price).to_integral_value(ROUND_HALF_UP))
    if n < 2 or max(price * n, box) > CLEAR * min(price * n, box):
        return None
    return None if paid > 0 and cost > 0 and cost < A_PART * paid else n


def sold_in_parts(db: Database, ctx: Context, items: set[str]) -> dict[str, dict]:
    """Of the program's items in `items` (their pack is 1): {item: {"times": lines sold as a part, "part": how many of the
    smallest one sold make the box, "price": its price, "box": the box's}}, money in piasters."""
    if not items or not history.available(db):
        return {}
    try:
        con = history._con(db, ctx)
    except NotFound:
        return {}                              # another pharmacy's archive
    with closing(con):
        a = history._Arch(con)
        lines, extra, params = a.lines()
        if not (a.has("Products") and a.has("Sales_header") and a.has(lines)):
            return {}
        ours = {pid: iid for pid, iid in a.map("items").items() if iid in items}
        at = a.col("Sales_header", "insert_date", "h")
        last = a.rows(f'SELECT max({at}) m FROM "e_Sales_header" h')[0]["m"]
        try:
            since = (date.fromisoformat(str(last)[:10]) - timedelta(days=DAYS)).isoformat()
        except ValueError:
            return {}
        cards = {ident(r["pid"]): (number(r["sp"]), number(r["bp"])) for r in a.rows(
            f'SELECT {a.col("Products", "product_id")} pid, {a.col("Products", "sell_price")} sp, {a.col("Products", "buy_price")} bp'
            ' FROM "e_Products"') if ident(r["pid"]) in ours}
        c = lambda n: a.col(lines, n, "l")     # noqa: E731
        sold = defaultdict(list)               # one row for each price an item was sold at, and when
        for r in a.rows(f'SELECT {c("product_id")} pid, {c("sell_price")} sp, {c("buy_price")} bp, count(*) n, min({at}) first, max({at}) last'
                        f' FROM "e_Sales_header" h JOIN "e_{lines}" l ON {c("sales_id")}={a.col("Sales_header", "sales_id", "h")}'
                        f' WHERE {at}>=?{extra} GROUP BY 1, 2, 3', (since, *params)):
            if ident(r["pid"]) in cards:
                sold[ident(r["pid"])].append(r)
    out = {}
    for pid, rows in sold.items():
        box, cost = cards[pid]
        whole = min((r["first"] for r in rows if number(r["sp"]) >= WHOLE * box), default=None)
        parts = []
        for r in rows:
            n = part_of(box, cost, number(r["sp"]), number(r["bp"]))
            # before the box was first sold at today's price, half of it may be the whole box's old price
            if n and (r["last"] >= whole if whole else n > 2):
                parts.append((n, number(r["sp"]), r["n"], r["first"], r["last"]))
        times = sum(p[2] for p in parts)
        if times >= TIMES:
            # a strip's price before the box's last rise makes a third look like a quarter: a dearer part sold only after it
            # is the same part at today's price
            part, price, *_ = max(p for p in parts if not any(q[3] > p[4] and q[1] > p[1] for q in parts))
            out[ours[pid]] = {"times": times, "part": part, "price": _piasters(price), "box": _piasters(box)}
    return out


def _piasters(v: Decimal) -> int:
    return int((v * 100).to_integral_value(ROUND_HALF_UP))
