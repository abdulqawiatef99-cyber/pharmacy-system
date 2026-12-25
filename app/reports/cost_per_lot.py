"""«التكلفة: كل علبة بخصمها»: the two ways of costing side by side, for the owner to read before he opens the switch (ADR-032).

Everything is worked out from the stock ledger as it stands (`layers.replay`): nothing is written, and the figures of the
average are the program's own (`stock_report`, `expenses.profit`), so this page never names a second figure for them. The other
way is that figure and the exact difference: what the boxes that left cost on their own invoices, less what they were charged.
"""
from __future__ import annotations

import json
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from ..core import clock
from ..core.clock import paper_day_sql
from ..core.permissions import Context
from ..db import Database
from ..inventory import layers

ITEMS = 20              # the items that change most
ROWS = 6                # of one item's boxes: the rest are counted together


def _p(egp: Decimal) -> int:
    """Pounds, exact, as whole piasters, half up."""
    return int((egp * 100).to_integral_value(ROUND_HALF_UP))


def origins(db: Database, org_id: str, movement_ids) -> dict[str, dict]:
    """{movement: the supplier, the day and the box price of the purchase line behind it}."""
    return {r["id"]: dict(r) for r in db.all(
        f"SELECT m.id, s.name supplier, {paper_day_sql('p.invoice_date', 'p.approved_at')} day, l.public_price"
        " FROM json_each(?) j CROSS JOIN stock_movements m ON m.id=j.value JOIN purchase_invoice_lines l ON l.id=m.ref_line_id"
        " JOIN purchase_invoices p ON p.id=l.invoice_id AND p.org_id=m.org_id LEFT JOIN suppliers s ON s.id=p.supplier_id"
        " WHERE m.org_id=? AND m.movement_type='purchase'", (json.dumps(sorted(set(movement_ids))), org_id))}


def discount_bp(cost_pack: Decimal, price: int | None) -> int | None:
    """What was taken off the box's price when it was bought, bonus and tax counted; `cost_pack` in piasters."""
    if not price or price <= 0:
        return None
    return int(((price - cost_pack) * 10000 / price).to_integral_value(ROUND_HALF_UP))


def boxes(rows, pack: int, price: int | None, origin: dict[str, dict]) -> list[dict]:
    """The open layers of an item as the owner reads them, the first to leave first. rows: [(units, EGP a unit | None, basis,
    movement, the lot's own price | None)]. Layers of one invoice day, supplier and cost are one row."""
    out: list[dict] = []
    for units, cost, basis, movement, lot_price in rows:
        o = origin.get(movement) or {}
        cost_pack = cost * pack * 100 if cost is not None else None
        row = {"cost_pack": int(cost_pack.to_integral_value(ROUND_HALF_UP)) if cost_pack is not None else None,
               "discount_bp": discount_bp(cost_pack, o.get("public_price") or lot_price or price) if cost_pack is not None else None,
               "basis": basis, "supplier": o.get("supplier"), "day": o.get("day")}
        same = next((x for x in out if {k: x[k] for k in row} == row), None)
        if same:
            same["qty"] += units
        else:
            out.append({"qty": units, **row})
    return out


def _claims(db: Database, org_id: str, months: list[dict[str, Decimal]]) -> list[list[dict]]:
    """What the same step moves each claim by, month by month ({sale: step in pounds} in): the claim's own formula says how much of
    a cost reaches it, and an invoice settled at the counter is in no claim."""
    from . import hikma_claim as claims
    if not claims.bills(db, org_id):
        return [[] for _ in months]
    asked = [(st["title"], st["customer_id"]) for st in claims.settings(db, org_id).values() if st["customer_id"]]
    out = []
    for steps in months:
        his = {r["id"]: r["customer_id"] for r in db.all(
            "SELECT id, customer_id FROM sales WHERE org_id=? AND customer_id IN (SELECT value FROM json_each(?))"
            " AND id IN (SELECT value FROM json_each(?))", (org_id, json.dumps([c for _, c in asked]), json.dumps(list(steps))))}
        paid = claims._counter_paid(db, org_id, list(his), received_only=claims.counter_line_on(db, org_id))
        rows = []
        for title, customer in asked:
            cost = sum((steps[s] for s, c in his.items() if c == customer and not paid[s]["settled"]), Decimal(0)) * 100
            if move := claims._total({o: (0, cost if o == "pharmacy" else Decimal(0)) for o in claims.OWNERS}):
                rows.append({"title": title, "difference": move})
        out.append(rows)
    return out


def _refused(db: Database, org_id: str, lines: dict[str, list[Decimal]]) -> int:
    """Of these sold lines ({line: [what its boxes cost, what it was charged]}, in pounds), how many had a discount that passed at
    the average and leaves less than their own boxes cost: the sale refuses it (U2-33) once each box has its own cost."""
    return sum(lines[r["id"]][1] * 100 <= r["line_total"] < lines[r["id"]][0] * 100 for r in db.all(
        "SELECT id, line_total FROM sale_lines WHERE org_id=? AND id IN (SELECT value FROM json_each(?)) AND line_total IS NOT NULL"
        " AND (discount_bp>0 OR discount_amount>0 OR invoice_share>0)", (org_id, json.dumps(list(lines)))))


def report(db: Database, ctx: Context) -> dict:
    ctx.require("costs.read")
    from ..finance import expenses
    from ..sales.service import _local_date
    from . import service as reports
    today = clock.local_today()
    this = today.replace(day=1)
    last = (this - timedelta(days=1)).replace(day=1)
    st = layers.status(db, ctx.org_id)
    reading = st["state"] == layers.ON
    # what left from the first day of the switch is written at its own cost already: there is no second way to show
    end = date.fromisoformat(st["from"]) if reading else today + timedelta(days=1)
    months = [{"month": first.strftime("%Y-%m"), "from": first, "to": min(layers.next_month(first), end) - timedelta(days=1)}
              for first in (last, this) if first < end]
    edges = [(clock.local_day_bounds(m["from"])[0], clock.local_day_bounds(m["to"])[1]) for m in months]
    # cancelled on its own day it was no sale. An order the courier brought back later stands on its day and leaves on the day it was
    # cancelled, as «الربح» counts it (`cancelled_later`): by item, and never in a claim nor among the refused discounts
    voided = {r["id"]: _local_date(r["completed_at"]) != _local_date(r["voided_at"]) for r in db.all(
        "SELECT id, completed_at, voided_at FROM sales WHERE org_id=? AND branch_id=? AND status='voided' AND sale_no IS NOT NULL",
        (ctx.org_id, ctx.branch_id))}
    moved: list[dict[str, Decimal]] = [{} for _ in months]                  # by item, and by sale for the claims
    by_sale: list[dict[str, Decimal]] = [{} for _ in months]
    by_line: list[dict[str, list[Decimal]]] = [{} for _ in months]
    shelf: dict[str, list] = {}
    lot = key = None

    def keep():
        if lot is not None and (left := lot.open()):
            shelf.setdefault(key[0], []).append((key[1], left))
    for r, at, made, took, written in layers.replay(db, ctx.org_id, ctx.branch_id):
        if at is not lot:
            keep()
            lot, key = at, (r["item_id"], r["batch_key"])
        for l in made:
            l.movement = r["id"]
        late = voided.get(r["ref_id"])                   # None: it stands
        if r["kind"] not in ("sale", "sale_return") or r["ref_type"] not in ("sale", "sale_void") or late is False \
                or written is None or any(t.cost is None for t in took):
            continue
        n = next((n for n, (lo, hi) in enumerate(edges) if lo <= r["created_at"] < hi), None)
        if n is not None:
            own = sum((t.cost * t.qty for t in took), Decimal(0))
            step = own - written
            for of, k in ((moved[n], r["item_id"]), *(() if late else ((by_sale[n], r["ref_id"]),))):
                of[k] = of.get(k, Decimal(0)) + step
            if r["kind"] == "sale" and not late:
                line = by_line[n].setdefault(r["line"], [Decimal(0), Decimal(0)])
                line[0] += own
                line[1] += own - step
    keep()

    change = layers.first_day(db, ctx.org_id) if reading else None        # what no month's profit has, said by itself
    out = {**st, "today": today.isoformat(), "next": layers.next_month(today).isoformat(),
           "can_switch": ctx.is_owner and ctx.can("settings.manage"), "months": [],
           "change": change and {"day": change["day"], "step": _p(change["step"]), "back": _p(change["back"])}}
    seen = []                                       # a month before the program's first sale has nothing to say
    for m, by_item, lines, claims in zip(months, moved, by_line, _claims(db, ctx.org_id, by_sale)):
        p = expenses.profit(db, ctx, m["from"].isoformat(), m["to"].isoformat())
        if not (p["invoices"] or p["cost"] or p["returns"]):
            continue
        seen.append(by_item)
        step = _p(sum(by_item.values(), Decimal(0)))
        out["months"].append({"month": m["month"], "from": p["from"], "to": p["to"], "revenue": p["revenue"], "cost": p["cost"],
                              "profit": p["gross_profit"], "cost_layers": p["cost"] + step, "profit_layers": p["gross_profit"] - step,
                              "difference": -step, "claims": claims, "refused": _refused(db, ctx.org_id, lines),
                              "unknown_cost_lines": p["unknown_cost_lines"]})

    # the shelf: the program's own figure, and the one the same report will say (it rounds each category and adds them up)
    category = {r["id"]: r["category"] for r in db.all(
        "SELECT i.id, coalesce(c.name, 'بدون قسم') category FROM items i LEFT JOIN categories c ON c.id=i.category_id"
        " WHERE i.org_id=?", (ctx.org_id,))}
    average = {r["item_id"]: Decimal(r["avg_cost"]) for r in db.all(
        "SELECT item_id, avg_cost FROM item_costs WHERE org_id=? AND branch_id=?", (ctx.org_id, ctx.branch_id))}
    steps, worth, estimated, unknown = {}, {}, 0, 0
    for item, lots in shelf.items():
        avg, step = average.get(item), Decimal(0)
        for _, open_ in lots:
            for l in open_:
                estimated += l.left if l.basis == layers.ESTIMATE else 0
                cost = l.cost if l.cost is not None else avg
                if cost is None:
                    unknown += l.left
                    continue
                worth[category[item]] = worth.get(category[item], Decimal(0)) + cost * l.left
                if avg is not None and not reading:
                    step += (cost - avg) * l.left
        steps[item] = step
    own = sum(_p(v) for v in worth.values())
    value = None if reading else reports.stock_report(db, ctx)["value_cost"]
    out["shelf"] = {"value": value, "value_layers": own, "difference": 0 if reading else own - value,
                    "estimated_units": estimated, "unknown_units": unknown}

    # who changes most: the shelf, and the profit of both months
    zero, cent = Decimal(0), Decimal("0.005")
    weight = {i: [abs(m.get(i, zero)) for m in (steps, *seen)] for i in {*steps, *(i for m in seen for i in m)}}
    weight = {i: sum(w) for i, w in weight.items() if max(w) >= cent}        # what a piaster can show
    first = sorted(weight, key=lambda i: (-weight[i], i))[:ITEMS]
    names = {r["id"]: r for r in db.all(
        "SELECT id, name_en, name_ar, pack_size, base_unit_name, pack_unit_name, public_price, untracked_public_price, hidden"
        " FROM items WHERE org_id=? AND id IN (SELECT value FROM json_each(?))", (ctx.org_id, json.dumps(first)))}
    prices = {r["id"]: r["public_price"] for r in db.all(
        "SELECT id, public_price FROM batches WHERE org_id=? AND item_id IN (SELECT value FROM json_each(?))",
        (ctx.org_id, json.dumps(first)))}
    origin = origins(db, ctx.org_id, [l.movement for i in first for _, open_ in shelf.get(i, ()) for l in open_ if l.movement])
    out["items"], out["changed_items"] = [], len(weight)
    for i in first:
        it, open_ = names[i], shelf.get(i, [])
        qty, pack = sum(l.left for _, ls in open_ for l in ls), it["pack_size"] or 1
        rows = boxes([(l.left, l.cost, l.basis, l.movement, prices.get(k) if k else it["untracked_public_price"])
                      for k, ls in sorted(open_, key=lambda x: x[0]) for l in ls], pack, it["public_price"], origin)
        avg = average.get(i)
        hidden = it["hidden"] and not ctx.can("items.hidden")
        out["items"].append({
            "item_id": i, "name_en": "—" if hidden else it["name_en"], "name_ar": None if hidden else it["name_ar"],
            "pack_size": pack, "base_unit_name": it["base_unit_name"], "pack_unit_name": it["pack_unit_name"], "qty": qty,
            "average_pack": _p(avg * pack) if avg is not None and not reading else None,
            "average_discount_bp": discount_bp(avg * pack * 100, it["public_price"]) if avg is not None and not reading else None,
            "shelf_difference": _p(steps.get(i, Decimal(0))),
            "profit_difference": [-_p(m.get(i, zero)) for m in seen],
            "boxes": rows[:ROWS], "more": sum(r["qty"] for r in rows[ROWS:])})
    return out


def of_item(db: Database, ctx: Context, item_id: str) -> dict[str, list[dict]] | None:
    """{lot ('' for none): its boxes, each at its own cost and discount} for the item's card; None while the cost is the
    average."""
    if not ctx.can("costs.read") or not layers.on(db, ctx.org_id):
        return None
    it = db.one("SELECT pack_size, public_price, untracked_public_price FROM items WHERE id=? AND org_id=?", (item_id, ctx.org_id))
    lots: dict[str, list] = {}
    for r in db.all("SELECT l.batch_key, l.qty_left, l.unit_cost, l.basis, l.movement_id, b.public_price FROM cost_layers l"
                    " LEFT JOIN batches b ON b.id=nullif(l.batch_key,'') WHERE l.org_id=? AND l.branch_id=? AND l.item_id=?"
                    " AND l.qty_left>0 ORDER BY l.id", (ctx.org_id, ctx.branch_id, item_id)):
        lots.setdefault(r["batch_key"], []).append(
            (r["qty_left"], Decimal(r["unit_cost"]) if r["unit_cost"] is not None else None, r["basis"], r["movement_id"],
             r["public_price"] if r["batch_key"] else it["untracked_public_price"]))
    origin = origins(db, ctx.org_id, [x[3] for rows in lots.values() for x in rows])
    return {k: boxes(rows, it["pack_size"] or 1, it["public_price"], origin) for k, rows in lots.items()}
